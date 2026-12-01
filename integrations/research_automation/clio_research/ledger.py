"""What has been done so far, kept where a crash cannot lose it.

One SQLite file, one host. Every change is its own transaction and is on disk
before the next request to Clio is made: the point of the ledger is that an
upload's intent (``submitting``) and its job id (``submitted``) outlive the
process that made them.

Two things are kept:

* ``run_sources``: one row for each source in each run, saying how far that
  source's upload got. A row in an *open* state is unfinished work, and the next
  run picks it up before it plans anything.
* ``sources``: for each source, the version last proven searchable. A version is
  written here only by ``mark_verified``, in the same transaction that records
  the proof.

It holds identities, hashes, states, job ids and the reasons Clio gave. It
holds no source text and no credential.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA_VERSION = 4

# States of one source within a run (docs/RESEARCH_AUTOMATION.md, sections 2.5 and 4.3).
SNAPSHOTTED = "snapshotted"
EMPTY_LOCAL = "empty_local"
REJECTED_LOCAL = "rejected_local"
SUBMITTING = "submitting"
SUBMITTED = "submitted"
NOT_SUBMITTED = "not_submitted"
REFUSED = "refused"
UNAVAILABLE = "unavailable"
INDEXED = "indexed"
FAILED = "failed"
ABSENT_AFTER_INDEX = "absent_after_index"
JOB_FAILED = "job_failed"
INGEST_TIMEOUT = "ingest_timeout"
NEEDS_RECONCILIATION = "needs_reconciliation"
UNKNOWN = "unknown"
VERSION_UNCONFIRMED = "version_unconfirmed"
NOT_RETRIEVABLE = "not_retrievable"
VERIFIED = "verified"
CURRENT = "current"                # proven in an earlier run, and unchanged since
DUPLICATE_OF = "duplicate_of"      # the same bytes as another source, which carries them
DRIFTED = "drifted"                # proven earlier, but its document is no longer in Clio
ABANDONED = "abandoned"            # closed by a person, with ``resubmit``
SUPERSEDED = "superseded"          # taken over by a later run's row

# Unfinished work: something was sent, or may have been, and its end is not known or not proven.
OPEN_STATES = (SUBMITTING, SUBMITTED, INGEST_TIMEOUT, NEEDS_RECONCILIATION, UNKNOWN,
               INDEXED, NOT_RETRIEVABLE, VERSION_UNCONFIRMED)
# Ends that the same bytes would meet again, so they are carried forward, not resent.
REPEATING_FAILURES = (FAILED, REFUSED, ABSENT_AFTER_INDEX)
# States that mean a person has to look before anything more is sent for the source.
NEEDS_A_PERSON = (SUBMITTING, NEEDS_RECONCILIATION, UNKNOWN, VERSION_UNCONFIRMED, DRIFTED)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    snapshot_id   TEXT,
    status        TEXT NOT NULL,
    staged        INTEGER NOT NULL DEFAULT 0,
    options       TEXT NOT NULL DEFAULT '{}',
    external_id   TEXT UNIQUE,
    started_at    TEXT NOT NULL,
    finished_at   TEXT
);
CREATE TABLE IF NOT EXISTS retrieval_reports (
    run_id      TEXT PRIMARY KEY REFERENCES runs(run_id),
    fingerprint TEXT NOT NULL,
    status      TEXT NOT NULL,
    path        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS generations (
    generation_id TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES runs(run_id),
    fingerprint   TEXT NOT NULL,
    status        TEXT NOT NULL,
    reason        TEXT,
    path          TEXT,
    regenerated   INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    finished_at   TEXT
);
CREATE TABLE IF NOT EXISTS generation_questions (
    generation_id TEXT NOT NULL REFERENCES generations(generation_id),
    question_id   TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (generation_id, question_id)
);
CREATE TABLE IF NOT EXISTS run_sources (
    run_id         TEXT NOT NULL REFERENCES runs(run_id),
    source_id      TEXT NOT NULL,
    upload_name    TEXT NOT NULL,
    size           INTEGER NOT NULL,
    content_sha256 TEXT,
    state          TEXT NOT NULL,
    job_id         INTEGER,
    document_id    TEXT,
    detail         TEXT NOT NULL DEFAULT '{}',
    carried_from   TEXT,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (run_id, source_id)
);
CREATE TABLE IF NOT EXISTS sources (
    source_id           TEXT PRIMARY KEY,
    upload_name         TEXT NOT NULL,
    current_sha256      TEXT,
    current_document_id TEXT,
    current_size        INTEGER,
    current_run_id      TEXT,
    current_at          TEXT,
    resubmit            INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS stage_outcomes (
    run_id      TEXT NOT NULL REFERENCES runs(run_id),
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}',
    finished_at TEXT NOT NULL,
    PRIMARY KEY (run_id, stage)
);
"""


