"""PostgreSQL database backend for multi-user / enterprise deployments.

Drop-in replacement for SQLiteBackend when settings.db_backend == "postgresql".
Requires psycopg2-binary.
"""

import json
import logging
import selectors
import threading
import uuid
from typing import Optional, Dict, Any, List
from datetime import datetime, timedelta
from services.clock import utcnow

import psycopg2
import psycopg2.extras
from psycopg2.pool import ThreadedConnectionPool

from config import settings
from services.db_backend import DatabaseBackend, DatabaseBusy
from services import provenance

logger = logging.getLogger(__name__)

# Document counts / storage bytes are read from per-collection SQLite metadata.db
from services.db_helpers import _get_document_count_from_metadata, _get_storage_bytes_from_metadata


class PostgresBackend(DatabaseBackend):
    """Application database backed by PostgreSQL."""

    def __init__(self, dsn: str, max_conn: int = 20, wait_timeout: float = 10.0):
        self.dsn = dsn
        self.max_conn = max_conn
        self.wait_timeout = wait_timeout
        self.pool = ThreadedConnectionPool(1, max_conn, dsn)
        # The pool closes a returned connection once it holds minconn idle ones.
        # Left low, a busy server reconnects and re-authenticates on nearly every
        # call: 1,280 calls from 64 threads took 13 s with minconn=4, against
        # 1.7 s with this. Connections open as needed and then stay.
        self.pool.minconn = max_conn
        # ThreadedConnectionPool raises the moment it is full instead of
        # waiting, and the app runs far more worker threads than connections
        # (WORKER_THREADS), so a burst of ordinary traffic would have failed
        # with PoolError. Callers queue on this semaphore instead. Every method
        # here takes one connection and calls no other method while holding it,
        # so a waiter is always waiting on someone who will finish.
        self._slots = threading.BoundedSemaphore(max_conn)
        self._stats_lock = threading.Lock()
        self._in_use = 0
        self._waits = 0
        self._timeouts = 0
        self._init_db()

    def _conn(self):
        if not self._slots.acquire(blocking=False):
            with self._stats_lock:
                self._waits += 1
            if not self._slots.acquire(timeout=self.wait_timeout):
                with self._stats_lock:
                    self._timeouts += 1
                raise DatabaseBusy(
                    f"All {self.max_conn} database connections stayed busy for "
                    f"{self.wait_timeout:g}s."
                )
        try:
            conn = self._live_connection()
        except Exception:
            self._slots.release()
            raise
        with self._stats_lock:
            self._in_use += 1
        return conn

    def _live_connection(self):
        """A connection from the pool that has not died while it sat idle.

        After a Postgres restart or failover every idle connection is dead, and
        without this check each would fail one caller's request on its way out
        of the pool. An idle connection has nothing to read until the server
        says goodbye, so a readable socket gives it away without the round trip
        a test query would add to every call.
        """
        while True:
            conn = self.pool.getconn()
            if not conn.closed:
                with selectors.DefaultSelector() as selector:
                    selector.register(conn, selectors.EVENT_READ)
                    if not selector.select(timeout=0):
                        return conn
            # Discarded, so each pass leaves one fewer dead connection and the
            # pool opens a new one once it has run out of them.
            self.pool.putconn(conn, close=True)

    def _put(self, conn):
        try:
            self.pool.putconn(conn)
        finally:
            with self._stats_lock:
                self._in_use -= 1
            self._slots.release()

    def pool_stats(self) -> Dict[str, int]:
        with self._stats_lock:
            return {
                "size": self.max_conn,
                "in_use": self._in_use,
                "waits": self._waits,
                "timeouts": self._timeouts,
            }

    # ── Schema ───────────────────────────────────────────────

    def _init_db(self):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS config (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                """)
                # Lineage marker, see services/app_database.py.
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS clio_lineage (
                        lineage_id TEXT PRIMARY KEY,
                        source TEXT NOT NULL,
                        created_by_version TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                """)
                cur.execute(
                    "INSERT INTO clio_lineage VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (provenance.LINEAGE_ID, provenance.SOURCE_URL,
                     provenance.version(), datetime.now().isoformat()),
                )
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS reindex_jobs (
                        id SERIAL PRIMARY KEY,
                        status TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        completed_at TEXT,
                        total_documents INTEGER DEFAULT 0,
                        processed_documents INTEGER DEFAULT 0,
                        current_file TEXT,
                        error TEXT,
                        config_snapshot TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS ai_preferences (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        selected_providers TEXT,
                        rerank_enabled INTEGER DEFAULT 1,
                        synthesize_enabled INTEGER DEFAULT 1,
                        default_provider TEXT,
                        updated_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS search_history (
                        id SERIAL PRIMARY KEY,
                        query TEXT NOT NULL,
                        timestamp TEXT NOT NULL,
                        top_k INTEGER,
                        results_count INTEGER,
                        ai_provider TEXT,
                        ai_used INTEGER DEFAULT 0,
                        results_json TEXT,
                        execution_time_ms INTEGER
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_search_timestamp ON search_history(timestamp DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_search_query ON search_history(query)")
                # v4.5: who searched, and where (audit columns)
                cur.execute("ALTER TABLE search_history ADD COLUMN IF NOT EXISTS user_id TEXT")
                cur.execute("ALTER TABLE search_history ADD COLUMN IF NOT EXISTS collection_id TEXT")
                # v4.5: per-turn chat token accounting — mirrors the SQLite
                # backend; the daily budget check and admin usage view read it.
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS chat_usage (
                        id SERIAL PRIMARY KEY,
                        timestamp TEXT NOT NULL,
                        user_id TEXT,
                        collection_id TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        model TEXT,
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        tool_calls INTEGER NOT NULL DEFAULT 0,
                        cache_hit INTEGER NOT NULL DEFAULT 0,
                        duration_ms INTEGER
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_chat_usage_user_ts ON chat_usage(user_id, timestamp DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_chat_usage_ts ON chat_usage(timestamp DESC)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS user_preferences (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id TEXT PRIMARY KEY,
                        display_name TEXT,
                        first_seen_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS collections (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        description TEXT,
                        color TEXT DEFAULT '#3b82f6',
                        chunk_size INTEGER DEFAULT 500,
                        chunk_overlap INTEGER DEFAULT 50,
                        embedding_model TEXT DEFAULT 'all-MiniLM-L6-v2',
                        owner_id TEXT DEFAULT 'default',
                        guide TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_collections_owner ON collections(owner_id)")
                # v4.3: per-collection guide (markdown, surfaced to calling LLM)
                try:
                    cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS guide TEXT")
                except Exception:
                    pass
                # Scan verdict on the guide (JSON; '' = clean, NULL = never scanned).
                cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS guide_flag TEXT")
                # Optional MCP display aliases — the SQLite backend has had
                # these since v4; their absence here made create_collection
                # a TypeError under Postgres (caught by test_backend_parity).
                cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS mcp_display_name TEXT")
                cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS mcp_display_description TEXT")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS collection_documents (
                        collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                        document_id TEXT NOT NULL,
                        added_at TEXT NOT NULL,
                        PRIMARY KEY (collection_id, document_id)
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_collection_documents ON collection_documents(collection_id)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS upload_jobs (
                        id SERIAL PRIMARY KEY,
                        collection_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        total_files INTEGER DEFAULT 0,
                        processed_files INTEGER DEFAULT 0,
                        current_file TEXT,
                        error TEXT,
                        started_at TEXT NOT NULL,
                        completed_at TEXT,
                        result_summary TEXT,
                        phase TEXT,
                        phase_progress INTEGER DEFAULT 0,
                        phase_detail TEXT,
                        chunks_processed INTEGER DEFAULT 0,
                        chunks_total INTEGER DEFAULT 0,
                        job_type TEXT DEFAULT 'upload',
                        rerun_spec TEXT
                    )
                """)
                cur.execute("ALTER TABLE upload_jobs ADD COLUMN IF NOT EXISTS rerun_spec TEXT")  # E7
                # Active-job lookups filter on status, then collection.
                cur.execute("CREATE INDEX IF NOT EXISTS idx_upload_jobs_status_collection ON upload_jobs(status, collection_id)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS collection_shares (
                        id TEXT PRIMARY KEY,
                        collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                        owner_id TEXT NOT NULL,
                        permission TEXT NOT NULL DEFAULT 'read',
                        created_at TEXT NOT NULL,
                        expires_at TEXT,
                        is_active INTEGER DEFAULT 1,
                        invited_email TEXT
                    )
                """)
                # For deployments created before invited_email existed.
                cur.execute("ALTER TABLE collection_shares ADD COLUMN IF NOT EXISTS invited_email TEXT")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_shares_collection ON collection_shares(collection_id)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS collection_share_users (
                        share_id TEXT NOT NULL REFERENCES collection_shares(id) ON DELETE CASCADE,
                        user_id TEXT NOT NULL,
                        accepted_at TEXT NOT NULL,
                        PRIMARY KEY (share_id, user_id)
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_share_users_user ON collection_share_users(user_id)")

                # Personal MCP access tokens — mirrors the SQLite backend.
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS mcp_tokens (
                        id TEXT PRIMARY KEY,
                        user_id TEXT,
                        name TEXT NOT NULL,
                        token_hash TEXT NOT NULL UNIQUE,
                        token_prefix TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        last_used_at TEXT,
                        revoked_at TEXT
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_mcp_tokens_hash ON mcp_tokens(token_hash)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_mcp_tokens_user ON mcp_tokens(user_id)")
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS collection_scope TEXT")
                # Per-token write grant (write_document); existing tokens stay read-only.
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS can_write BOOLEAN NOT NULL DEFAULT FALSE")
                # Token hygiene (expiry, allowlist scoping, use counter) — mirrors SQLite.
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS expires_at TEXT")
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS allowlist BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS use_count INTEGER NOT NULL DEFAULT 0")
                # The grant to replace a source a person uploaded — mirrors SQLite.
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS can_overwrite_uploads BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS enclave_trusted BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute("ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS classification_ceiling TEXT NOT NULL DEFAULT 'PUBLIC'")

                # Registered apps — mirrors the SQLite backend.
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS api_apps (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL UNIQUE,
                        key_hash TEXT UNIQUE,
                        key_prefix TEXT,
                        previous_key_hash TEXT,
                        previous_key_expires_at TEXT,
                        oidc_subject TEXT UNIQUE,
                        collections TEXT NOT NULL,
                        can_write BOOLEAN NOT NULL DEFAULT FALSE,
                        search_per_minute INTEGER,
                        ask_per_minute INTEGER,
                        other_per_minute INTEGER,
                        created_by TEXT,
                        created_at TEXT NOT NULL,
                        expires_at TEXT,
                        revoked_at TEXT,
                        last_used_at TEXT
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_api_apps_previous_key ON api_apps(previous_key_hash)")

                # Content governance — mirrors the SQLite backend.
                cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS sensitivity TEXT DEFAULT 'internal'")
                cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS classification TEXT DEFAULT ''")
                # Published collections — mirrors the SQLite backend.
                cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS published BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS audit_events (
                        id SERIAL PRIMARY KEY,
                        timestamp TEXT NOT NULL,
                        actor TEXT,
                        action TEXT NOT NULL,
                        collection_id TEXT,
                        document_id TEXT,
                        target TEXT,
                        detail TEXT
                    )
                """)
                for col in ("source_ip", "request_id", "auth_method"):  # E1
                    cur.execute(f"ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS {col} TEXT")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(timestamp DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_events(action, timestamp DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_events(actor, timestamp DESC)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS aup_acknowledgements (
                        user_id TEXT NOT NULL,
                        version TEXT NOT NULL,
                        accepted_at TEXT NOT NULL,
                        PRIMARY KEY (user_id, version)
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS blocked_hashes (
                        content_hash TEXT PRIMARY KEY,
                        blocked_by TEXT,
                        blocked_at TEXT NOT NULL,
                        reason TEXT,
                        filename TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS suspended_identities (
                        identity TEXT PRIMARY KEY,
                        suspended_by TEXT,
                        suspended_at TEXT NOT NULL,
                        reason TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS identity_groups (
                        identity TEXT PRIMARY KEY,
                        group_names TEXT NOT NULL,
                        seen_at TEXT NOT NULL
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS collection_group_grants (
                        collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                        group_name TEXT NOT NULL,
                        permission TEXT NOT NULL DEFAULT 'read',
                        granted_by TEXT,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (collection_id, group_name)
                    )
                """)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_group_grants_group ON collection_group_grants(group_name)")
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS answer_feedback (
                        id SERIAL PRIMARY KEY,
                        created_at TEXT NOT NULL,
                        user_id TEXT,
                        collection_id TEXT,
                        scope TEXT,
                        verdict TEXT NOT NULL,
                        problem TEXT,
                        provider TEXT,
                        model TEXT,
                        sources TEXT,
                        question TEXT
                    )
                """)
                # Ensure default user
                cur.execute("SELECT id FROM users WHERE id = 'default'")
                if not cur.fetchone():
                    ts = utcnow().isoformat()
                    cur.execute("INSERT INTO users (id, display_name, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s)",
                                ("default", "Default User", ts, ts))

                # Ensure default collection
                cur.execute("SELECT id FROM collections WHERE id = 'default'")
                if not cur.fetchone():
                    ts = utcnow().isoformat()
                    cur.execute(
                        """INSERT INTO collections (id, name, description, color, embedding_model, owner_id, created_at, updated_at)
                           VALUES ('default', 'Default', 'Default document collection', '#3b82f6', %s, 'default', %s, %s)""",
                        (settings.embedding_model, ts, ts)
                    )

            conn.commit()
            logger.info("PostgreSQL database initialized")
        finally:
            self._put(conn)

    def _fetchone_dict(self, cur) -> Optional[Dict[str, Any]]:
        row = cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))

    def _fetchall_dict(self, cur) -> List[Dict[str, Any]]:
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in rows]

    # ── Configuration ────────────────────────────────────────

    def _read_config(self, key: str) -> Optional[str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM config WHERE key = %s", (key,))
                row = cur.fetchone()
                return row[0] if row else None
        finally:
            self._put(conn)

    def _write_config(self, key: str, value: str):
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO config (key, value, updated_at) VALUES (%s, %s, %s)
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at""",
                    (key, value, ts)
                )
            conn.commit()
        finally:
            self._put(conn)

    def _read_all_config(self) -> Dict[str, str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT key, value FROM config")
                return dict(cur.fetchall())
        finally:
            self._put(conn)

    def delete_config(self, key: str):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM config WHERE key = %s", (key,))
            conn.commit()
        finally:
            self._put(conn)

    # ── Users ────────────────────────────────────────────────

    def upsert_user(self, user_id: str, display_name: Optional[str] = None) -> Dict[str, Any]:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, display_name, first_seen_at FROM users WHERE id = %s", (user_id,))
                existing = cur.fetchone()
                if existing:
                    dname = display_name or existing[1]
                    cur.execute("UPDATE users SET display_name = %s, last_seen_at = %s WHERE id = %s", (dname, ts, user_id))
                    conn.commit()
                    return {"id": user_id, "display_name": dname, "first_seen_at": existing[2], "last_seen_at": ts}
                else:
                    dname = display_name or user_id
                    cur.execute("INSERT INTO users (id, display_name, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s)",
                                (user_id, dname, ts, ts))
                    conn.commit()
                    return {"id": user_id, "display_name": dname, "first_seen_at": ts, "last_seen_at": ts}
        finally:
            self._put(conn)

    def get_user(self, user_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE id = %s", (user_id,))
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    def get_all_users(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users ORDER BY first_seen_at ASC")
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    # ── Collections ──────────────────────────────────────────

    def create_collection(self, name: str, description: str = "", color: str = "#3b82f6",
                          chunk_size: int = 500, chunk_overlap: int = 50,
                          embedding_model: str = None, owner_id: str = "default",
                          mcp_display_name: str = None, mcp_display_description: str = None) -> str:
        if embedding_model is None:
            embedding_model = settings.embedding_model
        cid = str(uuid.uuid4())[:8]
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO collections (id, name, description, color, chunk_size, chunk_overlap, embedding_model, owner_id, mcp_display_name, mcp_display_description, created_at, updated_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (cid, name, description, color, chunk_size, chunk_overlap, embedding_model, owner_id, mcp_display_name, mcp_display_description, ts, ts)
                )
            conn.commit()
            return cid
        finally:
            self._put(conn)

    @staticmethod
    def _with_collection_counts(collection: Dict[str, Any]) -> Dict[str, Any]:
        """Add what lives in the collection's own metadata.db.

        Called after the database connection is back in the pool: this opens
        SQLite files, one or two per collection, and a long collection list
        must not hold a Postgres connection while it does.
        """
        collection['published'] = bool(collection.get('published'))
        collection['document_count'] = _get_document_count_from_metadata(collection['id'])
        collection['storage_bytes'] = _get_storage_bytes_from_metadata(collection['id'])
        return collection

    def get_collection(self, collection_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM collections WHERE id = %s", (collection_id,))
                coll = self._fetchone_dict(cur)
        finally:
            self._put(conn)
        return self._with_collection_counts(coll) if coll else coll

    def get_all_collections(self, owner_id: Optional[str] = None) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if owner_id:
                    cur.execute("SELECT * FROM collections WHERE owner_id = %s ORDER BY created_at ASC", (owner_id,))
                else:
                    cur.execute("SELECT * FROM collections ORDER BY created_at ASC")
                colls = self._fetchall_dict(cur)
        finally:
            self._put(conn)
        return [self._with_collection_counts(c) for c in colls]

    def update_collection(self, collection_id: str, name=None, description=None, color=None,
                          chunk_size=None, chunk_overlap=None, embedding_model=None,
                          mcp_display_name=None, mcp_display_description=None,
                          guide=None, sensitivity=None, published=None, guide_flag=None,
                          classification=None):
        updates, params = [], []
        for field, val in [("name", name), ("description", description), ("color", color),
                           ("chunk_size", chunk_size), ("chunk_overlap", chunk_overlap),
                           ("embedding_model", embedding_model),
                           ("mcp_display_name", mcp_display_name),
                           ("mcp_display_description", mcp_display_description),
                           ("guide", guide), ("guide_flag", guide_flag),
                           ("sensitivity", sensitivity),
                           ("classification", classification),
                           ("published", None if published is None else bool(published))]:
            if val is not None:
                updates.append(f"{field} = %s")
                params.append(val)
        if not updates:
            return
        updates.append("updated_at = %s")
        params.append(utcnow().isoformat())
        params.append(collection_id)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"UPDATE collections SET {', '.join(updates)} WHERE id = %s", params)
            conn.commit()
        finally:
            self._put(conn)

    def delete_collection(self, collection_id: str) -> bool:
        if collection_id == "default":
            return False
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM collections WHERE id = %s", (collection_id,))
                deleted = cur.rowcount > 0
                if deleted:
                    # Its remembered folders are a config row, which no foreign key reaches.
                    cur.execute("DELETE FROM config WHERE key = %s", (f"sync_folders:{collection_id}",))
            conn.commit()
            return deleted
        finally:
            self._put(conn)

    def transfer_collection(self, collection_id: str, new_owner: str) -> Optional[str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT owner_id FROM collections WHERE id = %s FOR UPDATE", (collection_id,))
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    return None
                cur.execute(
                    "UPDATE collections SET owner_id = %s, updated_at = %s WHERE id = %s",
                    (new_owner, utcnow().isoformat(), collection_id),
                )
                cur.execute(
                    "UPDATE collection_shares SET owner_id = %s WHERE collection_id = %s", (new_owner, collection_id)
                )
                cur.execute(
                    """DELETE FROM collection_share_users WHERE user_id = %s AND share_id IN
                       (SELECT id FROM collection_shares WHERE collection_id = %s)""",
                    (new_owner, collection_id),
                )
            conn.commit()
            return row[0] or ""
        finally:
            self._put(conn)

    # ── Collection Documents ─────────────────────────────────

    def add_document_to_collection(self, collection_id: str, document_id: str):
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO collection_documents (collection_id, document_id, added_at) VALUES (%s, %s, %s)
                       ON CONFLICT (collection_id, document_id) DO UPDATE SET added_at = EXCLUDED.added_at""",
                    (collection_id, document_id, ts)
                )
            conn.commit()
        finally:
            self._put(conn)

    def remove_document_from_collection(self, collection_id: str, document_id: str):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM collection_documents WHERE collection_id = %s AND document_id = %s",
                            (collection_id, document_id))
            conn.commit()
        finally:
            self._put(conn)

    def remove_documents_from_collection(self, collection_id: str, document_ids: Optional[List[str]] = None):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if document_ids is None:
                    cur.execute("DELETE FROM collection_documents WHERE collection_id = %s", (collection_id,))
                else:
                    cur.execute(
                        "DELETE FROM collection_documents WHERE collection_id = %s AND document_id = ANY(%s)",
                        (collection_id, list(document_ids)),
                    )
            conn.commit()
        finally:
            self._put(conn)

    def get_collection_documents(self, collection_id: str) -> List[str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT document_id FROM collection_documents WHERE collection_id = %s", (collection_id,))
                return [r[0] for r in cur.fetchall()]
        finally:
            self._put(conn)

    def get_document_collections(self, document_id: str) -> List[str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT collection_id FROM collection_documents WHERE document_id = %s", (document_id,))
                return [r[0] for r in cur.fetchall()]
        finally:
            self._put(conn)

    # ── Collection Sharing ───────────────────────────────────

    def create_share(self, collection_id: str, owner_id: str, permission: str = "read", expires_at: Optional[str] = None, invited_email: Optional[str] = None) -> str:
        sid = str(uuid.uuid4())
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO collection_shares (id, collection_id, owner_id, permission, created_at, expires_at, is_active, invited_email)
                       VALUES (%s, %s, %s, %s, %s, %s, 1, %s)""",
                    (sid, collection_id, owner_id, permission, ts, expires_at,
                     (invited_email or "").strip().lower() or None)
                )
            conn.commit()
            return sid
        finally:
            self._put(conn)

    def list_share_contacts(self) -> Dict[str, int]:
        """Every address with a live tie to the app, and how many shares.

        Mirrors the SQLite backend: counts a share once whether the address
        was invited to it, accepted it, or both.
        """
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT email, COUNT(DISTINCT share_id) AS n FROM (
                        SELECT cs.id AS share_id, LOWER(TRIM(cs.invited_email)) AS email
                          FROM collection_shares cs
                         WHERE cs.is_active = 1
                           AND cs.invited_email IS NOT NULL
                           AND TRIM(cs.invited_email) != ''
                        UNION
                        SELECT cs.id AS share_id, LOWER(TRIM(csu.user_id)) AS email
                          FROM collection_shares cs
                          JOIN collection_share_users csu ON csu.share_id = cs.id
                         WHERE cs.is_active = 1
                    ) contacts
                    GROUP BY email
                    """
                )
                return {r[0]: int(r[1]) for r in cur.fetchall() if r[0]}
        finally:
            self._put(conn)

    def count_active_shares_for_email(self, email: str, exclude_share_id: Optional[str] = None) -> int:
        """How many live shares still connect this address to the app."""
        target = (email or "").strip().lower()
        if not target:
            return 0
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(DISTINCT cs.id) FROM collection_shares cs
                    LEFT JOIN collection_share_users csu ON csu.share_id = cs.id
                    WHERE cs.is_active = 1
                      AND cs.id != %s
                      AND (LOWER(cs.invited_email) = %s OR LOWER(csu.user_id) = %s)
                    """,
                    (exclude_share_id or "", target, target)
                )
                row = cur.fetchone()
                return int(row[0]) if row else 0
        finally:
            self._put(conn)

    def get_share(self, share_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM collection_shares WHERE id = %s", (share_id,))
                share = self._fetchone_dict(cur)
                if share and share.get("expires_at"):
                    try:
                        if datetime.fromisoformat(share["expires_at"]) < utcnow():
                            share["is_active"] = 0
                    except ValueError:
                        pass
                return share
        finally:
            self._put(conn)

    def get_shares_for_collection(self, collection_id: str) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM collection_shares WHERE collection_id = %s AND is_active = 1 ORDER BY created_at DESC",
                            (collection_id,))
                shares = self._fetchall_dict(cur)
                for s in shares:
                    cur.execute("SELECT user_id, accepted_at FROM collection_share_users WHERE share_id = %s", (s["id"],))
                    s["accepted_users"] = [{"user_id": r[0], "accepted_at": r[1]} for r in cur.fetchall()]
                return shares
        finally:
            self._put(conn)

    def accept_share(self, share_id: str, user_id: str):
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO collection_share_users (share_id, user_id, accepted_at) VALUES (%s, %s, %s)
                       ON CONFLICT (share_id, user_id) DO UPDATE SET accepted_at = EXCLUDED.accepted_at""",
                    (share_id, user_id, ts)
                )
            conn.commit()
        finally:
            self._put(conn)

    def get_shared_collections(self, user_id: str) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT c.*, cs.permission, cs.id as share_id
                       FROM collections c
                       JOIN collection_shares cs ON cs.collection_id = c.id
                       JOIN collection_share_users csu ON csu.share_id = cs.id
                       WHERE csu.user_id = %s AND cs.is_active = 1
                       ORDER BY c.created_at ASC""",
                    (user_id,)
                )
                results = self._fetchall_dict(cur)
        finally:
            self._put(conn)
        return [{**self._with_collection_counts(c), 'shared': True} for c in results]

    def revoke_share(self, share_id: str):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE collection_shares SET is_active = 0 WHERE id = %s", (share_id,))
            conn.commit()
        finally:
            self._put(conn)

    def check_share_access(self, collection_id: str, user_id: str) -> Optional[str]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT cs.permission, cs.expires_at FROM collection_shares cs
                       JOIN collection_share_users csu ON csu.share_id = cs.id
                       WHERE cs.collection_id = %s AND csu.user_id = %s AND cs.is_active = 1
                       ORDER BY CASE cs.permission WHEN 'readwrite' THEN 0 ELSE 1 END LIMIT 1""",
                    (collection_id, user_id)
                )
                row = cur.fetchone()
                if row:
                    if row[1]:
                        try:
                            if datetime.fromisoformat(row[1]) < utcnow():
                                return None
                        except ValueError:
                            pass
                    return row[0]
                return None
        finally:
            self._put(conn)

    # ── Upload Jobs ──────────────────────────────────────────

    def create_upload_job(self, collection_id: str, total_files: int, job_type: str = "upload") -> int:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO upload_jobs (collection_id, status, total_files, started_at, job_type) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (collection_id, "pending", total_files, ts, job_type)
                )
                job_id = cur.fetchone()[0]
            conn.commit()
            return job_id
        finally:
            self._put(conn)

    # See AppDatabase.NULLABLE_UPLOAD_JOB_FIELDS: these may be cleared on purpose.
    NULLABLE_UPLOAD_JOB_FIELDS = ("current_file", "phase_detail", "error")

    def update_upload_job(self, job_id: int, **kwargs):
        updates, params = [], []
        for field in ["status", "processed_files", "current_file", "error", "result_summary",
                       "phase", "phase_progress", "phase_detail", "chunks_processed", "chunks_total",
                       "rerun_spec"]:
            if field not in kwargs:
                continue
            if kwargs[field] is None and field not in self.NULLABLE_UPLOAD_JOB_FIELDS:
                continue
            updates.append(f"{field} = %s")
            params.append(kwargs[field])
        if kwargs.get("status") in ("completed", "failed", "cancelled"):
            updates.append("completed_at = %s")
            params.append(utcnow().isoformat())
        if not updates:
            return
        params.append(job_id)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"UPDATE upload_jobs SET {', '.join(updates)} WHERE id = %s", params)
            conn.commit()
        finally:
            self._put(conn)

    def _upload_job_query(self):
        return """SELECT id, collection_id, status, total_files, processed_files,
                         current_file, error, started_at, completed_at, result_summary,
                         phase, phase_progress, phase_detail, chunks_processed, chunks_total, job_type,
                         rerun_spec
                  FROM upload_jobs"""

    def get_upload_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"{self._upload_job_query()} WHERE id = %s", (job_id,))
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    def get_active_upload_job(self, collection_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if collection_id:
                    cur.execute(f"{self._upload_job_query()} WHERE status IN ('pending','running') AND collection_id = %s ORDER BY id DESC LIMIT 1",
                                (collection_id,))
                else:
                    cur.execute(f"{self._upload_job_query()} WHERE status IN ('pending','running') ORDER BY id DESC LIMIT 1")
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    def get_all_active_upload_jobs(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"{self._upload_job_query()} WHERE status IN ('pending','running') ORDER BY id DESC")
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def get_recent_upload_jobs(self, limit: int = 20,
                               collection_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Recent jobs in every state, newest first (see the SQLite backend)."""
        limit = max(1, min(int(limit or 20), 200))
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if collection_id:
                    cur.execute(f"{self._upload_job_query()} WHERE collection_id = %s ORDER BY id DESC LIMIT %s",
                                (collection_id, limit))
                else:
                    cur.execute(f"{self._upload_job_query()} ORDER BY id DESC LIMIT %s", (limit,))
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def fail_interrupted_jobs(self, reason: str, keep_job_ids=()) -> Dict[str, int]:
        """Close out jobs left mid-flight by a process exit (see the SQLite backend)."""
        ts = utcnow().isoformat()
        keep = [int(i) for i in keep_job_ids]
        skip = f" AND id NOT IN ({', '.join(['%s'] * len(keep))})" if keep else ""
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""UPDATE upload_jobs SET status = 'failed', error = %s, completed_at = %s,
                                               current_file = NULL
                        WHERE status IN ('pending', 'running'){skip}""",
                    (reason, ts, *keep),
                )
                uploads = cur.rowcount
                cur.execute(
                    """UPDATE reindex_jobs SET status = 'failed', error = %s, completed_at = %s,
                                               current_file = NULL
                       WHERE status IN ('pending', 'running')""",
                    (reason, ts),
                )
                reindexes = cur.rowcount
            conn.commit()
            return {"upload_jobs": uploads or 0, "reindex_jobs": reindexes or 0}
        finally:
            self._put(conn)

    # ── Reindex Jobs ─────────────────────────────────────────

    def create_reindex_job(self, config_snapshot: Dict[str, Any]) -> int:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO reindex_jobs (status, started_at, config_snapshot) VALUES (%s, %s, %s) RETURNING id",
                            ("pending", ts, json.dumps(config_snapshot)))
                job_id = cur.fetchone()[0]
            conn.commit()
            return job_id
        finally:
            self._put(conn)

    def update_reindex_job(self, job_id: int, **kwargs):
        updates, params = [], []
        for field in ["status", "total_documents", "processed_documents", "current_file", "error"]:
            # current_file=None is a deliberate clear: a finished job kept
            # reporting the last file it touched.
            if field in kwargs and (kwargs[field] is not None or field == "current_file"):
                updates.append(f"{field} = %s")
                params.append(kwargs[field])
        if kwargs.get("status") in ("completed", "failed"):
            updates.append("completed_at = %s")
            params.append(utcnow().isoformat())
        if not updates:
            return
        params.append(job_id)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"UPDATE reindex_jobs SET {', '.join(updates)} WHERE id = %s", params)
            conn.commit()
        finally:
            self._put(conn)

    def _reindex_query(self):
        return "SELECT id, status, started_at, completed_at, total_documents, processed_documents, current_file, error, config_snapshot FROM reindex_jobs"

    def get_reindex_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"{self._reindex_query()} WHERE id = %s", (job_id,))
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    def get_latest_reindex_job(self) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"{self._reindex_query()} ORDER BY id DESC LIMIT 1")
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    def get_active_reindex_job(self) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"{self._reindex_query()} WHERE status IN ('pending','running') ORDER BY id DESC LIMIT 1")
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    # ── AI Preferences ───────────────────────────────────────

    def get_ai_preferences(self) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM ai_preferences WHERE id = 1")
                prefs = self._fetchone_dict(cur)
                if prefs and prefs.get('selected_providers'):
                    try:
                        prefs['selected_providers'] = json.loads(prefs['selected_providers'])
                    except json.JSONDecodeError:
                        prefs['selected_providers'] = []
                return prefs
        finally:
            self._put(conn)

    def set_ai_preferences(self, **kwargs):
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM ai_preferences WHERE id = 1")
                if cur.fetchone():
                    updates, params = [], []
                    if kwargs.get("selected_providers") is not None:
                        updates.append("selected_providers = %s")
                        params.append(json.dumps(kwargs["selected_providers"]))
                    if kwargs.get("rerank_enabled") is not None:
                        updates.append("rerank_enabled = %s")
                        params.append(1 if kwargs["rerank_enabled"] else 0)
                    if kwargs.get("synthesize_enabled") is not None:
                        updates.append("synthesize_enabled = %s")
                        params.append(1 if kwargs["synthesize_enabled"] else 0)
                    if kwargs.get("default_provider") is not None:
                        updates.append("default_provider = %s")
                        params.append(kwargs["default_provider"])
                    if updates:
                        updates.append("updated_at = %s")
                        params.append(ts)
                        params.append(1)
                        cur.execute(f"UPDATE ai_preferences SET {', '.join(updates)} WHERE id = %s", params)
                else:
                    cur.execute(
                        """INSERT INTO ai_preferences (id, selected_providers, rerank_enabled, synthesize_enabled, default_provider, updated_at)
                           VALUES (1, %s, %s, %s, %s, %s)""",
                        (json.dumps(kwargs.get("selected_providers") or []),
                         1 if kwargs.get("rerank_enabled") else 0,
                         1 if kwargs.get("synthesize_enabled") else 0,
                         kwargs.get("default_provider"), ts)
                    )
            conn.commit()
        finally:
            self._put(conn)

    # ── Search History ───────────────────────────────────────

    def add_search_history(self, query: str, top_k: int, results_count: int, **kwargs) -> int:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO search_history (query, timestamp, top_k, results_count, ai_provider, ai_used, results_json, execution_time_ms, user_id, collection_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (query, ts, top_k, results_count,
                     kwargs.get("ai_provider"), 1 if kwargs.get("ai_used") else 0,
                     kwargs.get("results_json"), kwargs.get("execution_time_ms"),
                     kwargs.get("user_id"), kwargs.get("collection_id"))
                )
                sid = cur.fetchone()[0]
            conn.commit()
            return sid
        finally:
            self._put(conn)

    def get_search_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT id, query, timestamp, top_k, results_count, ai_provider, ai_used, execution_time_ms, user_id, collection_id
                       FROM search_history ORDER BY timestamp DESC LIMIT %s""", (limit,))
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def get_search_by_id(self, search_id: int) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM search_history WHERE id = %s", (search_id,))
                result = self._fetchone_dict(cur)
                if result and result.get('results_json'):
                    try:
                        result['results'] = json.loads(result['results_json'])
                    except json.JSONDecodeError:
                        result['results'] = None
                return result
        finally:
            self._put(conn)

    def delete_old_search_history(self, days: int = 30):
        cutoff = (utcnow() - timedelta(days=days)).isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM search_history WHERE timestamp < %s", (cutoff,))
                deleted = cur.rowcount
            conn.commit()
            return deleted
        finally:
            self._put(conn)

    # ── Chat Usage ───────────────────────────────────────────

    def add_chat_usage(
        self,
        user_id: Optional[str],
        collection_id: str,
        provider: str,
        model: Optional[str],
        input_tokens: int,
        output_tokens: int,
        tool_calls: int = 0,
        cache_hit: bool = False,
        duration_ms: Optional[int] = None,
    ) -> int:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO chat_usage (timestamp, user_id, collection_id, provider, model,
                                               input_tokens, output_tokens, tool_calls, cache_hit, duration_ms)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (ts, user_id, collection_id, provider, model,
                     int(input_tokens or 0), int(output_tokens or 0), int(tool_calls or 0),
                     1 if cache_hit else 0, duration_ms)
                )
                uid = cur.fetchone()[0]
            conn.commit()
            return uid
        finally:
            self._put(conn)

    def get_usage_summary(self, since_iso: str, group_by: str = "user") -> List[Dict[str, Any]]:
        key = ("COALESCE(user_id, 'anonymous')" if group_by == "user"
               else "substr(timestamp, 1, 10)")
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""SELECT {key} AS grouped_by,
                               COUNT(*) AS turns,
                               SUM(input_tokens) AS input_tokens,
                               SUM(output_tokens) AS output_tokens,
                               SUM(tool_calls) AS tool_calls,
                               SUM(cache_hit) AS cache_hits,
                               MAX(timestamp) AS last_active
                        FROM chat_usage WHERE timestamp >= %s
                        GROUP BY grouped_by ORDER BY grouped_by""",
                    (since_iso,)
                )
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def get_user_usage_since(self, user_id: Optional[str], since_iso: str) -> Dict[str, Any]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                # "IS NOT DISTINCT FROM" matches NULL where "=" would not, so
                # anonymous callers (user_id NULL) share one budget row.
                cur.execute(
                    """SELECT COUNT(*), COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0)
                       FROM chat_usage WHERE user_id IS NOT DISTINCT FROM %s AND timestamp >= %s""",
                    (user_id, since_iso)
                )
                row = cur.fetchone()
                return {"turns": row[0], "input_tokens": row[1], "output_tokens": row[2]}
        finally:
            self._put(conn)

    def delete_old_chat_usage(self, days: int = 180) -> int:
        cutoff = (utcnow() - timedelta(days=days)).isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM chat_usage WHERE timestamp < %s", (cutoff,))
                deleted = cur.rowcount
            conn.commit()
            return deleted
        finally:
            self._put(conn)

    # ── User Preferences ─────────────────────────────────────

    def get_user_preference(self, key: str, default: Any = None) -> Any:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM user_preferences WHERE key = %s", (key,))
                row = cur.fetchone()
                if row:
                    try:
                        return json.loads(row[0])
                    except json.JSONDecodeError:
                        return row[0]
                return default
        finally:
            self._put(conn)

    def set_user_preference(self, key: str, value: Any):
        value_str = json.dumps(value) if not isinstance(value, str) else value
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO user_preferences (key, value, updated_at) VALUES (%s, %s, %s)
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at""",
                    (key, value_str, ts)
                )
            conn.commit()
        finally:
            self._put(conn)

    def get_all_user_preferences(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT key, value FROM user_preferences")
                prefs = {}
                for key, value in cur.fetchall():
                    try:
                        prefs[key] = json.loads(value)
                    except json.JSONDecodeError:
                        prefs[key] = value
                return prefs
        finally:
            self._put(conn)

    # ── Personal MCP access tokens ────────────────────────────

    def create_mcp_token(
        self, user_id: Optional[str], name: str, token_hash: str, token_prefix: str,
        collection_scope: Optional[List[str]] = None,
        can_write: bool = False,
        expires_at: Optional[str] = None,
        allowlist: bool = False,
        can_overwrite_uploads: bool = False,
        enclave_trusted: bool = False,
        classification_ceiling: str = "PUBLIC",
    ) -> Dict[str, Any]:
        token_id = str(uuid.uuid4())
        ts = utcnow().isoformat()
        scope_json = json.dumps(list(collection_scope)) if collection_scope else None
        ceiling = str(classification_ceiling or "PUBLIC").upper() if enclave_trusted else "PUBLIC"
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO mcp_tokens (id, user_id, name, token_hash, token_prefix, created_at,
                                               collection_scope, can_write, expires_at, allowlist, use_count,
                                               can_overwrite_uploads, enclave_trusted, classification_ceiling)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s)""",
                    (token_id, user_id, name, token_hash, token_prefix, ts, scope_json,
                     bool(can_write), expires_at, bool(allowlist), bool(can_overwrite_uploads),
                     bool(enclave_trusted), ceiling),
                )
            conn.commit()
            return {
                "id": token_id,
                "user_id": user_id,
                "name": name,
                "token_prefix": token_prefix,
                "created_at": ts,
                "last_used_at": None,
                "revoked_at": None,
                "collection_scope": list(collection_scope) if collection_scope else None,
                "can_write": bool(can_write),
                "expires_at": expires_at,
                "allowlist": bool(allowlist),
                "use_count": 0,
                "can_overwrite_uploads": bool(can_overwrite_uploads),
                "enclave_trusted": bool(enclave_trusted),
                "classification_ceiling": ceiling,
            }
        finally:
            self._put(conn)

    def list_mcp_tokens(self, user_id: Optional[str]) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute(
                    """SELECT id, user_id, name, token_prefix, created_at, last_used_at, revoked_at,
                              collection_scope, can_write, expires_at, allowlist, use_count,
                              can_overwrite_uploads, enclave_trusted, classification_ceiling
                       FROM mcp_tokens WHERE user_id IS NOT DISTINCT FROM %s
                       ORDER BY created_at DESC""",
                    (user_id,),
                )
                return [self._decode_scope(dict(r)) for r in cur.fetchall()]
        finally:
            self._put(conn)

    def get_mcp_token_by_hash(self, token_hash: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute("SELECT * FROM mcp_tokens WHERE token_hash = %s", (token_hash,))
                row = cur.fetchone()
                return self._decode_scope(dict(row)) if row else None
        finally:
            self._put(conn)

    def revoke_all_mcp_tokens_for_user(self, user_id: Optional[str]) -> int:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE mcp_tokens SET revoked_at = %s
                       WHERE user_id IS NOT DISTINCT FROM %s AND revoked_at IS NULL""",
                    (utcnow().isoformat(), user_id),
                )
                affected = cur.rowcount
            conn.commit()
            return affected
        finally:
            self._put(conn)

    # ── Registered apps ──────────────────────────────────────

    def create_api_app(self, row: Dict[str, Any]) -> None:
        columns = ", ".join(self.API_APP_COLUMNS)
        marks = ", ".join("%s" for _ in self.API_APP_COLUMNS)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO api_apps ({columns}) VALUES ({marks})",
                    tuple(row[c] for c in self.API_APP_COLUMNS),
                )
            conn.commit()
        finally:
            self._put(conn)

    def _select_api_app(self, where: str, params: tuple) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute(f"SELECT * FROM api_apps WHERE {where}", params)
                row = cur.fetchone()
                return dict(row) if row else None
        finally:
            self._put(conn)

    def list_api_apps(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute("SELECT * FROM api_apps ORDER BY created_at DESC")
                return [dict(r) for r in cur.fetchall()]
        finally:
            self._put(conn)

    def get_api_app(self, app_id: str) -> Optional[Dict[str, Any]]:
        return self._select_api_app("id = %s", (app_id,))

    def get_api_app_by_key_hash(self, key_hash: str) -> Optional[Dict[str, Any]]:
        return self._select_api_app("key_hash = %s OR previous_key_hash = %s", (key_hash, key_hash))

    def get_api_app_by_subject(self, oidc_subject: str) -> Optional[Dict[str, Any]]:
        return self._select_api_app("oidc_subject = %s", (oidc_subject,))

    def update_api_app(self, app_id: str, fields: Dict[str, Any]) -> None:
        unknown = set(fields) - self.API_APP_UPDATABLE
        if unknown:
            raise ValueError(f"Not updatable: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = %s" for name in fields)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"UPDATE api_apps SET {assignments} WHERE id = %s", (*fields.values(), app_id))
            conn.commit()
        finally:
            self._put(conn)

    # ── Audit trail ──────────────────────────────────────────

    def add_audit_events(self, actor: Optional[str], action: str, collection_id: Optional[str],
                         events: List[Dict[str, Optional[str]]],
                         context: Optional[Dict[str, Optional[str]]] = None) -> None:
        timestamp = utcnow().isoformat()
        ctx = [(context or {}).get(c) for c in ("source_ip", "request_id", "auth_method")]
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO audit_events (timestamp, actor, action, collection_id, document_id, target, detail,
                                                 source_ip, request_id, auth_method)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    [(timestamp, actor, action, collection_id, e.get("document_id"), e.get("target"), e.get("detail"),
                      *ctx) for e in events],
                )
            conn.commit()
        finally:
            self._put(conn)

    def add_audit_event(
        self,
        actor: Optional[str],
        action: str,
        collection_id: Optional[str] = None,
        document_id: Optional[str] = None,
        target: Optional[str] = None,
        detail: Optional[str] = None,
        context: Optional[Dict[str, Optional[str]]] = None,
    ) -> int:
        ctx = [(context or {}).get(c) for c in ("source_ip", "request_id", "auth_method")]
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO audit_events (timestamp, actor, action, collection_id, document_id, target, detail,
                                                 source_ip, request_id, auth_method)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (utcnow().isoformat(), actor, action, collection_id, document_id, target, detail, *ctx),
                )
                event_id = cur.fetchone()[0]
            conn.commit()
            return event_id
        finally:
            self._put(conn)

    def list_audit_events(
        self,
        limit: int = 200,
        action: Optional[str] = None,
        actor: Optional[str] = None,
        collection_id: Optional[str] = None,
        document_id: Optional[str] = None,
        since: Optional[str] = None,
        before_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        clauses, params = [], []
        for col, val in (("action", action), ("actor", actor),
                         ("collection_id", collection_id), ("document_id", document_id)):
            if val:
                clauses.append(f"{col} = %s")
                params.append(val)
        if since:
            clauses.append("timestamp >= %s")
            params.append(since)
        if before_id is not None:
            clauses.append("id < %s")
            params.append(int(before_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT * FROM audit_events {where} ORDER BY id DESC LIMIT %s",
                    params,
                )
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def delete_old_audit_events(self, days: int) -> int:
        cutoff = (utcnow() - timedelta(days=days)).isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM audit_events WHERE timestamp < %s", (cutoff,))
                deleted = cur.rowcount
            conn.commit()
            return deleted
        finally:
            self._put(conn)

    # ── Acceptable-use acknowledgements ──────────────────────

    def record_aup_acknowledgement(self, user_id: str, version: str) -> Dict[str, Any]:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO aup_acknowledgements (user_id, version, accepted_at)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (user_id, version) DO UPDATE SET accepted_at = EXCLUDED.accepted_at""",
                    (user_id, version, ts),
                )
            conn.commit()
            return {"user_id": user_id, "version": version, "accepted_at": ts}
        finally:
            self._put(conn)

    def get_aup_acknowledgement(self, user_id: str, version: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM aup_acknowledgements WHERE user_id = %s AND version = %s",
                    (user_id, version),
                )
                return self._fetchone_dict(cur)
        finally:
            self._put(conn)

    def list_aup_acknowledgements(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM aup_acknowledgements ORDER BY accepted_at DESC")
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    # ── Answer feedback (A3) ─────────────────────────────────

    def add_answer_feedback(self, record: Dict[str, Any]) -> Dict[str, Any]:
        row = {**record, "created_at": utcnow().isoformat()}
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO answer_feedback (created_at, user_id, collection_id, scope, verdict, problem,
                       provider, model, sources, question) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       RETURNING id""",
                    (row["created_at"], row.get("user_id"), row.get("collection_id"), row.get("scope"),
                     row["verdict"], row.get("problem"), row.get("provider"), row.get("model"),
                     json.dumps(row.get("sources") or []), row.get("question")),
                )
                row["id"] = cur.fetchone()[0]
            conn.commit()
            return row
        finally:
            self._put(conn)

    def list_answer_feedback(self, limit: int = 1000) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM answer_feedback ORDER BY id DESC LIMIT %s", (int(limit),))
                out = self._fetchall_dict(cur)
        finally:
            self._put(conn)
        for r in out:
            r["sources"] = json.loads(r["sources"] or "[]")
        return out

    def delete_old_answer_feedback(self, days: int) -> int:
        """Delete answer_feedback rows older than ``days`` days."""
        cutoff = (utcnow() - timedelta(days=int(days))).isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM answer_feedback WHERE created_at < %s", (cutoff,))
                removed = cur.rowcount
            conn.commit()
            return removed
        finally:
            self._put(conn)

    # ── Hash blocklist ───────────────────────────────────────

    def add_blocked_hash(
        self, content_hash: str, blocked_by: Optional[str], reason: str = "",
        filename: Optional[str] = None,
    ) -> Dict[str, Any]:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO blocked_hashes (content_hash, blocked_by, blocked_at, reason, filename)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (content_hash) DO UPDATE SET
                         blocked_by = EXCLUDED.blocked_by, blocked_at = EXCLUDED.blocked_at,
                         reason = EXCLUDED.reason, filename = EXCLUDED.filename""",
                    (content_hash, blocked_by, ts, reason or "", filename),
                )
            conn.commit()
            return {"content_hash": content_hash, "blocked_by": blocked_by,
                    "blocked_at": ts, "reason": reason or "", "filename": filename}
        finally:
            self._put(conn)

    def remove_blocked_hash(self, content_hash: str) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM blocked_hashes WHERE content_hash = %s", (content_hash,))
                affected = cur.rowcount
            conn.commit()
            return affected > 0
        finally:
            self._put(conn)

    def is_hash_blocked(self, content_hash: str) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM blocked_hashes WHERE content_hash = %s", (content_hash,))
                return cur.fetchone() is not None
        finally:
            self._put(conn)

    def list_blocked_hashes(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM blocked_hashes ORDER BY blocked_at DESC")
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    # ── Suspended identities ─────────────────────────────────

    def suspend_identity(self, identity: str, suspended_by: Optional[str], reason: str = "") -> Dict[str, Any]:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO suspended_identities (identity, suspended_by, suspended_at, reason)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (identity) DO UPDATE SET
                         suspended_by = EXCLUDED.suspended_by, suspended_at = EXCLUDED.suspended_at,
                         reason = EXCLUDED.reason""",
                    (identity, suspended_by, ts, reason or ""),
                )
            conn.commit()
            return {"identity": identity, "suspended_by": suspended_by,
                    "suspended_at": ts, "reason": reason or ""}
        finally:
            self._put(conn)

    def reinstate_identity(self, identity: str) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM suspended_identities WHERE identity = %s", (identity,))
                affected = cur.rowcount
            conn.commit()
            return affected > 0
        finally:
            self._put(conn)

    def is_identity_suspended(self, identity: str) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM suspended_identities WHERE identity = %s", (identity,))
                return cur.fetchone() is not None
        finally:
            self._put(conn)

    def list_suspended_identities(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM suspended_identities ORDER BY suspended_at DESC")
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    # ── Groups ───────────────────────────────────────────────

    def set_identity_groups(self, identity: str, group_names: List[str]) -> None:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO identity_groups (identity, group_names, seen_at)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (identity) DO UPDATE SET
                         group_names = EXCLUDED.group_names, seen_at = EXCLUDED.seen_at""",
                    (identity, json.dumps(list(group_names)), utcnow().isoformat()),
                )
            conn.commit()
        finally:
            self._put(conn)

    def get_identity_groups(self, identity: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT group_names, seen_at FROM identity_groups WHERE identity = %s", (identity,)
                )
                row = cur.fetchone()
        finally:
            self._put(conn)
        if not row:
            return None
        try:
            names = [str(n) for n in json.loads(row[0])]
        except (TypeError, ValueError):
            names = []
        return {"group_names": names, "seen_at": row[1]}

    def list_identity_groups(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT identity, group_names, seen_at FROM identity_groups")
                rows = cur.fetchall()
        finally:
            self._put(conn)
        listed = []
        for identity, raw, seen_at in rows:
            try:
                names = [str(n) for n in json.loads(raw)]
            except (TypeError, ValueError):
                names = []
            listed.append({"identity": identity, "group_names": names, "seen_at": seen_at})
        return listed

    def set_collection_group_grant(
        self, collection_id: str, group_name: str, permission: str, granted_by: Optional[str]
    ) -> Dict[str, Any]:
        ts = utcnow().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO collection_group_grants
                       (collection_id, group_name, permission, granted_by, created_at)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (collection_id, group_name) DO UPDATE SET
                         permission = EXCLUDED.permission, granted_by = EXCLUDED.granted_by,
                         created_at = EXCLUDED.created_at""",
                    (collection_id, group_name, permission, granted_by, ts),
                )
            conn.commit()
            return {"collection_id": collection_id, "group_name": group_name, "permission": permission,
                    "granted_by": granted_by, "created_at": ts}
        finally:
            self._put(conn)

    def remove_collection_group_grant(self, collection_id: str, group_name: str) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM collection_group_grants WHERE collection_id = %s AND group_name = %s",
                    (collection_id, group_name),
                )
                affected = cur.rowcount
            conn.commit()
            return affected > 0
        finally:
            self._put(conn)

    def remove_collection_group_grants(self, collection_id: str) -> int:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM collection_group_grants WHERE collection_id = %s", (collection_id,))
                affected = cur.rowcount
            conn.commit()
            return affected
        finally:
            self._put(conn)

    def list_collection_group_grants(self, collection_id: str) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM collection_group_grants WHERE collection_id = %s ORDER BY group_name",
                    (collection_id,),
                )
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def list_group_grants(self, group_names: List[str]) -> List[Dict[str, Any]]:
        names = list(group_names)
        if not names:
            return []
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM collection_group_grants WHERE group_name = ANY(%s)", (names,))
                return self._fetchall_dict(cur)
        finally:
            self._put(conn)

    def touch_mcp_token(self, token_id: str) -> None:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE mcp_tokens SET last_used_at = %s, use_count = COALESCE(use_count, 0) + 1 WHERE id = %s",
                    (utcnow().isoformat(), token_id),
                )
            conn.commit()
        finally:
            self._put(conn)

    _MCP_TOKEN_LISTED = (
        "id, user_id, name, token_prefix, created_at, last_used_at, revoked_at, "
        "collection_scope, can_write, expires_at, allowlist, use_count, can_overwrite_uploads, "
        "enclave_trusted, classification_ceiling"
    )

    def list_all_mcp_tokens(self) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute(
                    f"SELECT {self._MCP_TOKEN_LISTED} FROM mcp_tokens "
                    "WHERE revoked_at IS NULL ORDER BY created_at DESC"
                )
                return [self._decode_scope(dict(r)) for r in cur.fetchall()]
        finally:
            self._put(conn)

    def revoke_mcp_token_by_id(self, token_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                cur.execute(
                    f"""UPDATE mcp_tokens SET revoked_at = %s
                        WHERE id = %s AND revoked_at IS NULL
                        RETURNING {self._MCP_TOKEN_LISTED}""",
                    (utcnow().isoformat(), token_id),
                )
                row = cur.fetchone()
            conn.commit()
            if not row:
                return None
            token = self._decode_scope(dict(row))
            token["revoked_at"] = None  # as it was, like the SQLite backend
            return token
        finally:
            self._put(conn)

    def revoke_mcp_token(self, token_id: str, user_id: Optional[str]) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE mcp_tokens SET revoked_at = %s
                       WHERE id = %s AND user_id IS NOT DISTINCT FROM %s AND revoked_at IS NULL""",
                    (utcnow().isoformat(), token_id, user_id),
                )
                affected = cur.rowcount
            conn.commit()
            return affected > 0
        finally:
            self._put(conn)

    # ── Agent API Keys ───────────────────────────────────────

    def delete_agent_api_key(self, provider: str):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM user_preferences WHERE key = %s", (f"agent_api_key_{provider}",))
            conn.commit()
        finally:
            self._put(conn)

    # ── MCP Resources ────────────────────────────────────────

