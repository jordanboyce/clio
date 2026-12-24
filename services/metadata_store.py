"""SQLite-based metadata storage for document chunks."""

import os
import sqlite3
import threading
from pathlib import Path

from services.artifact_store import mark_sources_withheld
from services.schema_versions import (
    METADATA_SCHEMA_VERSION,
    NewerSchemaError,
    is_newer,
    newer_message,
    snapshot_before_migrating,
)
from services.sqlite_utils import sqlite_connect
from typing import List, Optional, Dict, Any, Set, Tuple
import json
import logging

logger = logging.getLogger(__name__)

# Current schema version - increment when making breaking changes, in
# services/schema_versions.py (scripts/backup.py reads it from there).
SCHEMA_VERSION = METADATA_SCHEMA_VERSION

# v3.3 governance columns on the documents table, in migration order.
_GOVERNANCE_DOC_COLUMNS = [
    ("uploaded_by", "TEXT DEFAULT NULL"),      # verified identity that added it
    ("content_hash", "TEXT DEFAULT NULL"),     # full sha256 (blocklist key)
    ("sensitivity", "TEXT DEFAULT NULL"),      # per-document label override
    ("sensitivity_manual", "INTEGER DEFAULT NULL"),  # a person set or cleared the label; the scan must not bring it back
    ("policy_status", "TEXT DEFAULT 'clear'"), # clear|flagged|quarantined|approved
    ("policy_flags", "TEXT DEFAULT NULL"),     # JSON scan summary
]