class LedgerError(Exception):
    """The ledger cannot be used as it is."""


class RunInProgress(Exception):
    """A staged run has been started and neither finished nor abandoned."""

    def __init__(self, run_id: str):
        super().__init__(f"run {run_id} is under way; finish it or abandon it before starting another")
        self.run_id = run_id


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(row: sqlite3.Row) -> dict[str, Any]:
    return {**dict(row), "detail": json.loads(row["detail"])}


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Autocommit off the driver's hands: each change below is one explicit transaction.
        self._db = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute("PRAGMA foreign_keys = ON")
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            found = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if found is not None and found["value"] != str(SCHEMA_VERSION):
                raise LedgerError(
                    f"{self.path} was written by another version of this tool (ledger schema "
                    f"{found['value']}, expected {SCHEMA_VERSION}). Use a new state folder, or the version that made it."
                )
            for statement in filter(None, (s.strip() for s in _SCHEMA.split(";"))):
                db.execute(statement)
            db.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))

    def close(self) -> None:
        self._db.close()

    class _Transaction:
        def __init__(self, db: sqlite3.Connection):
            self._db = db

        def __enter__(self):
            self._db.execute("BEGIN IMMEDIATE")
            return self._db

        def __exit__(self, kind, error, trace):
            self._db.execute("ROLLBACK" if kind else "COMMIT")
            return False

    def _transaction(self) -> "Ledger._Transaction":
        return Ledger._Transaction(self._db)

    # ── runs ─────────────────────────────────────────────────────────────────

    def create_run(self, run_id: str, collection_id: str, *, staged: bool = False,
                   options: Optional[dict[str, Any]] = None, external_id: Optional[str] = None) -> list[str]:
        """Start a run. Only ever called while holding the run lock.

        A run made in one go holds the lock for its whole life, so one found
        still marked running was cut short (its process died): it is closed as
        interrupted, and its id returned. A *staged* run is driven one stage at
        a time by something else and holds no lock between stages, so one found
        running may well be alive: a new run is refused until it is finished or
        abandoned.

        ``external_id`` is the name something outside gave this run (an
        orchestrator's own run id). It is kept so that the same trigger always
        finds the same run, and with it the same inputs.
        """
        with self._transaction() as db:
            under_way = db.execute("SELECT run_id FROM runs WHERE status = 'running' AND staged = 1").fetchone()
            if under_way is not None:
                raise RunInProgress(under_way["run_id"])
            stale = [r["run_id"] for r in db.execute("SELECT run_id FROM runs WHERE status = 'running'")]
            db.execute("UPDATE runs SET status = 'interrupted', finished_at = ? WHERE status = 'running'", (utc_now(),))
            db.execute("INSERT INTO runs (run_id, collection_id, status, staged, options, external_id, started_at) "
                       "VALUES (?, ?, 'running', ?, ?, ?, ?)",
                       (run_id, collection_id, int(staged), json.dumps(options or {}, sort_keys=True),
                        external_id, utc_now()))
        return stale

    def bound_to(self) -> Optional[dict[str, str]]:
        """The Clio host and collection this ledger was first used for, if it has been used."""
        found = self._db.execute("SELECT value FROM meta WHERE key = 'bound_to'").fetchone()
        return None if found is None else json.loads(found["value"])

    def bind_to(self, clio_host: str, collection_id: str) -> None:
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('bound_to', ?)",
                             (json.dumps({"clio_host": clio_host, "collection_id": collection_id}, sort_keys=True),))

    def run_for(self, external_id: str) -> Optional[dict[str, Any]]:
        """The run that was started for this outside name, if there is one."""
        row = self._db.execute("SELECT * FROM runs WHERE external_id = ?", (external_id,)).fetchone()
        return None if row is None else {**dict(row), "options": json.loads(row["options"])}

    def newest_run_id(self) -> Optional[str]:
        row = self._db.execute("SELECT run_id FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()
        return None if row is None else row["run_id"]

    def reopen_run(self, run_id: str) -> None:
        """A closed run whose stage is being run again is under way once more,
        and holds off a new run until it is closed again."""
        with self._transaction() as db:
            db.execute("UPDATE runs SET status = 'running', staged = 1, finished_at = NULL WHERE run_id = ?",
                       (run_id,))

    def bind_snapshot(self, run_id: str, snapshot_id: str, sources: Iterable[Any]) -> None:
        """Fix which inputs this run is about. Done once, before anything is uploaded."""
        with self._transaction() as db:
            db.execute("UPDATE runs SET snapshot_id = ? WHERE run_id = ?", (snapshot_id, run_id))
            for source in sources:
                detail = {"reason": source.reason} if source.reason else {}
                db.execute(
                    "INSERT INTO run_sources (run_id, source_id, upload_name, size, content_sha256, state, "
                    "detail, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, source.source_id, source.upload_name, source.size, source.content_sha256,
                     source.state, json.dumps(detail, sort_keys=True), utc_now()),
                )

    def finish_run(self, run_id: str, status: str) -> None:
        with self._transaction() as db:
            db.execute("UPDATE runs SET status = ?, finished_at = ? WHERE run_id = ?", (status, utc_now(), run_id))

    def get_run(self, run_id: str) -> dict[str, Any]:
        row = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return {**dict(row), "options": json.loads(row["options"])}

    def recent_runs(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT * FROM runs ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(row), "options": json.loads(row["options"])} for row in rows]

    # ── retrieval reports and briefing generations ───────────────────────────
    #
    # What was already checked or drafted for a given set of proven sources, so
    # an unchanged run repeats neither. Answers themselves are files, never rows:
    # the ledger holds no source text and none of the model's.

    def save_retrieval_report(self, run_id: str, fingerprint: str, status: str, path: str) -> None:
        with self._transaction() as db:
            db.execute("INSERT OR REPLACE INTO retrieval_reports VALUES (?, ?, ?, ?, ?)",
                       (run_id, fingerprint, status, path, utc_now()))

    def retrieval_report(self, fingerprint: str) -> Optional[dict[str, Any]]:
        """The newest report made for exactly these sources and checks."""
        row = self._db.execute("SELECT * FROM retrieval_reports WHERE fingerprint = ? ORDER BY rowid DESC LIMIT 1",
                               (fingerprint,)).fetchone()
        return None if row is None else dict(row)

    def create_generation(self, generation_id: str, run_id: str, fingerprint: str, regenerated: bool) -> None:
        with self._transaction() as db:
            db.execute("INSERT INTO generations (generation_id, run_id, fingerprint, status, regenerated, created_at) "
                       "VALUES (?, ?, ?, 'running', ?, ?)",
                       (generation_id, run_id, fingerprint, int(regenerated), utc_now()))

    def finish_generation(self, generation_id: str, status: str, *, reason: Optional[str] = None,
                          path: Optional[str] = None) -> None:
        with self._transaction() as db:
            db.execute("UPDATE generations SET status = ?, reason = ?, path = COALESCE(?, path), finished_at = ? "
                       "WHERE generation_id = ?", (status, reason, path, utc_now(), generation_id))

    def generation_of_run(self, run_id: str, fingerprint: str) -> Optional[dict[str, Any]]:
        """This run's own generation for this scope, if the stage has been here before."""
        row = self._db.execute("SELECT * FROM generations WHERE run_id = ? AND fingerprint = ? "
                               "ORDER BY rowid DESC LIMIT 1", (run_id, fingerprint)).fetchone()
        return None if row is None else dict(row)

    def last_settled_generation(self, fingerprint: str) -> Optional[dict[str, Any]]:
        """The newest generation for this scope that ended in a briefing or a rejection."""
        row = self._db.execute("SELECT * FROM generations WHERE fingerprint = ? AND status IN ('complete', 'rejected') "
                               "ORDER BY rowid DESC LIMIT 1", (fingerprint,)).fetchone()
        return None if row is None else dict(row)

    def note_attempt(self, generation_id: str, question_id: str) -> int:
        """Count a question as put, before it is put: a call whose answer is
        lost has still been made, and may have been paid for."""
        with self._transaction() as db:
            db.execute("INSERT INTO generation_questions (generation_id, question_id, attempts) VALUES (?, ?, 1) "
                       "ON CONFLICT(generation_id, question_id) DO UPDATE SET attempts = attempts + 1",
                       (generation_id, question_id))
            return int(db.execute("SELECT attempts FROM generation_questions WHERE generation_id = ? "
                                  "AND question_id = ?", (generation_id, question_id)).fetchone()["attempts"])

    def attempts(self, generation_id: str) -> dict[str, int]:
        rows = self._db.execute("SELECT question_id, attempts FROM generation_questions WHERE generation_id = ?",
                                (generation_id,)).fetchall()
        return {row["question_id"]: int(row["attempts"]) for row in rows}

    def ask_calls_in_run(self, run_id: str) -> int:
        row = self._db.execute(
            "SELECT COALESCE(SUM(q.attempts), 0) AS calls FROM generation_questions q "
            "JOIN generations g ON g.generation_id = q.generation_id WHERE g.run_id = ?", (run_id,)).fetchone()
        return int(row["calls"])

    # ── one source in one run ────────────────────────────────────────────────

    def set_state(self, run_id: str, source_id: str, state: str, *, job_id: Optional[int] = None,
                  document_id: Optional[str] = None, detail: Optional[dict[str, Any]] = None,
                  carried_from: Optional[str] = None) -> None:
        """Move one source to a new state. ``detail`` is merged into what is already kept."""
        with self._transaction() as db:
            self._set_state(db, run_id, source_id, state, job_id, document_id, detail, carried_from)

    @staticmethod
    def _set_state(db, run_id, source_id, state, job_id=None, document_id=None, detail=None, carried_from=None):
        row = db.execute("SELECT detail FROM run_sources WHERE run_id = ? AND source_id = ?",
                         (run_id, source_id)).fetchone()
        if row is None:
            raise KeyError(source_id)
        merged = {**json.loads(row["detail"]), **(detail or {})}
        db.execute(
            "UPDATE run_sources SET state = ?, job_id = COALESCE(?, job_id), "
            "document_id = COALESCE(?, document_id), detail = ?, "
            "carried_from = COALESCE(?, carried_from), updated_at = ? WHERE run_id = ? AND source_id = ?",
            (state, job_id, document_id, json.dumps(merged, sort_keys=True), carried_from, utc_now(),
             run_id, source_id),
        )

    def begin_upload(self, run_id: str, source_id: str) -> None:
        """Record that an upload is about to be sent."""
        with self._transaction() as db:
            self._set_state(db, run_id, source_id, SUBMITTING)

    def resubmit_used(self, source_id: str) -> None:
        """A person's request to send this source again has been acted on: Clio took
        the upload, may have, or gave its answer about this file."""
        with self._transaction() as db:
            db.execute("UPDATE sources SET resubmit = 0 WHERE source_id = ?", (source_id,))

    def staged_run_under_way(self) -> Optional[str]:
        """The run something else is driving one stage at a time, if one is open."""
        row = self._db.execute("SELECT run_id FROM runs WHERE status = 'running' AND staged = 1").fetchone()
        return None if row is None else row["run_id"]

    def clear_stage(self, run_id: str, stage: str) -> None:
        """A stage is starting again: how it ended last time no longer describes it."""
        with self._transaction() as db:
            db.execute("DELETE FROM stage_outcomes WHERE run_id = ? AND stage = ?", (run_id, stage))

    def mark_verified(self, run_id: str, source_id: str, detail: dict[str, Any]) -> None:
        """The proof and what it proves, together: this version is now the source's current one."""
        with self._transaction() as db:
            self._set_state(db, run_id, source_id, VERIFIED, detail=detail)
            row = db.execute("SELECT * FROM run_sources WHERE run_id = ? AND source_id = ?",
                             (run_id, source_id)).fetchone()
            db.execute(
                "INSERT INTO sources (source_id, upload_name, current_sha256, current_document_id, current_size, "
                "current_run_id, current_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source_id) DO UPDATE SET upload_name = excluded.upload_name, "
                "current_sha256 = excluded.current_sha256, current_document_id = excluded.current_document_id, "
                "current_size = excluded.current_size, current_run_id = excluded.current_run_id, "
                "current_at = excluded.current_at",
                (source_id, row["upload_name"], row["content_sha256"], row["document_id"], row["size"],
                 run_id, utc_now()),
            )

    def get_source(self, run_id: str, source_id: str) -> dict[str, Any]:
        row = self._db.execute("SELECT * FROM run_sources WHERE run_id = ? AND source_id = ?",
                               (run_id, source_id)).fetchone()
        if row is None:
            raise KeyError(source_id)
        return _row(row)

    def sources(self, run_id: str, state: Optional[str] = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM run_sources WHERE run_id = ?"
        args: list[Any] = [run_id]
        if state is not None:
            sql += " AND state = ?"
            args.append(state)
        return [_row(row) for row in self._db.execute(sql + " ORDER BY source_id", args).fetchall()]

    # ── a source across runs ─────────────────────────────────────────────────

    def source_record(self, source_id: str) -> Optional[dict[str, Any]]:
        row = self._db.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        return None if row is None else {**dict(row), "resubmit": bool(row["resubmit"])}

    def source_records(self) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT * FROM sources ORDER BY source_id").fetchall()
        return [{**dict(row), "resubmit": bool(row["resubmit"])} for row in rows]

    def known_source_ids(self) -> list[str]:
        """Every source any run has ever had, proven or not."""
        rows = self._db.execute("SELECT DISTINCT source_id FROM run_sources ORDER BY source_id").fetchall()
        return [row["source_id"] for row in rows]

    def _newest(self, source_id: str, states: tuple[str, ...], exclude_run: Optional[str]) -> Optional[dict[str, Any]]:
        marks = ", ".join("?" for _ in states)
        row = self._db.execute(
            f"SELECT * FROM run_sources WHERE source_id = ? AND carried_from IS NULL AND state IN ({marks}) "
            "AND run_id IS NOT ? ORDER BY rowid DESC LIMIT 1",
            (source_id, *states, exclude_run),
        ).fetchone()
        return None if row is None else _row(row)

    def open_row(self, source_id: str, *, exclude_run: Optional[str] = None) -> Optional[dict[str, Any]]:
        """The source's unfinished upload from an earlier run, if there is one."""
        return self._newest(source_id, OPEN_STATES, exclude_run)

    def last_attempt(self, source_id: str, *, exclude_run: Optional[str] = None) -> Optional[dict[str, Any]]:
        """The newest row in which something was actually tried for this source."""
        row = self._db.execute(
            "SELECT * FROM run_sources WHERE source_id = ? AND carried_from IS NULL AND run_id IS NOT ? "
            "AND state NOT IN (?, ?, ?, ?, ?, ?) ORDER BY rowid DESC LIMIT 1",
            (source_id, exclude_run, SNAPSHOTTED, CURRENT, DUPLICATE_OF, DRIFTED, EMPTY_LOCAL, REJECTED_LOCAL),
        ).fetchone()
        return None if row is None else _row(row)

    def adopt(self, run_id: str, earlier: dict[str, Any]) -> None:
        """Move an earlier run's unfinished upload of the same bytes onto this
        run's row, so there is one live record of it."""
        with self._transaction() as db:
            self._set_state(db, run_id, earlier["source_id"], earlier["state"], earlier["job_id"],
                            earlier["document_id"], {**earlier["detail"], "resumed_from_run": earlier["run_id"]})
            self._set_state(db, earlier["run_id"], earlier["source_id"], SUPERSEDED,
                            detail={"superseded_by_run": run_id})

    def request_resubmit(self, source_id: str) -> dict[str, Any]:
        """A person says: send this source again on the next run. Closes whatever
        was unfinished for it. KeyError for a source the ledger has never seen."""
        with self._transaction() as db:
            known = db.execute("SELECT upload_name FROM run_sources WHERE source_id = ? ORDER BY rowid DESC LIMIT 1",
                               (source_id,)).fetchone()
            if known is None:
                raise KeyError(source_id)
            marks = ", ".join("?" for _ in OPEN_STATES)
            closed = db.execute(
                f"UPDATE run_sources SET state = ?, updated_at = ? WHERE source_id = ? AND carried_from IS NULL "
                f"AND state IN ({marks})", (ABANDONED, utc_now(), source_id, *OPEN_STATES)).rowcount
            db.execute(
                "INSERT INTO sources (source_id, upload_name, resubmit) VALUES (?, ?, 1) "
                "ON CONFLICT(source_id) DO UPDATE SET resubmit = 1", (source_id, known["upload_name"]))
        return {"source_id": source_id, "resubmit": True, "closed_unfinished": closed}

    # ── stages ───────────────────────────────────────────────────────────────

    def record_stage(self, run_id: str, stage: str, status: str, detail: Optional[dict[str, Any]] = None) -> None:
        with self._transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO stage_outcomes (run_id, stage, status, detail, finished_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, stage, status, json.dumps(detail or {}, sort_keys=True), utc_now()),
            )

    def stages(self, run_id: str) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT stage, status, detail, finished_at FROM stage_outcomes WHERE run_id = ? ORDER BY rowid",
            (run_id,)).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]