class MetadataStore:
    """SQLite-based metadata storage for scalability."""

    def __init__(self, db_path: Path):
        """
        Initialize the metadata store.

        Args:
            db_path: Path to SQLite database file
        """
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._columns_lock = threading.Lock()
        from services.traceability_store import TraceabilityStore

        self.traceability = TraceabilityStore(self.db_path)

        self._init_db()
        self._migrate_schema()

    def _init_db(self):
        """Initialize database schema."""
        with sqlite_connect(self.db_path) as conn:
            # Schema version tracking table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_info (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chunk_id TEXT UNIQUE NOT NULL,
                    document_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    -- v3.0: Format-aware metadata
                    source_format TEXT DEFAULT NULL,
                    extraction_method TEXT DEFAULT 'text',
                    -- v3.0: CSV-specific metadata (JSON-encoded)
                    csv_row_number INTEGER DEFAULT NULL,
                    csv_columns TEXT DEFAULT NULL,
                    csv_values TEXT DEFAULT NULL,
                    -- v3.6: code symbol metadata (which function/class a chunk is)
                    language TEXT DEFAULT NULL,
                    symbol_name TEXT DEFAULT NULL,
                    symbol_type TEXT DEFAULT NULL,
                    line_start INTEGER DEFAULT NULL,
                    line_end INTEGER DEFAULT NULL
                )
            """)

            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_document_id
                ON chunks(document_id)
            """)

            # chunk_id is UNIQUE, so SQLite already keeps an index on it; the
            # explicit one was a duplicate. Drop it from databases that have it.
            conn.execute("DROP INDEX IF EXISTS idx_chunk_id")

            # Note: idx_source_format is created in _migrate_schema after columns are added

            # v3.5: entity-graph retrieval boost — per-chunk entity mentions.
            # The migration path also creates this so existing dbs upgrade.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chunk_entities (
                    chunk_id TEXT NOT NULL,
                    entity TEXT NOT NULL,
                    PRIMARY KEY (chunk_id, entity)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_chunk_entities_entity
                ON chunk_entities(entity)
            """)

            # Manual per-chunk ranking intervention (RAGFlow-style chunk
            # weighting). One row per chunk a reviewer decided to pin up or
            # down; the boost value is clamped to [-1, 1] at write time and
            # scaled by settings.chunk_boost_weight at query time. Additive
            # and self-healing: deleting a chunk removes its row in
            # delete_document, and CREATE IF NOT EXISTS covers both fresh
            # and already-open databases without a schema-version bump.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chunk_boosts (
                    chunk_id TEXT PRIMARY KEY,
                    boost REAL NOT NULL DEFAULT 0.0,
                    note TEXT DEFAULT NULL,
                    updated_at TEXT DEFAULT NULL
                )
            """)

            # Retrieval coverage (services/coverage_report.py). The latest
            # report for this collection (one row; JSON so the report shape
            # can grow without a migration) and the questions the owner
            # wrote with the document(s) that should answer them. Additive
            # and self-healing like chunk_boosts: no schema-version bump,
            # and a backup or collection bundle carries them with the rest
            # of the collection's metadata.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS coverage_report (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    report TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS coverage_questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question TEXT NOT NULL,
                    expected_documents TEXT NOT NULL,
                    created_by TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL
                )
            """)

            # What this collection is for: the tasks its material supports
            # and the skills those tasks draw on, each citing the documents
            # that govern it (api/tasks.py). Same additive, self-healing
            # shape as the coverage tables: a backup or collection bundle
            # carries them with the rest of the collection's metadata, and
            # the bundle sweep vouches their citations (a task naming a
            # document the bundle leaves out is not carried).
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    documents TEXT NOT NULL DEFAULT '[]',
                    skill_ids TEXT NOT NULL DEFAULT '[]',
                    created_by TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS skills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    documents TEXT NOT NULL DEFAULT '[]',
                    created_by TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL
                )
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS documents (
                    document_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    num_pages INTEGER NOT NULL,
                    num_chunks INTEGER NOT NULL,
                    upload_timestamp TEXT NOT NULL,
                    -- v3.0: Document-level versioning
                    source_format TEXT DEFAULT NULL,
                    extraction_method TEXT DEFAULT 'text',
                    embedding_model TEXT DEFAULT NULL,
                    chunk_size INTEGER DEFAULT NULL,
                    chunk_overlap INTEGER DEFAULT NULL,
                    schema_version TEXT DEFAULT '3.0',
                    injection_warnings TEXT DEFAULT NULL,
                    -- v3.3: governance (attribution, blocklist key, labels, review)
                    uploaded_by TEXT DEFAULT NULL,
                    content_hash TEXT DEFAULT NULL,
                    sensitivity TEXT DEFAULT NULL,
                    sensitivity_manual INTEGER DEFAULT NULL,
                    policy_status TEXT DEFAULT 'clear',
                    policy_flags TEXT DEFAULT NULL,
                    -- v3.4: bytes of the source file (per-collection storage cap)
                    file_size INTEGER DEFAULT NULL,
                    -- v3.7: injection-warning review outcome ('dismissed' or NULL)
                    injection_review TEXT DEFAULT NULL,
                    -- v3.8: 'replaced by' relationship (document_id of the
                    -- current version, when an owner marked this one older)
                    superseded_by TEXT DEFAULT NULL,
                    superseded_at TEXT DEFAULT NULL,
                    superseded_note TEXT DEFAULT NULL,
                    -- classification marking (services/data_controls.py)
                    classification TEXT DEFAULT NULL,
                    -- where the source is published on the web, for a static
                    -- export used on a website (services/static_export/)
                    public_url TEXT DEFAULT NULL
                )
            """)

            # v3.9: pictures pulled out of documents at index time, one row per
            # stored file (services/figures.py). Created here and in the
            # migration so an old database gains it on open.
            conn.execute(self._DOCUMENT_FIGURES_DDL)
            conn.execute(self._DOCUMENT_FIGURES_INDEX_DDL)
            self._ensure_custom_metadata_table(conn)
            self._ensure_entity_registry_tables(conn)
            from services.access_tiers import ensure_access_tier_columns
            from services.adapters import adapter_registry
            from services.traceability_store import ensure_v4_core_tables

            ensure_access_tier_columns(conn)
            ensure_v4_core_tables(conn)
            adapter_registry.ensure_all_schemas(conn)

            # Duplicate detection looks documents up by content_hash. Guarded
            # because a pre-v3.3 database gains the column (and this index) in
            # _migrate_to_v3_3, which runs after this method.
            if "content_hash" in self._get_table_columns(conn, "documents"):
                conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_documents_content_hash
                    ON documents(content_hash)
                """)

            # Check if this is a new database by looking for v3.0 columns
            # Only set schema version to 3.0 if the table was just created with new columns
            chunk_columns = {row[1] for row in conn.execute("PRAGMA table_info(chunks)").fetchall()}
            is_new_database = "source_format" in chunk_columns

            if is_new_database:
                # Set initial schema version for new databases
                conn.execute("""
                    INSERT OR IGNORE INTO schema_info (key, value)
                    VALUES ('version', ?)
                """, (SCHEMA_VERSION,))

                # Create index on source_format
                conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_source_format
                    ON chunks(source_format)
                """)

            conn.commit()
            logger.info(f"Initialized metadata database at {self.db_path}")

    def _migrate_schema(self):
        """Run schema migrations for existing databases."""
        with sqlite_connect(self.db_path) as conn:
            # Check current schema version
            try:
                cursor = conn.execute(
                    "SELECT value FROM schema_info WHERE key = 'version'"
                )
                row = cursor.fetchone()
                current_version = row[0] if row else "1.0"
            except sqlite3.OperationalError:
                # schema_info table doesn't exist, very old schema
                current_version = "1.0"

            if current_version == SCHEMA_VERSION:
                return  # Already up to date
            # A newer Clio wrote this. There is no migration down, and
            # stamping it with our version would hide that from the next start.
            if is_newer(current_version, SCHEMA_VERSION):
                raise NewerSchemaError(newer_message(
                    "The collection database", self.db_path, current_version, SCHEMA_VERSION))

            self._snapshot_before_migrating(current_version)
            logger.info(f"Migrating schema from {current_version} to {SCHEMA_VERSION}")

            # Migration from 1.0/2.0 to 3.0
            if current_version in ("1.0", "2.0"):
                self._migrate_to_v3(conn)
                current_version = "3.0"

            # Migration from 3.0 to 3.1
            if current_version == "3.0":
                self._migrate_to_v3_1(conn)
                current_version = "3.1"

            # Migration from 3.1 to 3.2
            if current_version == "3.1":
                self._migrate_to_v3_2(conn)
                current_version = "3.2"

            # Migration from 3.2 to 3.3
            if current_version == "3.2":
                self._migrate_to_v3_3(conn)
                current_version = "3.3"

            # Migration from 3.3 to 3.4
            if current_version == "3.3":
                self._migrate_to_v3_4(conn)
                current_version = "3.4"

            # Migration from 3.4 to 3.5
            if current_version == "3.4":
                self._migrate_to_v3_5(conn)
                current_version = "3.5"

            # Migration from 3.5 to 3.6 (code symbol columns on chunks)
            if current_version == "3.5":
                self._migrate_to_v3_6(conn)
                current_version = "3.6"

            # Migration from 3.6 to 3.7 (injection-warning review outcome)
            if current_version == "3.6":
                self._migrate_to_v3_7(conn)
                current_version = "3.7"

            # Migration from 3.7 to 3.8 ('replaced by' relationship)
            if current_version == "3.7":
                self._migrate_to_v3_8(conn)
                current_version = "3.8"

            # Migration from 3.8 to 3.9 (figures extracted from documents)
            if current_version == "3.8":
                self._migrate_to_v3_9(conn)
                current_version = "3.9"

            # Migration from 3.9 to 4.0 (Core traceability tables + adapter schemas)
            if current_version == "3.9":
                self._migrate_to_v4_0(conn)
                current_version = "4.0"

            # Update schema version
            conn.execute("""
                INSERT OR REPLACE INTO schema_info (key, value)
                VALUES ('version', ?)
            """, (SCHEMA_VERSION,))
            conn.commit()

            logger.info(f"Schema migration to {SCHEMA_VERSION} completed")

    def _snapshot_before_migrating(self, current_version: str) -> None:
        """A copy in DATA_DIR/backups/pre-upgrade before the migration runs."""
        from config import settings

        folder = self.db_path.parent
        collection = folder.parent.name if folder.name == "indexes" else folder.name
        label = f"{collection}-{self.db_path.stem}"
        copy = snapshot_before_migrating(self.db_path, Path(settings.data_dir) / "backups", label,
                                         current_version, SCHEMA_VERSION)
        if copy:
            logger.info(f"Copied {self.db_path} to {copy} before migrating it")
        else:
            logger.warning(f"Could not copy {self.db_path} before migrating it; migrating anyway")

    def _migrate_to_v3(self, conn: sqlite3.Connection):
        """Migrate from v1.0/v2.0 to v3.0 schema."""
        # Add new columns to chunks table if they don't exist
        chunk_columns = self._get_table_columns(conn, "chunks")

        new_chunk_columns = [
            ("created_at", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
            ("source_format", "TEXT DEFAULT NULL"),
            ("extraction_method", "TEXT DEFAULT 'text'"),
            ("csv_row_number", "INTEGER DEFAULT NULL"),
            ("csv_columns", "TEXT DEFAULT NULL"),
            ("csv_values", "TEXT DEFAULT NULL"),
        ]

        for col_name, col_def in new_chunk_columns:
            if col_name not in chunk_columns:
                conn.execute(f"ALTER TABLE chunks ADD COLUMN {col_name} {col_def}")
                logger.info(f"Added column {col_name} to chunks table")

        # Add new columns to documents table if they don't exist
        doc_columns = self._get_table_columns(conn, "documents")

        new_doc_columns = [
            ("source_format", "TEXT DEFAULT NULL"),
            ("extraction_method", "TEXT DEFAULT 'text'"),
            ("embedding_model", "TEXT DEFAULT NULL"),
            ("chunk_size", "INTEGER DEFAULT NULL"),
            ("chunk_overlap", "INTEGER DEFAULT NULL"),
            ("schema_version", "TEXT DEFAULT '3.0'"),
        ]

        for col_name, col_def in new_doc_columns:
            if col_name not in doc_columns:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {col_name} {col_def}")
                logger.info(f"Added column {col_name} to documents table")

        # Create new indexes
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_source_format
            ON chunks(source_format)
        """)

        # Infer source_format from filename for existing documents
        conn.execute("""
            UPDATE documents SET source_format =
                CASE
                    WHEN LOWER(filename) LIKE '%.pdf' THEN 'pdf'
                    WHEN LOWER(filename) LIKE '%.txt' THEN 'txt'
                    WHEN LOWER(filename) LIKE '%.docx' THEN 'docx'
                    WHEN LOWER(filename) LIKE '%.csv' THEN 'csv'
                    WHEN LOWER(filename) LIKE '%.md' THEN 'md'
                    WHEN LOWER(filename) LIKE '%.json' THEN 'json'
                    ELSE 'unknown'
                END
            WHERE source_format IS NULL
        """)

        # Update chunks with source_format from their documents
        conn.execute("""
            UPDATE chunks SET source_format = (
                SELECT d.source_format FROM documents d
                WHERE d.document_id = chunks.document_id
            )
            WHERE source_format IS NULL
        """)

    def _migrate_to_v3_1(self, conn: sqlite3.Connection):
        """Migrate from v3.0 to v3.1 schema (local file reference support)."""
        doc_columns = self._get_table_columns(conn, "documents")

        new_doc_columns = [
            ("source_path", "TEXT DEFAULT NULL"),      # Original filesystem path for local references
            ("source_type", "TEXT DEFAULT 'upload'"),  # 'upload' or 'local_reference'
        ]

        for col_name, col_def in new_doc_columns:
            if col_name not in doc_columns:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {col_name} {col_def}")
                logger.info(f"Added column {col_name} to documents table")

    def _migrate_to_v3_2(self, conn: sqlite3.Connection):
        """Migrate from v3.1 to v3.2 schema (injection warnings storage)."""
        doc_columns = self._get_table_columns(conn, "documents")
        if "injection_warnings" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN injection_warnings TEXT DEFAULT NULL")
            logger.info("Added column injection_warnings to documents table")

    def _migrate_to_v3_3(self, conn: sqlite3.Connection):
        """Migrate from v3.2 to v3.3 schema (governance columns).

        Existing rows get policy_status 'clear' — they were indexed before the
        scanner existed and are not retroactively screened — and no
        uploaded_by, which the sidebar shows as "unattributed".
        """
        doc_columns = self._get_table_columns(conn, "documents")
        for col_name, col_def in _GOVERNANCE_DOC_COLUMNS:
            if col_name not in doc_columns:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {col_name} {col_def}")
                logger.info(f"Added column {col_name} to documents table")
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_documents_policy_status
            ON documents(policy_status)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_documents_content_hash
            ON documents(content_hash)
        """)

    def _migrate_to_v3_4(self, conn: sqlite3.Connection):
        """Migrate from v3.3 to v3.4 schema (per-document byte size).

        The per-collection storage cap is enforced against SUM(file_size), so
        existing rows are backfilled from the files still on disk: the stored
        copy in the collection's documents directory, or the in-place
        reference's source_path. A file that has since disappeared stays
        NULL and simply does not count.
        """
        doc_columns = self._get_table_columns(conn, "documents")
        if "file_size" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN file_size INTEGER DEFAULT NULL")
            logger.info("Added column file_size to documents table")
        self._backfill_file_sizes(conn)

    def _backfill_file_sizes(self, conn: sqlite3.Connection) -> int:
        """Fill NULL file_size rows from disk. Returns the number updated."""
        documents_dir = self.db_path.parent.parent / "documents"
        rows = conn.execute(
            "SELECT document_id, filename, source_path FROM documents WHERE file_size IS NULL"
        ).fetchall()
        updates = []
        for document_id, filename, source_path in rows:
            candidates = []
            if source_path:
                candidates.append(Path(source_path))
            if filename:
                candidates.append(documents_dir / filename)
            for candidate in candidates:
                try:
                    if candidate.is_file():
                        updates.append((candidate.stat().st_size, document_id))
                        break
                except OSError:
                    continue
        if updates:
            conn.executemany(
                "UPDATE documents SET file_size = ? WHERE document_id = ?", updates
            )
            logger.info(f"Backfilled file_size for {len(updates)} document(s)")
        return len(updates)

    def _migrate_to_v3_5(self, conn: sqlite3.Connection):
        """Migrate from v3.4 to v3.5 schema (entity graph).

        Adds the chunk_entities table powering entity-graph retrieval
        boosting (services/entity_graph.py), then backfills entities for all
        existing chunks with the heuristic extractor. The backfill is
        idempotent: rows are INSERT OR IGNORE'd, so a re-open after an
        interrupted migration simply continues.
        """
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chunk_entities (
                chunk_id TEXT NOT NULL,
                entity TEXT NOT NULL,
                PRIMARY KEY (chunk_id, entity)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_chunk_entities_entity
            ON chunk_entities(entity)
        """)
        logger.info("Created chunk_entities table")

    _CHUNK_SYMBOL_COLUMNS = ("language", "symbol_name", "symbol_type", "line_start", "line_end")

    def _migrate_to_v3_6(self, conn: sqlite3.Connection):
        """Migrate to v3.6: persist code symbol metadata on chunks.

        The code extractor has always produced symbol names, types and line
        ranges, but the chunks table dropped them on insert, so nothing
        downstream (the chunk viewer, MCP context, search results) could
        say which function a passage came from. Additive, nullable columns.
        """
        existing = self._get_table_columns(conn, "chunks")
        for column, ddl in (
            ("language", "TEXT DEFAULT NULL"),
            ("symbol_name", "TEXT DEFAULT NULL"),
            ("symbol_type", "TEXT DEFAULT NULL"),
            ("line_start", "INTEGER DEFAULT NULL"),
            ("line_end", "INTEGER DEFAULT NULL"),
        ):
            if column not in existing:
                conn.execute(f"ALTER TABLE chunks ADD COLUMN {column} {ddl}")
        logger.info("Added code symbol columns to chunks")

    def _migrate_to_v3_7(self, conn: sqlite3.Connection):
        """Migrate to v3.7: remember an admin's verdict on injection warnings.

        Injection warnings used to be advisory-only and permanent. The admin
        review queue now surfaces the serious ones, and a reviewer needs a
        way to say "looked at it, fine" that survives a restart.
        """
        if "injection_review" not in self._get_table_columns(conn, "documents"):
            conn.execute("ALTER TABLE documents ADD COLUMN injection_review TEXT DEFAULT NULL")
            logger.info("Added column injection_review to documents table")

    _SUPERSEDE_COLUMNS = (
        ("superseded_by", "TEXT DEFAULT NULL"),
        ("superseded_at", "TEXT DEFAULT NULL"),
        ("superseded_note", "TEXT DEFAULT NULL"),
    )

    def _migrate_to_v3_8(self, conn: sqlite3.Connection):
        """Migrate to v3.8: an owner can mark a document as replaced by another.

        ``superseded_by`` is the document_id of the current version; retrieval
        demotes (never hides) the older document and labels results with the
        replacement. Additive, nullable columns.
        """
        existing = self._get_table_columns(conn, "documents")
        for column, ddl in self._SUPERSEDE_COLUMNS:
            if column not in existing:
                conn.execute(f"ALTER TABLE documents ADD COLUMN {column} {ddl}")
        logger.info("Added superseded_* columns to documents table")

    _DOCUMENT_FIGURES_DDL = """
        CREATE TABLE IF NOT EXISTS document_figures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id TEXT NOT NULL,
            figure_number INTEGER NOT NULL,
            page_number INTEGER NOT NULL,
            position INTEGER NOT NULL DEFAULT 1,
            path TEXT NOT NULL,
            width INTEGER DEFAULT NULL,
            height INTEGER DEFAULT NULL,
            byte_size INTEGER NOT NULL DEFAULT 0,
            content_hash TEXT DEFAULT NULL,
            caption TEXT DEFAULT NULL,
            description TEXT DEFAULT NULL,
            UNIQUE (document_id, figure_number)
        )
    """
    _DOCUMENT_FIGURES_INDEX_DDL = """
        CREATE INDEX IF NOT EXISTS idx_document_figures_page
        ON document_figures(document_id, page_number)
    """

    def _migrate_to_v3_9(self, conn: sqlite3.Connection):
        """Migrate to v3.9: figures embedded in documents.

        Pictures are pulled out of PDFs, DOCX, PPTX and saved HTML at index
        time and stored beside the collection's documents; this table says
        which page each belongs to, how big it is, and what its caption (and,
        with vision OCR configured, its description) says. Documents indexed
        before this gain their figures on re-index. Additive.
        """
        conn.execute(self._DOCUMENT_FIGURES_DDL)
        conn.execute(self._DOCUMENT_FIGURES_INDEX_DDL)
        logger.info("Created document_figures table")

    def _migrate_to_v4_0(self, conn: sqlite3.Connection):
        """Migrate to v4.0: Core revision lineage, citation spans, entity-evidence links,
        hash-chained audit_verifications ledger, and registered adapter tables."""
        from services.adapters import adapter_registry
        from services.traceability_store import backfill_document_revisions, ensure_v4_core_tables

        ensure_v4_core_tables(conn)
        adapter_registry.ensure_all_schemas(conn)
        backfilled = backfill_document_revisions(conn)
        logger.info(
            "Migrated metadata database to v4.0 traceability schema (backfilled %d document_revisions)",
            backfilled,
        )

    # ── Figures ───────────────────────────────────────────────────────────

    _FIGURE_COLUMNS = ("document_id", "figure_number", "page_number", "position", "path",
                       "width", "height", "byte_size", "content_hash", "caption", "description")

    def replace_figures(self, document_id: str, rows: List[dict]) -> None:
        """Record a document's figures, replacing whatever was recorded before."""
        with sqlite_connect(self.db_path) as conn:
            conn.execute("DELETE FROM document_figures WHERE document_id = ?", (document_id,))
            if rows:
                marks = ",".join("?" for _ in self._FIGURE_COLUMNS)
                conn.executemany(
                    f"INSERT INTO document_figures ({', '.join(self._FIGURE_COLUMNS)}) VALUES ({marks})",
                    [tuple(row.get(c) for c in self._FIGURE_COLUMNS) for row in rows],
                )
            conn.commit()

    @staticmethod
    def _figure_row(row: sqlite3.Row) -> dict:
        return {k: row[k] for k in row.keys()}

    def get_figures(self, document_id: str) -> List[dict]:
        """A document's figures in document order (figure_number)."""
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM document_figures WHERE document_id = ? ORDER BY figure_number",
                (document_id,),
            ).fetchall()
        return [self._figure_row(r) for r in rows]

    def get_figure(self, document_id: str, figure_number: int) -> Optional[dict]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM document_figures WHERE document_id = ? AND figure_number = ?",
                (document_id, int(figure_number)),
            ).fetchone()
        return self._figure_row(row) if row else None

    def get_figures_for_pages(self, pages) -> List[dict]:
        """Figures on the given (document_id, page_number) pairs, in page order."""
        pairs = sorted({(str(d), int(p)) for d, p in pages})
        if not pairs:
            return []
        out: List[dict] = []
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            # Half the IN-clause batch: two parameters per pair.
            step = max(1, self._IN_CLAUSE_BATCH // 2)
            for start in range(0, len(pairs), step):
                batch = pairs[start:start + step]
                where = " OR ".join("(document_id = ? AND page_number = ?)" for _ in batch)
                params = [v for pair in batch for v in pair]
                out.extend(self._figure_row(r) for r in conn.execute(
                    f"SELECT * FROM document_figures WHERE {where} "
                    f"ORDER BY document_id, page_number, position, figure_number",
                    params,
                ))
        return out

    def delete_figures(self, document_id: str) -> int:
        with sqlite_connect(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM document_figures WHERE document_id = ?", (document_id,))
            conn.commit()
            return cursor.rowcount

    def get_figure_storage_bytes(self) -> int:
        """Bytes of extracted figures this collection stores."""
        with sqlite_connect(self.db_path) as conn:
            row = conn.execute("SELECT COALESCE(SUM(byte_size), 0) FROM document_figures").fetchone()
            return int(row[0] or 0)

    def _backfill_entities(self, max_per_chunk: int = 20) -> int:
        """Extract entities for every chunk that has none yet.

        Runs outside the migration transaction (it can be slow on a large
        corpus) but is safe to interrupt and re-run: only chunks with zero
        entity rows are processed. Returns the number of chunks processed.
        """
        from services.entity_graph import extract_entities

        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute("""
                SELECT c.chunk_id, c.text FROM chunks c
                LEFT JOIN chunk_entities e ON e.chunk_id = c.chunk_id
                WHERE e.chunk_id IS NULL
            """).fetchall()

        registry = self.load_entity_registry() or None
        processed = 0
        batch: List[tuple] = []
        with sqlite_connect(self.db_path) as conn:
            for chunk_id, text in rows:
                for ent in extract_entities(text or "", max_per_chunk=max_per_chunk, registry=registry):
                    batch.append((chunk_id, ent))
                processed += 1
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO chunk_entities (chunk_id, entity) VALUES (?, ?)",
                        batch,
                    )
                    conn.commit()
                    batch.clear()
            if batch:
                conn.executemany(
                    "INSERT OR IGNORE INTO chunk_entities (chunk_id, entity) VALUES (?, ?)",
                    batch,
                )
                conn.commit()
        if processed:
            logger.info(f"Backfilled entities for {processed} chunk(s)")
        return processed

    def backfill_entities_if_empty(self, max_per_chunk: int = 20) -> int:
        """Public hook: called after opening a store whose schema is current.
        No-op for fresh or fully-extracted databases."""
        with sqlite_connect(self.db_path) as conn:
            has_chunks = conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone()
            if not has_chunks:
                return 0
            table_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_entities'"
            ).fetchone()
            if not table_exists:
                return 0
        return self._backfill_entities(max_per_chunk=max_per_chunk)

    def add_chunk_entities(self, chunk_entities: Dict[str, List[str]]):
        """Record extracted entities for chunks. ``chunk_entities`` maps
        chunk_id -> list of normalized entity strings."""
        rows = [
            (chunk_id, ent)
            for chunk_id, entities in chunk_entities.items()
            for ent in entities
        ]
        if not rows:
            return
        with sqlite_connect(self.db_path) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO chunk_entities (chunk_id, entity) VALUES (?, ?)",
                rows,
            )
            conn.commit()

    def _ensure_entity_registry_tables(self, conn: sqlite3.Connection) -> None:
        """Create curated entity_registry and entity_aliases tables if missing."""
        conn.execute("""
            CREATE TABLE IF NOT EXISTS entity_registry (
                entity_id TEXT PRIMARY KEY,
                canonical_name TEXT NOT NULL,
                entity_type TEXT NOT NULL DEFAULT 'entity',
                metadata TEXT NOT NULL DEFAULT '{}'
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_entity_registry_type
            ON entity_registry(entity_type)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS entity_aliases (
                alias_norm TEXT PRIMARY KEY,
                alias TEXT NOT NULL,
                entity_id TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_entity_aliases_entity
            ON entity_aliases(entity_id)
        """)

    def upsert_entity_registry(
        self,
        entries: List[Dict[str, Any]],
        *,
        replace: bool = False,
    ) -> Dict[str, Any]:
        """Insert or update curated entities and their aliases.

        If ``replace=True``, existing registry rows are cleared first.
        """
        from services.entity_registry import normalize_registry_entries

        normalized = normalize_registry_entries(entries)
        with sqlite_connect(self.db_path) as conn:
            self._ensure_entity_registry_tables(conn)
            if replace:
                conn.execute("DELETE FROM entity_aliases")
                conn.execute("DELETE FROM entity_registry")
            for entry in normalized:
                eid = entry["entity_id"]
                conn.execute(
                    "INSERT OR REPLACE INTO entity_registry "
                    "(entity_id, canonical_name, entity_type, metadata) VALUES (?, ?, ?, ?)",
                    (eid, entry["canonical_name"], entry["entity_type"], json.dumps(entry["metadata"])),
                )
                conn.execute("DELETE FROM entity_aliases WHERE entity_id = ?", (eid,))
                alias_rows = []
                for alias in [entry["canonical_name"], *entry["aliases"]]:
                    alias_rows.append((alias.lower(), alias, eid))
                conn.executemany(
                    "INSERT OR REPLACE INTO entity_aliases (alias_norm, alias, entity_id) VALUES (?, ?, ?)",
                    alias_rows,
                )
            self._bump_metadata_rev(conn)
            conn.commit()
            total = conn.execute("SELECT COUNT(*) FROM entity_registry").fetchone()[0]
        return {"upserted": len(normalized), "total": int(total), "replaced": replace}

    def list_entity_registry(
        self,
        entity_type: Optional[str] = None,
        q: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """List curated registry entries with their aliases."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_entity_registry_tables(conn)
            conn.row_factory = sqlite3.Row
            clauses: List[str] = []
            params: List[Any] = []
            if entity_type:
                clauses.append("LOWER(entity_type) = ?")
                params.append(entity_type.strip().lower())
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT entity_id, canonical_name, entity_type, metadata FROM entity_registry {where} "
                "ORDER BY entity_type, canonical_name",
                params,
            ).fetchall()
            alias_map: Dict[str, List[str]] = {}
            for a_row in conn.execute("SELECT entity_id, alias FROM entity_aliases ORDER BY rowid").fetchall():
                alias_map.setdefault(a_row[0], []).append(a_row[1])

        out: List[Dict[str, Any]] = []
        q_low = (q or "").strip().lower()
        for r in rows:
            eid = r["entity_id"]
            canonical = r["canonical_name"]
            aliases = [a for a in alias_map.get(eid, []) if a.lower() != canonical.lower()]
            try:
                meta = json.loads(r["metadata"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            if q_low:
                hay = " ".join([eid, canonical, *aliases]).lower()
                if q_low not in hay:
                    continue
            out.append({
                "entity_id": eid,
                "canonical_name": canonical,
                "entity_type": r["entity_type"],
                "aliases": aliases,
                "metadata": meta,
            })
        return out

    def delete_entity_registry_entry(self, entity_id: str) -> bool:
        """Delete one curated entity and its aliases."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_entity_registry_tables(conn)
            conn.execute("DELETE FROM entity_aliases WHERE entity_id = ?", (entity_id,))
            cur = conn.execute("DELETE FROM entity_registry WHERE entity_id = ?", (entity_id,))
            if cur.rowcount:
                self._bump_metadata_rev(conn)
            conn.commit()
            return cur.rowcount > 0

    def clear_entity_registry(self) -> int:
        """Remove all curated registry entries and aliases."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_entity_registry_tables(conn)
            conn.execute("DELETE FROM entity_aliases")
            cur = conn.execute("DELETE FROM entity_registry")
            if cur.rowcount:
                self._bump_metadata_rev(conn)
            conn.commit()
            return cur.rowcount

    def load_entity_registry(self):
        """Load the collection's curated EntityRegistry (empty if none configured)."""
        from services.entity_registry import EntityRegistry

        entries = self.list_entity_registry()
        return EntityRegistry(entries)

    def rebuild_chunk_entities(self, max_per_chunk: int = 20) -> int:
        """Re-extract chunk_entities for every chunk using the current curated registry."""
        from services.entity_graph import extract_entities

        registry = self.load_entity_registry() or None
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute("SELECT chunk_id, text FROM chunks").fetchall()
            conn.execute("DELETE FROM chunk_entities")
            batch: List[tuple] = []
            processed = 0
            for chunk_id, text in rows:
                for ent in extract_entities(text or "", max_per_chunk=max_per_chunk, registry=registry):
                    batch.append((chunk_id, ent))
                processed += 1
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO chunk_entities (chunk_id, entity) VALUES (?, ?)",
                        batch,
                    )
                    batch.clear()
            if batch:
                conn.executemany(
                    "INSERT OR IGNORE INTO chunk_entities (chunk_id, entity) VALUES (?, ?)",
                    batch,
                )
            self._bump_metadata_rev(conn)
            conn.commit()
        return processed

    def list_collection_entities(
        self,
        *,
        entity_type: Optional[str] = None,
        registry_only: bool = False,
        q: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List entities present in this collection with document counts and registry typing."""
        registry = self.load_entity_registry()
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute("""
                SELECT e.entity, COUNT(DISTINCT c.document_id) AS doc_count, COUNT(*) AS chunk_count
                FROM chunk_entities e
                JOIN chunks c ON c.chunk_id = e.chunk_id
                GROUP BY e.entity
                ORDER BY doc_count DESC, chunk_count DESC, e.entity ASC
            """).fetchall()

        q_low = (q or "").strip().lower()
        want_type = (entity_type or "").strip().lower()
        out: List[Dict[str, Any]] = []
        for ent_key, doc_count, chunk_count in rows:
            reg = registry.get(ent_key)
            if registry_only and reg is None:
                continue
            etype = reg["entity_type"] if reg else "entity"
            label = reg["canonical_name"] if reg else ent_key
            aliases = reg["aliases"] if reg else []
            meta = reg["metadata"] if reg else {}
            if want_type and etype != want_type:
                continue
            if q_low:
                hay = " ".join([ent_key, label, *aliases]).lower()
                if q_low not in hay:
                    continue
            out.append({
                "id": ent_key,
                "label": label,
                "entity_type": etype,
                "source": "registry" if reg else "heuristic",
                "aliases": aliases,
                "metadata": meta,
                "document_count": int(doc_count),
                "chunk_count": int(chunk_count),
            })
            if len(out) >= limit:
                break
        return out

    def entity_document_frequency(self) -> Dict[str, int]:
        """Entity -> number of distinct chunks containing it (the 'document
        frequency' in IR terms, where a chunk is the document)."""
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT entity, COUNT(*) FROM chunk_entities GROUP BY entity"
            ).fetchall()
        return {entity: count for entity, count in rows}

    def find_chunks_by_entities(
        self,
        entities: List[str],
        allowed_chunk_ids: Optional[set] = None,
        min_shared: int = 1,
        limit: int = 100,
    ) -> Dict[str, Set[str]]:
        """Chunks mentioning one or more of ``entities``.

        Returns chunk_id -> set of the queried entities it mentions. Only
        chunks sharing at least ``min_shared`` distinct entities with the
        query are returned — callers pass min_shared=2 to require a real
        cross-entity link. ``allowed_chunk_ids`` applies the same metadata
        pre-filter the vector search uses.
        """
        if not entities:
            return {}
        result: Dict[str, Set[str]] = {}
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(entities), self._IN_CLAUSE_BATCH):
                batch = entities[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(f"""
                    SELECT chunk_id, entity FROM chunk_entities
                    WHERE entity IN ({placeholders})
                """, batch).fetchall()
                for chunk_id, entity in rows:
                    if allowed_chunk_ids is not None and chunk_id not in allowed_chunk_ids:
                        continue
                    result.setdefault(chunk_id, set()).add(entity)
        if min_shared > 1:
            result = {
                cid: shared for cid, shared in result.items()
                if len(shared) >= min_shared
            }
        # Deterministic cap: most-connected chunks first.
        if len(result) > limit:
            result = dict(
                sorted(result.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:limit]
            )
        return result

    def get_entities_for_chunks(self, chunk_ids: List[str]) -> Dict[str, List[str]]:
        """Batch-fetch normalized entities for chunks, in insertion order.

        Returns chunk_id -> ordered list of entity strings. Missing chunks
        are simply absent from the result. Mirrors the batching pattern of
        ``get_chunks_by_chunk_ids`` so large documents don't trip SQLite's
        host-parameter limit.
        """
        wanted = list(dict.fromkeys(chunk_ids))
        if not wanted:
            return {}
        result: Dict[str, List[str]] = {}
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(f"""
                    SELECT chunk_id, entity FROM chunk_entities
                    WHERE chunk_id IN ({placeholders})
                    ORDER BY rowid
                """, batch).fetchall()
                for chunk_id, entity in rows:
                    result.setdefault(chunk_id, []).append(entity)
        return result

    def first_chunk_matching(self, document_ids: List[str], like_terms: Tuple[str, ...],
                             pattern: "re.Pattern[str]") -> Dict[str, Tuple[int, int]]:
        """Where each document first prints something matching ``pattern``, as
        ``document_id -> (page_number, chunk_index)``. ``like_terms`` narrow the
        scan in SQL, so only candidate chunks have their text read."""
        if not document_ids or not like_terms:
            return {}
        result: Dict[str, Tuple[int, int]] = {}
        wanted = list(dict.fromkeys(document_ids))
        any_term = " OR ".join("text LIKE ?" for _ in like_terms)
        likes = [f"%{term}%" for term in like_terms]
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(f"""
                    SELECT document_id, page_number, chunk_index, text FROM chunks
                    WHERE document_id IN ({placeholders}) AND ({any_term})
                    ORDER BY document_id, page_number, chunk_index
                """, [*batch, *likes]).fetchall()
                for document_id, page, index, text in rows:
                    if document_id not in result and pattern.search(text or ""):
                        result[document_id] = (page, index)
        return result

    def entities_by_document(self, document_ids: List[str],
                             stop_at: Optional[Dict[str, Tuple[int, int]]] = None) -> Dict[str, Set[str]]:
        """Each document's distinct entities, every asked document present even
        with none. A document in ``stop_at`` counts only its chunks before that
        ``(page_number, chunk_index)``."""
        wanted = list(dict.fromkeys(document_ids))
        result: Dict[str, Set[str]] = {doc: set() for doc in wanted}
        stop_at = stop_at or {}
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(f"""
                    SELECT c.document_id, c.page_number, c.chunk_index, e.entity
                    FROM chunk_entities e JOIN chunks c ON c.chunk_id = e.chunk_id
                    WHERE c.document_id IN ({placeholders})
                """, batch).fetchall()
                for document_id, page, index, entity in rows:
                    stop = stop_at.get(document_id)
                    if stop is None or (page, index) < stop:
                        result[document_id].add(entity)
        return result

    def set_chunk_boost(self, chunk_id: str, boost: float, note: str = "") -> None:
        """Set (or clear) a manual ranking intervention for one chunk.

        ``boost`` is clamped to [-1, 1] so a typo cannot push a score off
        its intended scale; a zero value deletes the row so an untouched
        chunk and a deliberately-neutralized one are indistinguishable.
        """
        from datetime import datetime, timezone

        boost = max(-1.0, min(1.0, float(boost)))
        with sqlite_connect(self.db_path) as conn:
            if boost == 0.0:
                conn.execute(
                    "DELETE FROM chunk_boosts WHERE chunk_id = ?", (chunk_id,)
                )
            else:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO chunk_boosts (chunk_id, boost, note, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (chunk_id, boost, (note or "").strip() or None,
                     datetime.now(timezone.utc).isoformat()),
                )
            conn.commit()

    def get_chunk_boosts(self, chunk_ids: List[str]) -> Dict[str, float]:
        """Batch-fetch manual boosts for chunks (chunk_id -> boost value)."""
        wanted = list(dict.fromkeys(chunk_ids))
        if not wanted:
            return {}
        result: Dict[str, float] = {}
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(f"""
                    SELECT chunk_id, boost FROM chunk_boosts
                    WHERE chunk_id IN ({placeholders})
                """, batch).fetchall()
                for chunk_id, boost in rows:
                    result[chunk_id] = float(boost)
        return result

    def get_all_chunk_boosts(self) -> Dict[str, Dict[str, Any]]:
        """Every manual boost row (chunk_id -> {boost, note, updated_at}).

        Backs the inspector so a reviewer can see and clear prior
        interventions. Small by nature — people pin a handful of chunks.
        """
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute("""
                SELECT chunk_id, boost, note, updated_at FROM chunk_boosts
            """).fetchall()
        return {
            chunk_id: {"boost": float(boost), "note": note, "updated_at": updated_at}
            for chunk_id, boost, note, updated_at in rows
        }

    # ── Retrieval coverage (services/coverage_report.py) ────────────────

    def servable_chunk_refs(self) -> List[tuple]:
        """``(chunk_id, document_id)`` for every chunk of a servable document.

        Ids only, in a stable order (document, then insertion), so a
        sampler can pick from a very large collection without loading any
        text. Quarantined documents are excluded here and not merely
        filtered later: a coverage run must not even read their chunks.
        """
        from services.content_policy import HIDDEN_STATUSES

        marks = ", ".join("?" for _ in HIDDEN_STATUSES)
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            rows = conn.execute(
                "SELECT c.chunk_id, c.document_id FROM chunks c "
                "JOIN documents d ON d.document_id = c.document_id "
                f"WHERE COALESCE(d.policy_status, 'clear') NOT IN ({marks}) "
                "ORDER BY c.document_id, c.id", list(HIDDEN_STATUSES)).fetchall()
        return [(r[0], r[1]) for r in rows]

    def save_coverage_report(self, report: Dict[str, Any]) -> None:
        """Keep ``report`` as this collection's latest (replacing the last)."""
        from datetime import datetime, timezone

        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO coverage_report (id, report, created_at) VALUES (1, ?, ?)",
                (json.dumps(report), datetime.now(timezone.utc).isoformat()))
            conn.commit()

    def get_coverage_report(self) -> Optional[Dict[str, Any]]:
        """The latest stored report, or None (also None if the row is unreadable)."""
        with sqlite_connect(self.db_path) as conn:
            row = conn.execute("SELECT report FROM coverage_report WHERE id = 1").fetchone()
        if not row:
            return None
        try:
            report = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return report if isinstance(report, dict) else None

    def add_coverage_question(self, question: str, expected_documents: List[Dict[str, str]],
                              created_by: Optional[str] = None) -> int:
        """Store an owner question with the documents that should answer it.

        ``expected_documents`` is ``[{"document_id", "filename"}, ...]`` -
        the filename is a snapshot so a question stays readable after its
        document is deleted.
        """
        from datetime import datetime, timezone

        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute(
                "INSERT INTO coverage_questions (question, expected_documents, created_by, created_at) "
                "VALUES (?, ?, ?, ?)",
                (question, json.dumps(expected_documents), created_by,
                 datetime.now(timezone.utc).isoformat()))
            conn.commit()
            return int(cur.lastrowid)

    def list_coverage_questions(self) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, question, expected_documents, created_by, created_at "
                "FROM coverage_questions ORDER BY id").fetchall()
        out = []
        for qid, question, expected, created_by, created_at in rows:
            try:
                docs = json.loads(expected)
            except (TypeError, ValueError):
                docs = []
            out.append({"id": qid, "question": question, "expected_documents": docs,
                        "created_by": created_by, "created_at": created_at})
        return out

    def delete_coverage_question(self, question_id: int) -> bool:
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute("DELETE FROM coverage_questions WHERE id = ?", (int(question_id),))
            conn.commit()
            return cur.rowcount > 0

    # ── Tasks and skills (api/tasks.py) ────────────────────────────────────
    #
    # A task cites the documents that govern it; a skill the documents that
    # teach it. ``documents`` is a JSON snapshot of
    # ``[{"document_id", "filename"}, ...]`` like a coverage question's, so a
    # row stays readable after its document is deleted.

    @staticmethod
    def _task_skill_row(row) -> Dict[str, Any]:
        def load(text, fallback):
            try:
                value = json.loads(text)
            except (TypeError, ValueError):
                return fallback
            return value if isinstance(value, list) else fallback

        return {"id": row[0], "name": row[1], "description": row[2],
                "documents": load(row[3], []), "created_by": row[4], "created_at": row[5]}

    def add_skill(self, name: str, description: str, documents: List[Dict[str, str]],
                  created_by: Optional[str] = None) -> int:
        from datetime import datetime, timezone

        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute(
                "INSERT INTO skills (name, description, documents, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, description, json.dumps(documents), created_by,
                 datetime.now(timezone.utc).isoformat()))
            conn.commit()
            return int(cur.lastrowid)

    def list_skills(self) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, name, description, documents, created_by, created_at "
                "FROM skills ORDER BY name COLLATE NOCASE, id").fetchall()
        return [self._task_skill_row(row) for row in rows]

    def update_skill(self, skill_id: int, name: Optional[str] = None,
                     description: Optional[str] = None,
                     documents: Optional[List[Dict[str, str]]] = None) -> bool:
        sets, args = [], []
        if name is not None:
            sets.append("name = ?"); args.append(name)
        if description is not None:
            sets.append("description = ?"); args.append(description)
        if documents is not None:
            sets.append("documents = ?"); args.append(json.dumps(documents))
        if not sets:
            return self.get_skill(int(skill_id)) is not None
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute(f"UPDATE skills SET {', '.join(sets)} WHERE id = ?",
                               (*args, int(skill_id)))
            conn.commit()
            return cur.rowcount > 0

    def get_skill(self, skill_id: int) -> Optional[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT id, name, description, documents, created_by, created_at "
                "FROM skills WHERE id = ?", (int(skill_id),)).fetchone()
        return self._task_skill_row(row) if row else None

    def delete_skill(self, skill_id: int) -> bool:
        """Remove a skill, and its id from every task that drew on it."""
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute("DELETE FROM skills WHERE id = ?", (int(skill_id),))
            if cur.rowcount == 0:
                conn.commit()
                return False
            for tid, ids in conn.execute("SELECT id, skill_ids FROM tasks").fetchall():
                try:
                    loaded = json.loads(ids)
                except (TypeError, ValueError):
                    continue
                if not isinstance(loaded, list):
                    continue
                kept = []
                for value in loaded:
                    try:
                        kept_id = int(value)
                    except (TypeError, ValueError):
                        continue
                    if kept_id != int(skill_id):
                        kept.append(kept_id)
                conn.execute("UPDATE tasks SET skill_ids = ? WHERE id = ?",
                             (json.dumps(kept), tid))
            conn.commit()
            return True

    def add_task(self, name: str, description: str, documents: List[Dict[str, str]],
                 skill_ids: List[int], created_by: Optional[str] = None) -> int:
        from datetime import datetime, timezone

        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute(
                "INSERT INTO tasks (name, description, documents, skill_ids, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (name, description, json.dumps(documents), json.dumps(skill_ids), created_by,
                 datetime.now(timezone.utc).isoformat()))
            conn.commit()
            return int(cur.lastrowid)

    def list_tasks(self) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, name, description, documents, skill_ids, created_by, created_at "
                "FROM tasks ORDER BY name COLLATE NOCASE, id").fetchall()
        out = []
        for tid, name, description, documents, skill_ids, created_by, created_at in rows:
            skills: List[int] = []
            try:
                loaded = json.loads(skill_ids)
            except (TypeError, ValueError):
                loaded = None
            if isinstance(loaded, list):
                for value in loaded:
                    try:
                        skills.append(int(value))
                    except (TypeError, ValueError):
                        continue
            try:
                docs = json.loads(documents)
            except (TypeError, ValueError):
                docs = []
            out.append({"id": tid, "name": name, "description": description,
                        "documents": docs if isinstance(docs, list) else [],
                        "skill_ids": skills,
                        "created_by": created_by, "created_at": created_at})
        return out

    def update_task(self, task_id: int, name: Optional[str] = None,
                    description: Optional[str] = None,
                    documents: Optional[List[Dict[str, str]]] = None,
                    skill_ids: Optional[List[int]] = None) -> bool:
        sets, args = [], []
        if name is not None:
            sets.append("name = ?"); args.append(name)
        if description is not None:
            sets.append("description = ?"); args.append(description)
        if documents is not None:
            sets.append("documents = ?"); args.append(json.dumps(documents))
        if skill_ids is not None:
            sets.append("skill_ids = ?"); args.append(json.dumps(skill_ids))
        if not sets:
            return any(t["id"] == int(task_id) for t in self.list_tasks())
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?",
                               (*args, int(task_id)))
            conn.commit()
            return cur.rowcount > 0

    def delete_task(self, task_id: int) -> bool:
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (int(task_id),))
            conn.commit()
            return cur.rowcount > 0

    def _ensure_v3_1_columns(self, conn: sqlite3.Connection):
        """Ensure v3.1+ columns exist (defensive migration for runtime checks).

        A new database gets its columns here, on first use, and a new collection's
        first searches arrive together. One at a time, or two of them both see a
        column missing and the second ALTER TABLE fails with "duplicate column".
        """
        with self._columns_lock:
            self._add_missing_columns(conn)

    def _add_missing_columns(self, conn: sqlite3.Connection):
        # Info, not warning: every new collection's database comes through
        # here on first use, so on a fresh install this is routine, not a sign
        # that anything was wrong.
        doc_columns = self._get_table_columns(conn, "documents")
        migrated = False
        if "source_path" not in doc_columns:
            logger.info("Running defensive v3.1 migration - columns were missing")
            self._migrate_to_v3_1(conn)
            migrated = True
        if "injection_warnings" not in doc_columns:
            logger.info("Running defensive v3.2 migration - injection_warnings column missing")
            self._migrate_to_v3_2(conn)
            migrated = True
        if "policy_status" not in doc_columns:
            logger.info("Running defensive v3.3 migration - governance columns missing")
            self._migrate_to_v3_3(conn)
            migrated = True
        if "file_size" not in doc_columns:
            logger.info("Running defensive v3.4 migration - file_size column missing")
            self._migrate_to_v3_4(conn)
            migrated = True
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_entities'"
        ).fetchone():
            logger.info("Running defensive v3.5 migration - chunk_entities table missing")
            self._migrate_to_v3_5(conn)
            migrated = True
        if "symbol_name" not in self._get_table_columns(conn, "chunks"):
            logger.info("Running defensive v3.6 migration - chunk symbol columns missing")
            self._migrate_to_v3_6(conn)
            migrated = True
        if "injection_review" not in self._get_table_columns(conn, "documents"):
            logger.info("Running defensive v3.7 migration - injection_review column missing")
            self._migrate_to_v3_7(conn)
            migrated = True
        if "superseded_by" not in self._get_table_columns(conn, "documents"):
            logger.info("Running defensive v3.8 migration - superseded_by column missing")
            self._migrate_to_v3_8(conn)
            migrated = True
        # Additive and nullable, so it needs no schema version of its own.
        if "sensitivity_manual" not in self._get_table_columns(conn, "documents"):
            # A person's decision about this document's label (set or taken
            # off) outlives a re-index of the same bytes.
            conn.execute("ALTER TABLE documents ADD COLUMN sensitivity_manual INTEGER DEFAULT NULL")
            conn.commit()
        # Additive and nullable, so it needs no schema version of its own.
        if "classification" not in self._get_table_columns(conn, "documents"):
            conn.execute("ALTER TABLE documents ADD COLUMN classification TEXT DEFAULT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_classification "
                         "ON documents(classification) WHERE classification IS NOT NULL")
            conn.commit()
        # Additive and nullable too: where a source is published on the web.
        if "public_url" not in self._get_table_columns(conn, "documents"):
            conn.execute("ALTER TABLE documents ADD COLUMN public_url TEXT DEFAULT NULL")
            conn.commit()
        # Additive and nullable: who wrote an agent's note (its token's name, D2).
        if "written_by" not in self._get_table_columns(conn, "documents"):
            conn.execute("ALTER TABLE documents ADD COLUMN written_by TEXT DEFAULT NULL")
            conn.commit()
        if migrated:
            conn.execute("""
                INSERT OR REPLACE INTO schema_info (key, value)
                VALUES ('version', ?)
            """, (SCHEMA_VERSION,))
            conn.commit()

    def _get_table_columns(self, conn: sqlite3.Connection, table_name: str) -> set:
        """Get set of column names for a table."""
        cursor = conn.execute(f"PRAGMA table_info({table_name})")
        return {row[1] for row in cursor.fetchall()}

    def add_chunks(self, chunks: List[dict]):
        """
        Add chunk metadata to the database.

        Args:
            chunks: List of chunk metadata dictionaries
        """
        with sqlite_connect(self.db_path) as conn:
            conn.executemany("""
                INSERT OR REPLACE INTO chunks
                (chunk_id, document_id, filename, page_number, chunk_index, text,
                 source_format, extraction_method, csv_row_number, csv_columns, csv_values,
                 language, symbol_name, symbol_type, line_start, line_end)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (
                    chunk["chunk_id"],
                    chunk["document_id"],
                    chunk["filename"],
                    chunk["page_number"],
                    chunk["chunk_index"],
                    chunk["text"],
                    chunk.get("source_format"),
                    chunk.get("extraction_method", "text"),
                    chunk.get("csv_row_number"),
                    json.dumps(chunk["csv_columns"]) if chunk.get("csv_columns") else None,
                    json.dumps(chunk["csv_values"]) if chunk.get("csv_values") else None,

                    chunk.get("language"),

                    chunk.get("symbol_name"),

                    chunk.get("symbol_type"),

                    chunk.get("line_start"),

                    chunk.get("line_end"),
                )
                for chunk in chunks
            ])
            conn.commit()

        logger.debug(f"Added {len(chunks)} chunks to metadata store")

    @staticmethod
    def _row_to_chunk(row: sqlite3.Row) -> dict:
        """Convert a chunks row to a dict, decoding JSON-encoded CSV fields."""
        result = dict(row)
        if result.get("csv_columns"):
            result["csv_columns"] = json.loads(result["csv_columns"])
        if result.get("csv_values"):
            result["csv_values"] = json.loads(result["csv_values"])
        return result

    # SQLite's default host-parameter limit is 999; stay under it when
    # expanding IN (...) clauses.
    _IN_CLAUSE_BATCH = 900

    def get_chunks_by_chunk_ids(self, chunk_ids: List[str]) -> Dict[str, dict]:
        """
        Batch-fetch chunk metadata by chunk_id (uses the idx_chunk_id index).

        Args:
            chunk_ids: Chunk identifiers to fetch

        Returns:
            Dict mapping chunk_id -> chunk metadata dict (missing ids omitted)
        """
        wanted = list(dict.fromkeys(chunk_ids))
        if not wanted:
            return {}

        results: Dict[str, dict] = {}
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                cursor = conn.execute(f"""
                    SELECT chunk_id, document_id, filename, page_number, chunk_index, text,
                           source_format, extraction_method, csv_row_number, csv_columns, csv_values,
                           language, symbol_name, symbol_type, line_start, line_end
                    FROM chunks
                    WHERE chunk_id IN ({placeholders})
                """, batch)
                for row in cursor.fetchall():
                    chunk = self._row_to_chunk(row)
                    results[chunk["chunk_id"]] = chunk
        return results

    def get_ids_for_chunk_ids(self, chunk_ids) -> Dict[str, int]:
        """
        Map chunk_ids to their stable SQLite row ids (used as FAISS ids).

        Args:
            chunk_ids: Iterable of chunk identifiers

        Returns:
            Dict mapping chunk_id -> chunks.id (missing ids omitted)
        """
        wanted = list(dict.fromkeys(chunk_ids))
        if not wanted:
            return {}

        results: Dict[str, int] = {}
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                cursor = conn.execute(
                    f"SELECT chunk_id, id FROM chunks WHERE chunk_id IN ({placeholders})",
                    batch,
                )
                for chunk_id, row_id in cursor.fetchall():
                    results[chunk_id] = row_id
        return results

    def get_chunks_by_rowids(self, row_ids) -> Dict[int, dict]:
        """
        Batch-fetch chunk metadata by SQLite row id (primary-key lookup).

        Args:
            row_ids: Iterable of chunks.id values (FAISS ids)

        Returns:
            Dict mapping row id -> chunk metadata dict (missing ids omitted)
        """
        wanted = sorted({int(i) for i in row_ids})
        if not wanted:
            return {}

        results: Dict[int, dict] = {}
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                cursor = conn.execute(f"""
                    SELECT id, chunk_id, document_id, filename, page_number, chunk_index, text,
                           source_format, extraction_method, csv_row_number, csv_columns, csv_values
                    FROM chunks
                    WHERE id IN ({placeholders})
                """, batch)
                for row in cursor.fetchall():
                    chunk = self._row_to_chunk(row)
                    results[chunk.pop("id")] = chunk
        return results

    def get_document_chunk_rowids(self, document_id: str) -> List[int]:
        """
        Get the SQLite row ids (FAISS ids) for all chunks of a document.

        Args:
            document_id: Document identifier

        Returns:
            List of chunks.id values, ordered by insertion
        """
        with sqlite_connect(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT id FROM chunks WHERE document_id = ? ORDER BY id",
                (document_id,),
            )
            return [row[0] for row in cursor.fetchall()]

    def get_all_rowids_ordered(self) -> List[int]:
        """
        All chunk row ids in insertion order.

        Position i in this list corresponds to FAISS position i in a legacy
        (pre-IDMap) index — used once to migrate old indexes to id-mapped ones.
        """
        with sqlite_connect(self.db_path) as conn:
            cursor = conn.execute("SELECT id FROM chunks ORDER BY id")
            return [row[0] for row in cursor.fetchall()]

    def iter_rowid_texts(self, batch_size: int = 256):
        """Stream lists of (rowid, text, filename) in id order - the FAISS id
        and what it embeds (services/indexing/embedding_text.py), which is
        all a re-embed needs."""
        conn = sqlite_connect(self.db_path)
        try:
            cursor = conn.execute("SELECT id, text, filename FROM chunks ORDER BY id")
            while True:
                rows = cursor.fetchmany(batch_size)
                if not rows:
                    break
                yield rows
        finally:
            conn.close()

    # ── What produced the vectors ────────────────────────────────────────
    # A small key/value table in the collection's own database, so the index
    # describes itself wherever it is copied. Created on first use rather
    # than by a schema migration: older databases simply have no answer.

    def set_index_info(self, info: Dict[str, Any]) -> None:
        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS index_info (key TEXT PRIMARY KEY, value TEXT)"
            )
            conn.executemany(
                "INSERT OR REPLACE INTO index_info (key, value) VALUES (?, ?)",
                [(k, json.dumps(v)) for k, v in info.items()],
            )
            conn.commit()

    def set_document_writer(self, document_id: str, written_by: Optional[str]) -> None:
        """Record who wrote a document (an agent's token name), D2."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.execute("UPDATE documents SET written_by = ? WHERE document_id = ?", (written_by, document_id))
            conn.commit()

    def get_index_info(self) -> Dict[str, Any]:
        with sqlite_connect(self.db_path) as conn:
            try:
                rows = conn.execute("SELECT key, value FROM index_info").fetchall()
            except sqlite3.OperationalError:
                return {}
        return {k: json.loads(v) for k, v in rows}

    def get_documents_info(self, document_ids) -> Dict[str, dict]:
        """
        Batch version of get_document_info for a set of documents.

        Args:
            document_ids: Iterable of document identifiers

        Returns:
            Dict mapping document_id -> document metadata dict (missing ids omitted)
        """
        wanted = list(dict.fromkeys(document_ids))
        if not wanted:
            return {}

        results: Dict[str, dict] = {}
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                cursor = conn.execute(f"""
                    SELECT document_id, filename, num_pages, num_chunks, upload_timestamp,
                           source_format, extraction_method, embedding_model, chunk_size,
                           chunk_overlap, schema_version, source_path, source_type,
                           uploaded_by, sensitivity, policy_status, classification, written_by
                    FROM documents
                    WHERE document_id IN ({placeholders})
                """, batch)
                for row in cursor.fetchall():
                    info = dict(row)
                    results[info["document_id"]] = info
        return results

    def get_chunks_by_document(self, document_id: str) -> List[dict]:
        """
        Get all chunks for a specific document.

        Args:
            document_id: Document identifier

        Returns:
            List of chunk metadata dictionaries
        """
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT chunk_id, document_id, filename, page_number, chunk_index, text,
                       source_format, extraction_method, csv_row_number, csv_columns, csv_values,
                       language, symbol_name, symbol_type, line_start, line_end
                FROM chunks
                WHERE document_id = ?
                ORDER BY page_number, chunk_index
            """, (document_id,))

            results = []
            for row in cursor.fetchall():
                result = dict(row)
                # Decode JSON fields
                if result.get("csv_columns"):
                    result["csv_columns"] = json.loads(result["csv_columns"])
                if result.get("csv_values"):
                    result["csv_values"] = json.loads(result["csv_values"])
                results.append(result)
            return results

    def _held_document_ids(self, conn: sqlite3.Connection, document_ids: Optional[List[str]] = None) -> List[str]:
        """The quarantined documents, or those of ``document_ids`` that are."""
        from services.content_policy import HIDDEN_STATUSES

        if "policy_status" not in self._get_table_columns(conn, "documents"):
            return []
        marks = ",".join("?" for _ in HIDDEN_STATUSES)
        sql = f"SELECT document_id FROM documents WHERE policy_status IN ({marks})"
        if document_ids is None:
            return [row[0] for row in conn.execute(sql, list(HIDDEN_STATUSES))]
        held: List[str] = []
        for start in range(0, len(document_ids), self._IN_CLAUSE_BATCH):
            batch = document_ids[start:start + self._IN_CLAUSE_BATCH]
            placeholders = ",".join("?" for _ in batch)
            held.extend(row[0] for row in conn.execute(
                f"{sql} AND document_id IN ({placeholders})", [*HIDDEN_STATUSES, *batch]
            ))
        return held

    def list_document_ids(self) -> List[str]:
        """Every document id, without the cost of a full document listing."""
        with sqlite_connect(self.db_path) as conn:
            return [row[0] for row in conn.execute("SELECT document_id FROM documents")]

    def get_chunk_refs_for_documents(self, document_ids: List[str]) -> Tuple[List[int], List[str]]:
        """``(row ids, chunk ids)`` of every chunk of these documents.

        The row ids are the FAISS ids. The two lists are not aligned; each is
        for a different index.
        """
        row_ids: List[int] = []
        chunk_ids: List[str] = []
        with sqlite_connect(self.db_path) as conn:
            for start in range(0, len(document_ids), self._IN_CLAUSE_BATCH):
                batch = document_ids[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                for row_id, chunk_id in conn.execute(
                    f"SELECT id, chunk_id FROM chunks WHERE document_id IN ({placeholders})", batch
                ):
                    row_ids.append(row_id)
                    chunk_ids.append(chunk_id)
        return row_ids, chunk_ids

    def delete_document(self, document_id: str) -> int:
        """Delete one document and its chunks. Returns chunks deleted."""
        return self.delete_documents([document_id])

    def delete_documents(self, document_ids: List[str]) -> int:
        """
        Delete documents and all their chunks in one transaction.

        Args:
            document_ids: Document identifiers

        Returns:
            Number of chunks deleted
        """
        deleted = 0
        with sqlite_connect(self.db_path) as conn:
            # Reports built from a held document stay held once it is gone.
            mark_sources_withheld(conn, self._held_document_ids(conn, document_ids))
            has_superseded = "superseded_by" in self._get_table_columns(conn, "documents")

            for start in range(0, len(document_ids), self._IN_CLAUSE_BATCH):
                docs = document_ids[start:start + self._IN_CLAUSE_BATCH]
                doc_marks = ",".join("?" for _ in docs)

                # Collect chunk ids first — chunk_entities has no FK cascade, so
                # its rows must go before the chunks rows they reference vanish.
                chunk_ids = [
                    row[0] for row in conn.execute(
                        f"SELECT chunk_id FROM chunks WHERE document_id IN ({doc_marks})", docs,
                    ).fetchall()
                ]
                deleted += conn.execute(
                    f"DELETE FROM chunks WHERE document_id IN ({doc_marks})", docs,
                ).rowcount

                for chunk_start in range(0, len(chunk_ids), self._IN_CLAUSE_BATCH):
                    batch = chunk_ids[chunk_start:chunk_start + self._IN_CLAUSE_BATCH]
                    placeholders = ",".join("?" for _ in batch)
                    conn.execute(
                        f"DELETE FROM chunk_entities WHERE chunk_id IN ({placeholders})",
                        batch,
                    )
                    conn.execute(
                        f"DELETE FROM chunk_boosts WHERE chunk_id IN ({placeholders})",
                        batch,
                    )

                conn.execute(f"DELETE FROM documents WHERE document_id IN ({doc_marks})", docs)
                # Figure rows go with the document; the files are the indexer's
                # to remove (services/figures.py), as the source file is.
                conn.execute(f"DELETE FROM document_figures WHERE document_id IN ({doc_marks})", docs)
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_metadata'"
                ).fetchone():
                    conn.execute(f"DELETE FROM document_metadata WHERE document_id IN ({doc_marks})", docs)

                from services.adapters import adapter_registry
                from services.traceability_store import delete_traceability_for_documents

                delete_traceability_for_documents(conn, docs)
                adapter_registry.notify_document_deleted(conn, docs)

                # Anything that was marked as replaced by these documents is
                # current again: a pointer at a document that no longer exists
                # would demote a version nothing supersedes.
                if has_superseded:
                    conn.execute(
                        "UPDATE documents SET superseded_by = NULL, superseded_at = NULL, "
                        f"superseded_note = NULL WHERE superseded_by IN ({doc_marks})",
                        docs,
                    )

            conn.commit()

        logger.info(f"Deleted {deleted} chunks for {len(document_ids)} document(s)")
        return deleted

    def get_total_chunks(self) -> int:
        """Get total number of chunks in the store."""
        with sqlite_connect(self.db_path) as conn:
            cursor = conn.execute("SELECT COUNT(*) FROM chunks")
            return cursor.fetchone()[0]

    def get_document_stats(self) -> dict:
        """Collection totals straight from SQL: document count and page sum.

        Backs the stats endpoint the frontend polls — materializing the full
        document list just to sum two columns is pathological at 63k+
        documents, so the aggregation stays in the database.
        """
        with sqlite_connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(num_pages), 0), COALESCE(SUM(file_size), 0) FROM documents"
            ).fetchone()
            return {"total_documents": row[0], "total_pages": row[1], "storage_bytes": row[2]}

    @staticmethod
    def corpus_token(conn: sqlite3.Connection) -> str:
        """The corpus_version token, computed on an open connection."""
        row = conn.execute(
            """SELECT COUNT(*), COALESCE(MAX(upload_timestamp), ''), COALESCE(SUM(num_chunks), 0),
                      COALESCE(SUM(CASE WHEN policy_status = 'quarantined' THEN 1 ELSE 0 END), 0),
                      COALESCE(SUM(CASE WHEN superseded_by IS NOT NULL THEN 1 ELSE 0 END), 0)
                 FROM documents"""
        ).fetchone()
        base = f"{row[0]}:{row[1]}:{row[2]}:{row[3]}:{row[4]}"
        try:
            rev_row = conn.execute(
                "SELECT value FROM schema_info WHERE key = 'metadata_rev'"
            ).fetchone()
            if rev_row and str(rev_row[0]) not in ("", "0"):
                return f"{base}:m{rev_row[0]}"
        except sqlite3.Error:
            pass
        return base

    def corpus_version(self) -> str:
        """A cheap token that changes whenever the corpus does.

        Document count, newest upload timestamp, chunk total, the number of
        hidden (quarantined) rows and the number of superseded rows — one
        aggregate over the small documents table. Adding, replacing, deleting,
        quarantining or superseding a source moves at least one of them, which
        is what the answer cache keys on.
        """
        with sqlite_connect(self.db_path) as conn:
            return self.corpus_token(conn)

    @classmethod
    def coverage_snapshot(cls, db_path: Path) -> Optional[Dict[str, Any]]:
        """What the agent-facing collection listing needs, without an indexer.

        ``{"report", "corpus_version", "newest_upload"}`` read straight from
        an existing metadata.db (never created or migrated here, so listing
        every collection does not load every FAISS index). None when the
        file is absent or unreadable.
        """
        from services.content_policy import HIDDEN_STATUSES

        if not Path(db_path).exists():
            return None
        try:
            with sqlite_connect(db_path) as conn:
                token = cls.corpus_token(conn)
                marks = ", ".join("?" for _ in HIDDEN_STATUSES)
                newest = conn.execute(
                    "SELECT MAX(upload_timestamp) FROM documents "
                    f"WHERE COALESCE(policy_status, 'clear') NOT IN ({marks})",
                    list(HIDDEN_STATUSES)).fetchone()[0]
                try:
                    row = conn.execute("SELECT report FROM coverage_report WHERE id = 1").fetchone()
                except sqlite3.Error:        # a database from before the table existed
                    row = None
        except sqlite3.Error:
            return None
        report = None
        if row:
            try:
                report = json.loads(row[0])
            except (TypeError, ValueError):
                report = None
        return {"report": report if isinstance(report, dict) else None,
                "corpus_version": token, "newest_upload": newest}

    def get_storage_bytes(self) -> int:
        """Bytes this collection holds: source files (SUM of file_size) plus
        the figures extracted from them (SUM of document_figures.byte_size).

        Rows indexed before v3.4 whose file has since vanished carry NULL and
        are not counted; everything else was backfilled from disk.
        """
        with sqlite_connect(self.db_path) as conn:
            row = conn.execute("SELECT COALESCE(SUM(file_size), 0) FROM documents").fetchone()
            figures = conn.execute("SELECT COALESCE(SUM(byte_size), 0) FROM document_figures").fetchone()
            return int(row[0] or 0) + int(figures[0] or 0)

    # The grouping key of a filename: its last suffix, or the whole name when
    # it has none (Makefile). Must agree with services.file_kinds.kind_key_for_filename.
    _DOC_KEY_SQL = "lower(substr({col}, length(rtrim({col}, replace({col}, '.', '')))))"

    def _doc_filter(self, q: str = "", keys: Optional[List[str]] = None, alias: str = "") -> tuple:
        """WHERE clause + params for the filename substring and kind-key filters."""
        col = f"{alias}filename"
        clauses, params = [], []
        if q:
            clauses.append(f"{col} LIKE ? ESCAPE '\\'")
            params.append(f"%{self._escape_like(q)}%")
        if keys is not None:
            keys = [k.lower() for k in keys][: self._IN_CLAUSE_BATCH]
            if not keys:
                clauses.append("0")
            else:
                placeholders = ", ".join("?" for _ in keys)
                clauses.append(f"{self._DOC_KEY_SQL.format(col=col)} IN ({placeholders})")
                params.extend(keys)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def count_documents(self, q: str = "", keys: Optional[List[str]] = None) -> int:
        """Count documents, optionally filtered by a filename substring and
        by kind keys (suffixes / bare names, see services.file_kinds)."""
        with sqlite_connect(self.db_path) as conn:
            where, params = self._doc_filter(q, keys)
            row = conn.execute(f"SELECT COUNT(*) FROM documents {where}", params).fetchone()
            return row[0]

    def count_documents_by_key(self, q: str = "") -> Dict[str, int]:
        """``{key: count}`` over every document, keyed like count_documents'
        `keys` filter, so the UI can show per-kind totals for a paged list."""
        with sqlite_connect(self.db_path) as conn:
            where, params = self._doc_filter(q)
            key = self._DOC_KEY_SQL.format(col="filename")
            rows = conn.execute(
                f"SELECT {key} AS k, COUNT(*) FROM documents {where} GROUP BY k", params
            ).fetchall()
            return {str(k or ""): int(n) for k, n in rows}

    # ── Listing and statistics over the servable set ───────────────────────
    # Everything below describes what a reader may see: quarantined rows are
    # excluded (they must look absent), and an optional `document_ids`
    # restriction lets a conversation limited to a selection get honest
    # numbers for just that selection. All of it is SQL aggregation, so it
    # stays flat on a collection of tens of thousands of documents.

    _SORTS = {
        "newest": "COALESCE(d.upload_timestamp, '1970-01-01') DESC, d.document_id",
        "oldest": "COALESCE(d.upload_timestamp, '9999-12-31') ASC, d.document_id",
        "name": "lower(d.filename) ASC, d.document_id",
        "name_desc": "lower(d.filename) DESC, d.document_id",
        "largest": "COALESCE(d.file_size, -1) DESC, d.document_id",
        "smallest": "COALESCE(d.file_size, 9223372036854775807) ASC, d.document_id",
    }

    def _servable_filter(self, q: str = "", keys: Optional[List[str]] = None,
                         document_ids: Optional[List[str]] = None) -> tuple:
        from services.content_policy import HIDDEN_STATUSES

        where, params = self._doc_filter(q, keys, alias="d.")
        clauses = [where[len("WHERE "):]] if where else []
        marks = ", ".join("?" for _ in HIDDEN_STATUSES)
        clauses.append(f"COALESCE(d.policy_status, 'clear') NOT IN ({marks})")
        params = list(params) + list(HIDDEN_STATUSES)
        if document_ids is not None:
            clauses.append("d.document_id IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(list(document_ids)))
        return "WHERE " + " AND ".join(clauses), params

    def find_documents(self, limit: int = 100, offset: int = 0, q: str = "",
                       keys: Optional[List[str]] = None, sort: str = "newest",
                       document_ids: Optional[List[str]] = None) -> tuple:
        """One page of servable documents plus the total that match.

        Returns ``(rows, total_matching)``. Rows carry the usual listing
        columns and ``file_size``. Unknown `sort` values raise ValueError.
        """
        order = self._SORTS.get(sort)
        if order is None:
            raise ValueError(f"Unknown sort {sort!r}; use one of {', '.join(self._SORTS)}")
        limit = max(0, int(limit))
        offset = max(0, int(offset))
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            where, params = self._servable_filter(q, keys, document_ids)
            total = conn.execute(
                f"SELECT COUNT(*) FROM documents d {where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT {self._DOC_LIST_COLUMNS}, d.file_size FROM documents d {where} "
                f"ORDER BY {order} LIMIT ? OFFSET ?", list(params) + [limit, offset],
            ).fetchall()
            docs = self._attach_replacement_names(conn, [self._document_row_to_dict(r) for r in rows])
            return docs, int(total)

    def count_held_documents(self) -> int:
        """Documents withheld by content policy, which stats and exports leave out."""
        from services.content_policy import HIDDEN_STATUSES

        marks = ", ".join("?" for _ in HIDDEN_STATUSES)
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            return int(conn.execute(
                f"SELECT COUNT(*) FROM documents WHERE COALESCE(policy_status, 'clear') IN ({marks})",
                list(HIDDEN_STATUSES)).fetchone()[0])

    def collection_stats(self, document_ids: Optional[List[str]] = None,
                         top_extensions: int = 25, largest: int = 5) -> dict:
        """Aggregate description of the servable documents.

        Totals, storage, upload date range, a per-extension table (count,
        bytes, chunks), breakdowns by file family, sensitivity label and
        source type, the largest files, and how many documents have no
        recorded size or no chunks (spreadsheets live in the table store,
        not as chunks).
        """
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            where, params = self._servable_filter(document_ids=document_ids)
            t = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(d.num_pages),0), COALESCE(SUM(d.num_chunks),0), "
                "COALESCE(SUM(d.file_size),0), MIN(d.upload_timestamp), MAX(d.upload_timestamp), "
                "COALESCE(SUM(d.file_size IS NULL),0), COALESCE(SUM(d.num_chunks = 0),0) "
                f"FROM documents d {where}", params).fetchone()
            key = self._DOC_KEY_SQL.format(col="d.filename")
            ext_rows = conn.execute(
                f"SELECT {key} AS k, COUNT(*), COALESCE(SUM(d.file_size),0), "
                f"COALESCE(SUM(d.num_chunks),0) FROM documents d {where} "
                "GROUP BY k ORDER BY COUNT(*) DESC, k", params).fetchall()

            def grouped(expr: str) -> dict:
                rows = conn.execute(
                    f"SELECT {expr} AS g, COUNT(*) FROM documents d {where} "
                    "GROUP BY g ORDER BY COUNT(*) DESC", params).fetchall()
                return {str(g): int(n) for g, n in rows}

            big = conn.execute(
                f"SELECT d.document_id, d.filename, d.file_size FROM documents d {where} "
                "AND d.file_size IS NOT NULL ORDER BY d.file_size DESC, d.document_id LIMIT ?",
                list(params) + [int(largest)]).fetchall()
            sensitivity = grouped("COALESCE(d.sensitivity, 'unlabeled')")
            source_types = grouped("COALESCE(d.source_type, 'upload')")

        from services import file_kinds

        by_extension = [
            {"extension": k or "(none)", "documents": int(n), "bytes": int(b), "chunks": int(c)}
            for k, n, b, c in ext_rows[:top_extensions]
        ]
        return {
            "total_documents": int(t[0]),
            "total_pages": int(t[1]),
            "total_chunks": int(t[2]),
            "total_bytes": int(t[3]),
            "oldest_upload": t[4],
            "newest_upload": t[5],
            "documents_without_recorded_size": int(t[6]),
            "documents_without_chunks": int(t[7]),
            "distinct_extensions": len(ext_rows),
            "by_extension": by_extension,
            "by_kind": {k: v for k, v in file_kinds.kind_counts(
                {str(k or ""): int(n) for k, n, _, _ in ext_rows}).items() if v},
            "by_sensitivity": sensitivity,
            "by_source_type": source_types,
            "largest_documents": [
                {"document_id": i, "filename": f, "bytes": int(sz)} for i, f, sz in big
            ],
        }

    @staticmethod
    def _escape_like(q: str) -> str:
        return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    @staticmethod
    def _document_row_to_dict(row) -> dict:
        r = dict(row)
        for key in ("injection_warnings", "policy_flags"):
            if r.get(key):
                try:
                    r[key] = json.loads(r[key])
                except (TypeError, ValueError):
                    r[key] = None
        return r

    # Columns every document listing returns. One definition so the sidebar,
    # the MCP tools and the review queue never disagree about the row shape.
    _DOC_LIST_COLUMNS = """
                    d.document_id,
                    d.filename,
                    d.num_chunks,
                    d.num_pages,
                    d.source_type,
                    d.source_path,
                    d.source_format,
                    d.upload_timestamp,
                    d.injection_warnings,
                    d.uploaded_by,
                    d.content_hash,
                    d.sensitivity,
                    d.policy_status,
                    d.policy_flags,
                    d.injection_review,
                    d.superseded_by,
                    d.superseded_at,
                    d.superseded_note,
                    d.classification,
                    d.written_by"""

    def list_documents_page(self, limit: int, offset: int = 0, q: str = "",
                            keys: Optional[List[str]] = None) -> List[dict]:
        """One page of documents, newest first, optionally filename-filtered.

        The unpaged list_documents() walks the whole table — fine for hundreds
        of documents, pathological for a 75k-document collection. This is the
        SQL-side pagination the sidebar uses; the shape of each row matches
        list_documents().
        """
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            where, params = self._doc_filter(q, keys, alias="d.")
            params = list(params) + [limit, offset]
            cursor = conn.execute(f"""
                SELECT {self._DOC_LIST_COLUMNS}
                FROM documents d
                {where}
                ORDER BY COALESCE(d.upload_timestamp, '1970-01-01') DESC, d.document_id
                LIMIT ? OFFSET ?
            """, params)
            return self._attach_replacement_names(
                conn, [self._document_row_to_dict(row) for row in cursor.fetchall()])

    def find_documents_by_filename(self, filename: str) -> List[dict]:
        """Every document with this name, ignoring ASCII case, newest first.

        ``list_documents_page(q=...)`` is a capped substring search: past its
        page of lookalikes a name that exists reads as free. Case is ignored
        because names differing only by case are one file on Windows and macOS;
        the caller decides what an inexact match means.
        """
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(f"""
                SELECT {self._DOC_LIST_COLUMNS}
                FROM documents d
                WHERE d.filename = ? COLLATE NOCASE
                ORDER BY COALESCE(d.upload_timestamp, '1970-01-01') DESC, d.document_id
            """, (filename,))
            return self._attach_replacement_names(
                conn, [self._document_row_to_dict(row) for row in cursor.fetchall()])

    def find_documents_by_source(self, source_path: str, source_type: str) -> List[dict]:
        """Every document recorded as coming from this source, newest first."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(f"""
                SELECT {self._DOC_LIST_COLUMNS}
                FROM documents d
                WHERE d.source_path = ? AND d.source_type = ?
                ORDER BY COALESCE(d.upload_timestamp, '1970-01-01') DESC, d.document_id
            """, (source_path, source_type))
            return self._attach_replacement_names(
                conn, [self._document_row_to_dict(row) for row in cursor.fetchall()])

    def list_documents(self) -> List[dict]:
        """
        List all documents with their statistics.

        The query starts FROM the ``documents`` table so files with zero
        chunks (e.g. CSV/XLSX uploads, which now live entirely in the
        structured SQL store and never get embedded) still show up in the
        sources sidebar. ``num_chunks`` and ``num_pages`` are taken from the
        authoritative document row; the chunks table is no longer consulted.

        Returns:
            List of document metadata dictionaries including source_type and source_path
        """
        with sqlite_connect(self.db_path) as conn:
            # Ensure v3.1 columns exist
            self._ensure_v3_1_columns(conn)

            conn.row_factory = sqlite3.Row
            cursor = conn.execute(f"""
                SELECT {self._DOC_LIST_COLUMNS}
                FROM documents d
                ORDER BY COALESCE(d.upload_timestamp, '1970-01-01') DESC
            """)
            return self._attach_replacement_names(
                conn, [self._document_row_to_dict(row) for row in cursor.fetchall()])

    def list_documents_by_policy_status(self, statuses) -> List[dict]:
        """Documents whose policy_status is in ``statuses`` (the review queue)."""
        wanted = [s for s in statuses if s]
        if not wanted:
            return []
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            placeholders = ",".join("?" for _ in wanted)
            cursor = conn.execute(f"""
                SELECT {self._DOC_LIST_COLUMNS}
                FROM documents d
                WHERE d.policy_status IN ({placeholders})
                ORDER BY COALESCE(d.upload_timestamp, '1970-01-01') DESC
            """, wanted)
            return [self._document_row_to_dict(row) for row in cursor.fetchall()]

    def list_documents_with_injection_warnings(self) -> List[dict]:
        """Documents carrying injection warnings no reviewer has dismissed."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(f"""
                SELECT {self._DOC_LIST_COLUMNS}
                FROM documents d
                WHERE d.injection_warnings IS NOT NULL AND d.injection_review IS NULL
                ORDER BY COALESCE(d.upload_timestamp, '1970-01-01') DESC
            """)
            return [self._document_row_to_dict(row) for row in cursor.fetchall()]

    def get_hidden_document_ids(self) -> set:
        """Ids of documents retrieval must not return: quarantined ones, and
        for a consumer outside this deployment, ones marked local only."""
        from services import data_controls

        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            rows = conn.execute(
                "SELECT document_id FROM documents WHERE policy_status = 'quarantined'"
            ).fetchall()
            hidden = {r[0] for r in rows}
            if data_controls.current_outside_consumer():
                marked = conn.execute(
                    "SELECT document_id, classification FROM documents "
                    "WHERE classification IS NOT NULL AND classification != ''"
                ).fetchall()
                hidden.update(doc_id for doc_id, marking in marked if data_controls.is_local_only(marking))
            return hidden

    def classified_document_ids(self) -> Dict[str, str]:
        """document_id -> classification, for every document that carries one."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            return dict(conn.execute(
                "SELECT document_id, classification FROM documents "
                "WHERE classification IS NOT NULL AND classification != ''"
            ).fetchall())

    def set_document_governance(self, document_id: str, *, sensitivity=..., policy_status=None,
                                policy_flags=..., injection_review=..., classification=...,
                                sensitivity_manual=..., access_tier=...):
        """Update the governance columns of one document.

        ``sensitivity``, ``policy_flags``, and ``access_tier`` use Ellipsis as
        "leave alone" so None can mean "clear the override" / "no flags".
        """
        updates, params = [], []
        if sensitivity is not ...:
            updates.append("sensitivity = ?")
            params.append(sensitivity)
        if sensitivity_manual is not ...:
            updates.append("sensitivity_manual = ?")
            params.append(1 if sensitivity_manual else None)
        if policy_status is not None:
            updates.append("policy_status = ?")
            params.append(policy_status)
        if policy_flags is not ...:
            updates.append("policy_flags = ?")
            params.append(json.dumps(policy_flags) if policy_flags else None)
        if injection_review is not ...:
            updates.append("injection_review = ?")
            params.append(injection_review)
        if classification is not ...:
            updates.append("classification = ?")
            params.append(classification or None)
        if access_tier is not ...:
            updates.append("access_tier = ?")
            params.append(access_tier or None)
        if not updates:
            return
        params.append(document_id)
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            if access_tier is not ...:
                from services.access_tiers import ensure_access_tier_columns

                ensure_access_tier_columns(conn)
            conn.execute(f"UPDATE documents SET {', '.join(updates)} WHERE document_id = ?", params)
            conn.commit()

    def set_document_access_tier(self, document_id: str, access_tier: Optional[str]) -> bool:
        """Set or clear a document's explicit 5-tier access_tier label."""
        from services.access_tiers import ensure_access_tier_columns, normalize_access_tier

        normalized = normalize_access_tier(access_tier, allow_none=True, fail_closed=False)
        with sqlite_connect(self.db_path) as conn:
            ensure_access_tier_columns(conn)
            changed = conn.execute(
                "UPDATE documents SET access_tier = ? WHERE document_id = ?",
                (normalized, document_id),
            ).rowcount
            conn.commit()
        return bool(changed)

    def set_chunk_access_tier(self, chunk_id: str, access_tier: Optional[str]) -> bool:
        """Set or clear a chunk-level 5-tier access_tier override."""
        from services.access_tiers import ensure_access_tier_columns, normalize_access_tier

        normalized = normalize_access_tier(access_tier, allow_none=True, fail_closed=False)
        with sqlite_connect(self.db_path) as conn:
            ensure_access_tier_columns(conn)
            changed = conn.execute(
                "UPDATE chunks SET access_tier = ? WHERE chunk_id = ?",
                (normalized, chunk_id),
            ).rowcount
            conn.commit()
        return bool(changed)

    def set_document_public_url(self, document_id: str, url: Optional[str]) -> bool:
        """Record where a source is published on the web (None clears it).

        The caller has checked the address (services.static_export.clean_public_url).
        Returns False when there is no such document.
        """
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            changed = conn.execute("UPDATE documents SET public_url = ? WHERE document_id = ?",
                                   (url or None, document_id)).rowcount
            conn.commit()
        return bool(changed)

    def set_document_filename(self, document_id: str, filename: str) -> bool:
        """Rename a document (its row and its chunks' rows) to ``filename``.

        For the handover when a folder sync's replacement takes over the
        stored name its previous version held. Returns False when there is
        no such document; the caller renames the stored file to match.
        """
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            changed = conn.execute("UPDATE documents SET filename = ? WHERE document_id = ?",
                                   (filename, document_id)).rowcount
            if changed:
                conn.execute("UPDATE chunks SET filename = ? WHERE document_id = ?",
                             (filename, document_id))
            conn.commit()
        return bool(changed)

    # ── "Replaced by" relationships ────────────────────────────────────────
    # An owner says "document A is superseded by document B" (a policy's v3
    # replaces v2). Retrieval demotes A and labels it; nothing is hidden. The
    # pointer lives on A's row, so it is cleared when B is deleted and
    # carried across A's re-index (see add_documents).

    def set_document_superseded(self, document_id: str, replaced_by: str,
                                note: Optional[str] = None,
                                at: Optional[str] = None) -> dict:
        """Mark ``document_id`` as replaced by ``replaced_by``.

        Raises KeyError when either document is not in this collection and
        ValueError for self-reference or a cycle (A→B while B→…→A).
        """
        from datetime import datetime, timezone

        if document_id == replaced_by:
            raise ValueError("A document cannot replace itself")
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            for doc_id in (document_id, replaced_by):
                if not conn.execute(
                    "SELECT 1 FROM documents WHERE document_id = ?", (doc_id,)
                ).fetchone():
                    raise KeyError(doc_id)
            # Walk the replacement's own chain; reaching `document_id` would
            # close a loop and leave no current version.
            seen, cursor = {document_id}, replaced_by
            while cursor:
                if cursor in seen:
                    raise ValueError("That would make documents replace each other in a loop")
                seen.add(cursor)
                row = conn.execute(
                    "SELECT superseded_by FROM documents WHERE document_id = ?", (cursor,)
                ).fetchone()
                cursor = row[0] if row else None
            note = (note or "").strip()[:500] or None
            stamp = at or datetime.now(timezone.utc).isoformat(timespec="seconds")
            conn.execute(
                "UPDATE documents SET superseded_by = ?, superseded_at = ?, superseded_note = ? "
                "WHERE document_id = ?",
                (replaced_by, stamp, note, document_id),
            )
            conn.commit()
        return {"document_id": document_id, "superseded_by": replaced_by,
                "superseded_at": stamp, "superseded_note": note}

    def clear_document_superseded(self, document_id: str) -> bool:
        """Remove the mark. True when there was one to remove."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            cur = conn.execute(
                "UPDATE documents SET superseded_by = NULL, superseded_at = NULL, "
                "superseded_note = NULL WHERE document_id = ? AND superseded_by IS NOT NULL",
                (document_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_supersede_info(self, document_ids) -> Dict[str, dict]:
        """``{document_id: {document_id, filename, note, at}}`` of the *live*
        replacement for each given document that has one.

        A relationship is live only when the replacement still exists and is
        servable: a quarantined replacement must not leak its name, and
        demoting a document in favour of something nobody can read helps no
        one. Dangling or held pointers therefore read as "not replaced".
        """
        from services.content_policy import HIDDEN_STATUSES

        wanted = list(dict.fromkeys(d for d in document_ids if d))
        out: Dict[str, dict] = {}
        if not wanted:
            return out
        marks = ", ".join("?" for _ in HIDDEN_STATUSES)
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH - len(HIDDEN_STATUSES)):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH - len(HIDDEN_STATUSES)]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT d.document_id, t.document_id, t.filename, d.superseded_note, "
                    f"d.superseded_at FROM documents d "
                    f"JOIN documents t ON t.document_id = d.superseded_by "
                    f"WHERE d.document_id IN ({placeholders}) "
                    f"AND COALESCE(t.policy_status, 'clear') NOT IN ({marks})",
                    list(batch) + list(HIDDEN_STATUSES),
                ).fetchall()
                for doc_id, target_id, target_name, note, at in rows:
                    out[doc_id] = {"document_id": target_id, "filename": target_name,
                                   "note": note, "at": at}
        return out

    def _attach_replacement_names(self, conn: sqlite3.Connection, docs: List[dict]) -> List[dict]:
        """Add ``superseded_by_filename`` to listing rows, and blank a pointer
        whose target is gone or held (see get_supersede_info)."""
        from services.content_policy import HIDDEN_STATUSES

        targets = list(dict.fromkeys(d["superseded_by"] for d in docs if d.get("superseded_by")))
        names: Dict[str, str] = {}
        for start in range(0, len(targets), self._IN_CLAUSE_BATCH - len(HIDDEN_STATUSES)):
            batch = targets[start:start + self._IN_CLAUSE_BATCH - len(HIDDEN_STATUSES)]
            placeholders = ",".join("?" for _ in batch)
            marks = ", ".join("?" for _ in HIDDEN_STATUSES)
            for doc_id, filename in conn.execute(
                f"SELECT document_id, filename FROM documents WHERE document_id IN ({placeholders}) "
                f"AND COALESCE(policy_status, 'clear') NOT IN ({marks})",
                list(batch) + list(HIDDEN_STATUSES),
            ).fetchall():
                names[doc_id] = filename
        for d in docs:
            target = d.get("superseded_by")
            if target and target in names:
                d["superseded_by_filename"] = names[target]
            elif target:
                d["superseded_by"] = d["superseded_at"] = d["superseded_note"] = None
        return docs

    def list_supersede_marks(self) -> List[dict]:
        """Every raw mark (including dangling ones), for the reindex jobs that
        rebuild the documents table and must put the owners' calls back."""
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            rows = conn.execute(
                "SELECT document_id, superseded_by, superseded_at, superseded_note "
                "FROM documents WHERE superseded_by IS NOT NULL"
            ).fetchall()
        return [{"document_id": r[0], "superseded_by": r[1], "superseded_at": r[2],
                 "superseded_note": r[3]} for r in rows]

    def restore_supersede_marks(self, marks: List[dict]) -> int:
        """Re-apply marks from list_supersede_marks once both documents are
        back. Marks whose documents did not come back are dropped."""
        restored = 0
        for m in marks or []:
            try:
                self.set_document_superseded(
                    m["document_id"], m["superseded_by"],
                    note=m.get("superseded_note"), at=m.get("superseded_at"),
                )
                restored += 1
            except (KeyError, ValueError):
                continue
        return restored

    def get_leading_text(self, max_chunks: int = 3, max_chars: int = 6000) -> Dict[str, str]:
        """``{document_id: first few chunks joined}`` for the suggestion
        detector. Bounded per document; one pass over chunk_index < max_chunks."""
        out: Dict[str, List[str]] = {}
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT document_id, text FROM chunks WHERE chunk_index < ? "
                "ORDER BY document_id, page_number, chunk_index",
                (max_chunks,),
            ).fetchall()
        for doc_id, text in rows:
            out.setdefault(doc_id, []).append(text or "")
        return {k: " ".join(v)[:max_chars] for k, v in out.items()}

    def add_document(self, document_id: str, filename: str, num_pages: int,
                     num_chunks: int, upload_timestamp: str,
                     source_format: str = None, extraction_method: str = "text",
                     embedding_model: str = None, chunk_size: int = None,
                     chunk_overlap: int = None, source_path: str = None,
                     source_type: str = "upload", injection_warnings: dict = None,
                     uploaded_by: str = None, content_hash: str = None,
                     sensitivity: str = None, policy_status: str = "clear",
                     policy_flags: dict = None, file_size: int = None):
        """
        Add document metadata.

        Args:
            document_id: Document identifier
            filename: Original filename
            num_pages: Number of pages
            num_chunks: Number of chunks
            upload_timestamp: ISO timestamp of upload
            source_format: Source file format (pdf, txt, etc.)
            extraction_method: How text was extracted (text, ocr, hybrid)
            embedding_model: Embedding model used
            chunk_size: Chunk size used during indexing
            chunk_overlap: Chunk overlap used during indexing
            source_path: Original filesystem path (for local references)
            source_type: Source type: 'upload' or 'local_reference'
        """
        self.add_documents([{
            "document_id": document_id,
            "filename": filename,
            "num_pages": num_pages,
            "num_chunks": num_chunks,
            "upload_timestamp": upload_timestamp,
            "source_format": source_format,
            "extraction_method": extraction_method,
            "embedding_model": embedding_model,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "source_path": source_path,
            "source_type": source_type,
            "injection_warnings": injection_warnings,
            "uploaded_by": uploaded_by,
            "content_hash": content_hash,
            "sensitivity": sensitivity,
            "policy_status": policy_status,
            "policy_flags": policy_flags,
            "file_size": file_size,
        }])

    def add_documents(self, documents: List[dict]):
        """
        Add many document metadata rows in a single transaction.

        Bulk ingest records one row per file; committing them together instead
        of once per file is a large part of what makes many-small-file corpora
        index at full speed.

        Args:
            documents: List of dicts with the same keys as add_document's
                arguments (missing optional keys use the same defaults).
        """
        if not documents:
            return

        with sqlite_connect(self.db_path) as conn:
            # Ensure v3.1 columns exist (defensive migration for cached instances)
            self._ensure_v3_1_columns(conn)

            # INSERT OR REPLACE deletes the old row, which used to erase the
            # admin's review decisions on every re-index. The document_id is
            # derived from the content hash, so an existing row with the same
            # id holds the same bytes — a past human decision still stands:
            # carry the injection-review outcome and the sensitivity label
            # forward, keep an explicit "approved" over a fresh scan's
            # flagged/quarantined verdict, and never let adding the same file
            # again bring a quarantined document back.
            ids = [d["document_id"] for d in documents]
            prior: Dict[str, tuple] = {}
            try:
                for i in range(0, len(ids), self._IN_CLAUSE_BATCH):
                    batch = ids[i:i + self._IN_CLAUSE_BATCH]
                    placeholders = ",".join("?" * len(batch))
                    rows = conn.execute(
                        f"SELECT document_id, policy_status, policy_flags, sensitivity, injection_review, "
                        f"classification, superseded_by, superseded_at, superseded_note, sensitivity_manual "
                        f"FROM documents WHERE document_id IN ({placeholders})",
                        batch,
                    ).fetchall()
                    prior.update({r[0]: tuple(r[1:]) for r in rows})
            except sqlite3.OperationalError as e:
                # Pre-v3.7 DB mid-migration: skip preservation, never block ingest.
                logger.warning(f"Could not read prior review decisions: {e}")
                prior = {}
            for doc in documents:
                row = prior.get(doc["document_id"]) or (None,) * 9
                old_status, old_flags, old_sensitivity, old_review, old_classification = row[:5]
                old_supersede = row[5:8]
                old_manual = bool(row[8])
                if old_manual:
                    # A person set or took off this document's label: the
                    # scan's fresh suggestion must not bring it back, not even
                    # as None where they cleared it.
                    doc["sensitivity"] = old_sensitivity
                    doc["sensitivity_manual"] = 1
                elif old_sensitivity:
                    doc["sensitivity"] = old_sensitivity
                # A marking is about the bytes, and these are the same bytes.
                if old_classification:
                    doc["classification"] = old_classification
                if old_status == "quarantined":
                    doc["policy_status"] = "quarantined"
                    if old_flags:
                        doc["policy_flags"] = json.loads(old_flags)
                if old_review and not doc.get("injection_review"):
                    doc["injection_review"] = old_review
                # Same reasoning for "replaced by": an owner's call about a
                # document must outlive its re-index (the id is the content
                # hash, so the row being replaced holds the same bytes).
                if old_supersede and old_supersede[0] and not doc.get("superseded_by"):
                    doc["superseded_by"], doc["superseded_at"], doc["superseded_note"] = old_supersede
                if old_status == "approved" and (doc.get("policy_status") or "clear") in (
                    "flagged", "quarantined",
                ):
                    doc["policy_status"] = "approved"

            conn.executemany("""
                INSERT OR REPLACE INTO documents
                (document_id, filename, num_pages, num_chunks, upload_timestamp,
                 source_format, extraction_method, embedding_model, chunk_size,
                 chunk_overlap, schema_version, source_path, source_type, injection_warnings,
                 uploaded_by, content_hash, sensitivity, sensitivity_manual, policy_status, policy_flags, file_size,
                 injection_review, superseded_by, superseded_at, superseded_note, classification)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (
                    doc["document_id"],
                    doc["filename"],
                    doc["num_pages"],
                    doc["num_chunks"],
                    doc["upload_timestamp"],
                    doc.get("source_format"),
                    doc.get("extraction_method", "text"),
                    doc.get("embedding_model"),
                    doc.get("chunk_size"),
                    doc.get("chunk_overlap"),
                    SCHEMA_VERSION,
                    doc.get("source_path"),
                    doc.get("source_type", "upload"),
                    json.dumps(doc["injection_warnings"]) if doc.get("injection_warnings") else None,
                    doc.get("uploaded_by"),
                    doc.get("content_hash"),
                    doc.get("sensitivity"),
                    doc.get("sensitivity_manual"),
                    doc.get("policy_status") or "clear",
                    json.dumps(doc["policy_flags"]) if doc.get("policy_flags") else None,
                    doc.get("file_size"),
                    doc.get("injection_review"),
                    doc.get("superseded_by"),
                    doc.get("superseded_at"),
                    doc.get("superseded_note"),
                    doc.get("classification"),
                )
                for doc in documents
            ])
            # Optional custom key/value metadata attached at ingest time.
            # Existing rows for re-indexed documents stay intact when omitted.
            for doc in documents:
                custom = doc.get("custom_metadata")
                if custom:
                    self._write_document_metadata(conn, doc["document_id"], custom, merge=True)
            conn.commit()

    def get_all_chunks_ordered(self) -> List[dict]:
        """
        Get all chunks in order (for migration/initialization).

        Returns:
            List of all chunk metadata dictionaries
        """
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT chunk_id, document_id, filename, page_number, chunk_index, text,
                       source_format, extraction_method, csv_row_number, csv_columns, csv_values,
                       language, symbol_name, symbol_type, line_start, line_end
                FROM chunks
                ORDER BY id
            """)

            results = []
            for row in cursor.fetchall():
                result = dict(row)
                # Decode JSON fields
                if result.get("csv_columns"):
                    result["csv_columns"] = json.loads(result["csv_columns"])
                if result.get("csv_values"):
                    result["csv_values"] = json.loads(result["csv_values"])
                results.append(result)
            return results

    def iter_chunk_texts(self, substring: str = None, case_sensitive: bool = False):
        """Stream (chunk_id, document_id, filename, page_number, text) tuples.

        With `substring` (must be plain text, not a pattern), rows are
        prefiltered in SQL via INSTR so only candidate chunks ever leave the
        database — callers still re-verify the match, since SQLite's lower()
        is ASCII-only. Without it, all chunks stream through a server-side
        cursor in id order, never materializing the corpus in memory.
        """
        conn = sqlite_connect(self.db_path)
        try:
            base = """
                SELECT chunk_id, document_id, filename, page_number, text
                FROM chunks
            """
            if substring:
                if case_sensitive:
                    cursor = conn.execute(
                        base + " WHERE instr(text, ?) > 0 ORDER BY id", (substring,)
                    )
                else:
                    cursor = conn.execute(
                        base + " WHERE instr(lower(text), ?) > 0 ORDER BY id",
                        (substring.lower(),),
                    )
            else:
                cursor = conn.execute(base + " ORDER BY id")
            while True:
                rows = cursor.fetchmany(500)
                if not rows:
                    break
                yield from rows
        finally:
            conn.close()

    def get_schema_version(self) -> str:
        """Get the current schema version."""
        with sqlite_connect(self.db_path) as conn:
            try:
                cursor = conn.execute(
                    "SELECT value FROM schema_info WHERE key = 'version'"
                )
                row = cursor.fetchone()
                return row[0] if row else "1.0"
            except sqlite3.OperationalError:
                return "1.0"

    def get_document_info(self, document_id: str) -> Optional[dict]:
        """
        Get document metadata by ID.

        Args:
            document_id: Document identifier

        Returns:
            Document metadata dictionary or None
        """
        with sqlite_connect(self.db_path) as conn:
            # Ensure v3.1 columns exist (defensive migration for cached instances)
            self._ensure_v3_1_columns(conn)

            conn.row_factory = sqlite3.Row
            cursor = conn.execute("""
                SELECT document_id, filename, num_pages, num_chunks, upload_timestamp,
                       source_format, extraction_method, embedding_model, chunk_size,
                       chunk_overlap, schema_version, source_path, source_type,
                       uploaded_by, content_hash, sensitivity, policy_status, policy_flags,
                       injection_warnings, injection_review,
                       superseded_by, superseded_at, superseded_note, classification, public_url,
                       written_by
                FROM documents
                WHERE document_id = ?
            """, (document_id,))

            row = cursor.fetchone()
            if row:
                return self._document_row_to_dict(row)
            return None

    def update_document_source(self, document_id: str, source_path: str,
                                source_type: str = "local_reference"):
        """
        Update the source path and type for a document.

        Args:
            document_id: Document identifier
            source_path: Original filesystem path
            source_type: Source type: 'upload' or 'local_reference'
        """
        with sqlite_connect(self.db_path) as conn:
            # Ensure v3.1 columns exist (defensive migration for cached instances)
            self._ensure_v3_1_columns(conn)

            conn.execute("""
                UPDATE documents
                SET source_path = ?, source_type = ?
                WHERE document_id = ?
            """, (source_path, source_type, document_id))
            conn.commit()
            logger.info(f"Updated source for document {document_id}: {source_type} -> {source_path}")

    def adopt_staged_uploads(self, documents_dir: Path) -> None:
        """Label as uploads the files that were staged into the library and marked as references.

        Background uploads used to be recorded as local references to their own
        stored copy, so they were shown as folders, kept their file when deleted
        and refused agent edits.
        """
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.execute("""
                UPDATE documents
                SET source_path = NULL, source_type = 'upload'
                WHERE source_type = 'local_reference' AND source_path = ? || filename
            """, (os.path.join(Path(documents_dir).absolute(), ""),))
            conn.commit()

    def rename_document(self, document_id: str, filename: str) -> bool:
        """Change a document's display filename on its record and every chunk.

        Chunks carry the filename too (citations and search results show
        it), so both tables move together in one transaction. Moving the
        stored file to match is the caller's job — see
        services/research/naming.rename_document."""
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute("UPDATE documents SET filename = ? WHERE document_id = ?",
                               (filename, document_id))
            if cur.rowcount == 0:
                return False
            conn.execute("UPDATE chunks SET filename = ? WHERE document_id = ?",
                         (filename, document_id))
            conn.commit()
        logger.info(f"Renamed document {document_id} to {filename!r}")
        return True

    def get_document_ids_by_content_hashes(self, hashes) -> Dict[str, str]:
        """``{content_hash: document_id}`` for every hash that already has a
        document row here.

        This is the incremental-sync lookup: a folder re-indexed against the
        same collection hashes its files up front and drops the ones whose
        bytes are already in the index, instead of re-extracting and
        re-embedding the whole tree. Hashes with no row are simply absent.
        """
        wanted = list({h for h in hashes if h})
        if not wanted:
            return {}
        found: Dict[str, str] = {}
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT content_hash, document_id FROM documents "
                    f"WHERE content_hash IN ({placeholders})",
                    batch,
                ).fetchall()
                for content_hash, document_id in rows:
                    found[content_hash] = document_id
        return found

    def list_documents_under_source_root(self, source_root: str,
                                         source_type: Optional[str] = None) -> List[dict]:
        """Documents whose recorded ``source_path`` lies inside ``source_root``.

        Used by folder sync to find what an earlier sync of that folder put
        in the index, so files that have changed or disappeared on disk can
        be replaced or pruned. ``source_type`` narrows the match (folder
        sync passes its own type so it never touches in-place local
        references that merely live under the same directory).
        """
        root = Path(source_root)
        prefix = str(root)
        if not prefix.endswith(("/", "\\")):
            prefix += "/"
        like = self._escape_like(prefix) + "%"
        # Windows-style paths are recorded with backslashes; match both.
        like_win = self._escape_like(prefix[:-1] + "\\") + "%"
        params: list = [like, like_win]
        type_clause = ""
        if source_type:
            type_clause = " AND source_type = ?"
            params.append(source_type)
        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(f"""
                SELECT document_id, filename, source_path, source_type, content_hash, file_size,
                       classification, sensitivity, policy_status, policy_flags
                FROM documents
                WHERE source_path IS NOT NULL
                  AND (source_path LIKE ? ESCAPE '\\' OR source_path LIKE ? ESCAPE '\\')
                  {type_clause}
            """, params).fetchall()
        result = []
        for row in rows:
            r = dict(row)
            if r.get("policy_flags"):
                try:
                    r["policy_flags"] = json.loads(r["policy_flags"])
                except (TypeError, ValueError):
                    r["policy_flags"] = None
            try:
                if not Path(r["source_path"]).is_relative_to(root):
                    continue
            except (TypeError, ValueError):
                continue
            result.append(r)
        return result

    def _ensure_custom_metadata_table(self, conn: sqlite3.Connection) -> None:
        """Create the additive custom key/value document_metadata table if missing."""
        conn.execute("""
            CREATE TABLE IF NOT EXISTS document_metadata (
                document_id TEXT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL,
                is_list INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (document_id, key, value_norm)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_doc_meta_key_val
            ON document_metadata(key, value_norm)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_doc_meta_doc
            ON document_metadata(document_id)
        """)

    def _bump_metadata_rev(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT value FROM schema_info WHERE key = 'metadata_rev'"
        ).fetchone()
        current = int(row[0]) if row and str(row[0]).isdigit() else 0
        conn.execute(
            "INSERT OR REPLACE INTO schema_info (key, value) VALUES ('metadata_rev', ?)",
            (str(current + 1),),
        )

    def _write_document_metadata(
        self,
        conn: sqlite3.Connection,
        document_id: str,
        metadata: Dict[str, Any],
        *,
        merge: bool = True,
    ) -> None:
        from services.custom_metadata import MAX_KEYS_PER_DOCUMENT, normalize_metadata_payload

        self._ensure_custom_metadata_table(conn)
        normalized = normalize_metadata_payload(metadata, allow_none=True)
        if not merge:
            conn.execute("DELETE FROM document_metadata WHERE document_id = ?", (document_id,))
        for key, entry in normalized.items():
            conn.execute(
                "DELETE FROM document_metadata WHERE document_id = ? AND key = ?",
                (document_id, key),
            )
            if entry is None:
                continue
            values, is_list = entry
            conn.executemany(
                "INSERT OR REPLACE INTO document_metadata "
                "(document_id, key, value, value_norm, is_list) VALUES (?, ?, ?, ?, ?)",
                [(document_id, key, v, v.lower(), 1 if is_list else 0) for v in values],
            )
        key_count = conn.execute(
            "SELECT COUNT(DISTINCT key) FROM document_metadata WHERE document_id = ?",
            (document_id,),
        ).fetchone()[0]
        if key_count > MAX_KEYS_PER_DOCUMENT:
            raise ValueError(f"At most {MAX_KEYS_PER_DOCUMENT} metadata keys per document")
        self._bump_metadata_rev(conn)

    def set_document_metadata(
        self,
        document_id: str,
        metadata: Dict[str, Any],
        *,
        merge: bool = True,
    ) -> Dict[str, Any]:
        """Set or merge custom key/value metadata on a document."""
        with sqlite_connect(self.db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM documents WHERE document_id = ?", (document_id,)
            ).fetchone()
            if not exists:
                raise KeyError(document_id)
            self._write_document_metadata(conn, document_id, metadata, merge=merge)
            conn.commit()
            return self._read_document_metadata(conn, document_id)

    def bulk_set_document_metadata(
        self,
        updates: Dict[str, Dict[str, Any]],
        *,
        merge: bool = True,
    ) -> Dict[str, Dict[str, Any]]:
        """Set or merge custom metadata on multiple documents in one transaction."""
        if not updates:
            return {}
        results: Dict[str, Dict[str, Any]] = {}
        with sqlite_connect(self.db_path) as conn:
            for doc_id, meta in updates.items():
                exists = conn.execute(
                    "SELECT 1 FROM documents WHERE document_id = ?", (doc_id,)
                ).fetchone()
                if not exists:
                    raise KeyError(doc_id)
                self._write_document_metadata(conn, doc_id, meta, merge=merge)
            conn.commit()
            for doc_id in updates:
                results[doc_id] = self._read_document_metadata(conn, doc_id)
        return results

    def _read_document_metadata(self, conn: sqlite3.Connection, document_id: str) -> Dict[str, Any]:
        from services.custom_metadata import rows_to_metadata_dict

        self._ensure_custom_metadata_table(conn)
        rows = conn.execute(
            "SELECT key, value, is_list FROM document_metadata "
            "WHERE document_id = ? ORDER BY key, rowid",
            (document_id,),
        ).fetchall()
        return rows_to_metadata_dict([(r[0], r[1], r[2]) for r in rows])

    def get_document_custom_metadata(self, document_id: str) -> Dict[str, Any]:
        """Return custom key/value metadata dict for one document."""
        with sqlite_connect(self.db_path) as conn:
            return self._read_document_metadata(conn, document_id)

    def get_documents_custom_metadata(self, document_ids) -> Dict[str, Dict[str, Any]]:
        """Batch read custom metadata for many documents. Empty docs are omitted."""
        from services.custom_metadata import rows_to_metadata_dict

        wanted = list(dict.fromkeys(d for d in document_ids if d))
        if not wanted:
            return {}
        grouped: Dict[str, List[Tuple[str, str, int]]] = {}
        with sqlite_connect(self.db_path) as conn:
            self._ensure_custom_metadata_table(conn)
            for start in range(0, len(wanted), self._IN_CLAUSE_BATCH):
                batch = wanted[start:start + self._IN_CLAUSE_BATCH]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT document_id, key, value, is_list FROM document_metadata "
                    f"WHERE document_id IN ({placeholders}) ORDER BY document_id, key, rowid",
                    batch,
                ).fetchall()
                for doc_id, key, val, is_list in rows:
                    grouped.setdefault(doc_id, []).append((key, val, is_list))
        return {doc_id: rows_to_metadata_dict(rows) for doc_id, rows in grouped.items()}

    def get_filtered_document_ids(
        self,
        document_ids: Optional[List[str]] = None,
        source_formats: Optional[List[str]] = None,
        filenames: Optional[List[str]] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        source_types: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[set]:
        """Resolve document_ids matching built-in and custom metadata filters.

        Returns None when no filter is active; returns a (possibly empty) set
        of matching document_ids when at least one filter is supplied.
        """
        from services.custom_metadata import build_metadata_filter_sql, normalize_metadata_filter

        norm_meta = normalize_metadata_filter(metadata) if metadata else None
        has_filter = any([
            document_ids, source_formats, filenames, date_from, date_to, source_types, norm_meta,
        ])
        if not has_filter:
            return None

        clauses: List[str] = []
        params: List[Any] = []

        if document_ids:
            placeholders = ",".join("?" for _ in document_ids)
            clauses.append(f"d.document_id IN ({placeholders})")
            params.extend(document_ids)

        if source_formats:
            fmts = [f.lower().lstrip(".") for f in source_formats]
            placeholders = ",".join("?" for _ in fmts)
            clauses.append(f"LOWER(COALESCE(d.source_format, '')) IN ({placeholders})")
            params.extend(fmts)

        if filenames:
            names = [n.lower() for n in filenames]
            placeholders = ",".join("?" for _ in names)
            clauses.append(f"LOWER(d.filename) IN ({placeholders})")
            params.extend(names)

        if date_from:
            clauses.append("COALESCE(d.upload_timestamp, '') >= ?")
            params.append(date_from)

        if date_to:
            clauses.append("COALESCE(d.upload_timestamp, '') <= ?")
            params.append(date_to)

        if source_types:
            kinds = [str(k).lower() for k in source_types]
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"LOWER(COALESCE(d.source_type, 'upload')) IN ({placeholders})")
            params.extend(kinds)

        if norm_meta:
            m_clauses, m_params = build_metadata_filter_sql(norm_meta, doc_id_expr="d.document_id")
            clauses.extend(m_clauses)
            params.extend(m_params)

        where = " AND ".join(clauses)
        with sqlite_connect(self.db_path) as conn:
            if source_types:
                self._ensure_v3_1_columns(conn)
            if norm_meta:
                self._ensure_custom_metadata_table(conn)
            cursor = conn.execute(
                f"SELECT d.document_id FROM documents d WHERE {where}",
                params,
            )
            return {row[0] for row in cursor.fetchall()}

    def get_filtered_chunk_ids(
        self,
        document_ids: Optional[List[str]] = None,
        source_formats: Optional[List[str]] = None,
        filenames: Optional[List[str]] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        source_types: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[set]:
        """Resolve a set of chunk_ids matching the given metadata filters.

        Returns ``None`` when no filter is supplied (meaning "no restriction —
        search the whole index"). Returns an explicit (possibly empty) set when
        at least one filter is active; an empty set legitimately means "no chunk
        matches", and callers should short-circuit to zero results.

        Filters compose with AND. ``source_formats`` matches on the document's
        ``source_format`` (e.g. 'pdf', 'csv'); ``date_from``/``date_to`` compare
        against ``documents.upload_timestamp`` as ISO strings (lexicographic
        comparison is correct for ISO-8601). Values are matched case-insensitively
        for formats, filenames, and custom metadata.
        """
        from services.custom_metadata import build_metadata_filter_sql, normalize_metadata_filter

        norm_meta = normalize_metadata_filter(metadata) if metadata else None
        has_filter = any([
            document_ids, source_formats, filenames, date_from, date_to, source_types, norm_meta,
        ])
        if not has_filter:
            return None

        clauses: List[str] = []
        params: List[Any] = []

        if document_ids:
            placeholders = ",".join("?" for _ in document_ids)
            clauses.append(f"c.document_id IN ({placeholders})")
            params.extend(document_ids)

        if source_formats:
            fmts = [f.lower().lstrip(".") for f in source_formats]
            placeholders = ",".join("?" for _ in fmts)
            # Prefer the chunk's own source_format, fall back to the document's.
            clauses.append(
                f"LOWER(COALESCE(c.source_format, d.source_format)) IN ({placeholders})"
            )
            params.extend(fmts)

        if filenames:
            names = [n.lower() for n in filenames]
            placeholders = ",".join("?" for _ in names)
            clauses.append(f"LOWER(c.filename) IN ({placeholders})")
            params.extend(names)

        if date_from:
            clauses.append("COALESCE(d.upload_timestamp, '') >= ?")
            params.append(date_from)

        if date_to:
            clauses.append("COALESCE(d.upload_timestamp, '') <= ?")
            params.append(date_to)

        if source_types:
            # upload, local_reference, url, agent_note (D1): what kind of
            # source a document is, so an agent can ask for its own notes.
            kinds = [str(k).lower() for k in source_types]
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"LOWER(COALESCE(d.source_type, 'upload')) IN ({placeholders})")
            params.extend(kinds)

        if norm_meta:
            m_clauses, m_params = build_metadata_filter_sql(norm_meta, doc_id_expr="c.document_id")
            clauses.extend(m_clauses)
            params.extend(m_params)

        where = " AND ".join(clauses)
        with sqlite_connect(self.db_path) as conn:
            if source_types:
                self._ensure_v3_1_columns(conn)
            if norm_meta:
                self._ensure_custom_metadata_table(conn)
            cursor = conn.execute(
                f"""
                SELECT c.chunk_id
                FROM chunks c
                LEFT JOIN documents d ON d.document_id = c.document_id
                WHERE {where}
                """,
                params,
            )
            return {row[0] for row in cursor.fetchall()}

    def get_filter_facets(self, profile: Optional[str] = None) -> Dict[str, Any]:
        """Return the available filter values and field coverage for this collection.

        Powers filter UIs and lets consumers inspect metadata coverage:
        the distinct source formats present, custom metadata keys and their
        distinct values, the list of documents, and a ``field_coverage`` summary
        computed over non-quarantined documents only. If a saved static export
        profile exists (or ``profile`` is named), best-effort ``custom_schema``
        metadata (``type``, ``role``, ``ordered_values``, ``labels``,
        ``invalid_values``) is attached without ever failing the endpoint.
        """
        from services.content_policy import HIDDEN_STATUSES

        marks = ", ".join("?" for _ in HIDDEN_STATUSES)
        hidden_params = list(HIDDEN_STATUSES)

        with sqlite_connect(self.db_path) as conn:
            self._ensure_v3_1_columns(conn)
            self._ensure_custom_metadata_table(conn)
            conn.row_factory = sqlite3.Row

            formats = [
                row[0]
                for row in conn.execute(
                    """
                    SELECT DISTINCT LOWER(source_format)
                    FROM documents
                    WHERE source_format IS NOT NULL AND source_format != ''
                    ORDER BY 1
                    """
                ).fetchall()
            ]

            documents = [
                {
                    "document_id": row["document_id"],
                    "filename": row["filename"],
                    "source_format": row["source_format"],
                    "upload_timestamp": row["upload_timestamp"],
                }
                for row in conn.execute(
                    """
                    SELECT document_id, filename, source_format, upload_timestamp
                    FROM documents
                    ORDER BY COALESCE(upload_timestamp, '1970-01-01') DESC
                    """
                ).fetchall()
            ]

            total_documents = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM documents "
                    f"WHERE COALESCE(policy_status, 'clear') NOT IN ({marks})",
                    hidden_params,
                ).fetchone()[0]
            )

            meta_facets: Dict[str, List[str]] = {}
            seen_norm: Dict[str, set] = {}
            doc_vals_by_key: Dict[str, Dict[str, Tuple[List[str], bool]]] = {}
            for row in conn.execute(
                f"""
                SELECT dm.document_id, dm.key, dm.value, dm.value_norm, dm.is_list
                FROM document_metadata dm
                JOIN documents d ON d.document_id = dm.document_id
                WHERE COALESCE(d.policy_status, 'clear') NOT IN ({marks})
                ORDER BY dm.key, dm.value_norm, dm.value
                """,
                hidden_params,
            ).fetchall():
                did, k, v, vn, is_list = row[0], row[1], row[2], row[3], bool(row[4])
                bucket = seen_norm.setdefault(k, set())
                if vn not in bucket:
                    bucket.add(vn)
                    meta_facets.setdefault(k, []).append(v)
                key_docs = doc_vals_by_key.setdefault(k, {})
                prev = key_docs.get(did)
                if prev is None:
                    key_docs[did] = ([v], is_list)
                else:
                    prev[0].append(v)
                    if is_list:
                        key_docs[did] = (prev[0], True)

            custom_schema: Dict[str, Dict[str, Any]] = {}
            profile_meta: Optional[Dict[str, str]] = None
            try:
                has_profiles = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='static_export_profiles'"
                ).fetchone()
                if has_profiles:
                    if profile:
                        prow = conn.execute(
                            "SELECT name, version, config_json FROM static_export_profiles WHERE name = ?",
                            (profile,),
                        ).fetchone()
                    else:
                        prow = conn.execute(
                            "SELECT name, version, config_json FROM static_export_profiles "
                            "ORDER BY CASE WHEN name = 'default' THEN 0 ELSE 1 END, name LIMIT 1"
                        ).fetchone()
                    if prow:
                        from services.static_export.profiles import validate_custom_schema

                        cfg = json.loads(prow["config_json"])
                        custom_schema = validate_custom_schema(cfg.get("custom_schema") or {})
                        profile_meta = {"name": str(prow["name"]), "version": str(prow["version"])}
            except Exception:  # noqa: BLE001
                custom_schema = {}
                profile_meta = None

        coverage_fields: Dict[str, Dict[str, Any]] = {}
        validate_val = None
        if custom_schema:
            from services.static_export.profiles import validate_custom_value as validate_val

        for key in sorted(set(meta_facets.keys()) | set(custom_schema.keys())):
            key_docs = doc_vals_by_key.get(key, {})
            populated = len(key_docs)
            coverage = round(populated / total_documents, 4) if total_documents > 0 else 0.0
            entry: Dict[str, Any] = {
                "populated": populated,
                "coverage": coverage,
                "distinct_values": len(seen_norm.get(key, set())),
            }
            spec = custom_schema.get(key)
            if spec is not None:
                invalid_count = 0
                if validate_val is not None:
                    for vals, is_list in key_docs.values():
                        reconstructed: Any = vals if (is_list or len(vals) > 1) else vals[0]
                        ok, _ = validate_val(reconstructed, spec)
                        if not ok:
                            invalid_count += 1
                entry["type"] = spec["type"]
                if spec.get("role"):
                    entry["role"] = spec["role"]
                if spec.get("values"):
                    entry["ordered_values"] = list(spec["values"])
                if spec.get("labels"):
                    entry["labels"] = dict(spec["labels"])
                entry["invalid_values"] = invalid_count
            coverage_fields[key] = entry

        field_coverage: Dict[str, Any] = {
            "total_documents": total_documents,
            "fields": coverage_fields,
        }
        if profile_meta is not None:
            field_coverage["profile"] = profile_meta

        return {
            "source_formats": formats,
            "metadata": meta_facets,
            "documents": documents,
            "field_coverage": field_coverage,
        }

    def clear_chunk_boosts(self) -> None:
        """Forget every reviewer's per-chunk ranking.

        Separate from clear_all: a re-index empties the tables and rebuilds the
        same chunks, so their boosts stay; emptying a collection does not.
        """
        with sqlite_connect(self.db_path) as conn:
            conn.execute("DELETE FROM chunk_boosts")
            conn.commit()

    def clear_all(self):
        """Clear all chunks and documents from the metadata store."""
        with sqlite_connect(self.db_path) as conn:
            mark_sources_withheld(conn, self._held_document_ids(conn))
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM documents")
            conn.execute("DELETE FROM document_figures")
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_entities'"
            ).fetchone():
                conn.execute("DELETE FROM chunk_entities")
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_metadata'"
            ).fetchone():
                conn.execute("DELETE FROM document_metadata")
            conn.commit()
            logger.info("Cleared all metadata from database")
