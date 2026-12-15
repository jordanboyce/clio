"""Adjudicable release-gate finding clearances stored per collection.

Allows a named reviewer (or two distinct reviewers when
``EXPORT_REQUIRE_TWO_PERSON_REVIEW`` is enforced with an identity provider) to
clear a specific spill or personal-data finding with a recorded justification.

Every clearance is bound to ``(finding_id, rule_id, text_sha256)``. If the
underlying passage text changes by even one character, the ``text_sha256`` and
``finding_id`` change and the clearance lapses automatically — fail-closed
never degrades silently.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.sqlite_utils import sqlite_connect
from services.static_export.common import StaticExportError

MIN_REASON_CHARS = 8
MAX_REASON_CHARS = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS static_export_clearances (
    finding_id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    page INTEGER,
    text_sha256 TEXT NOT NULL,
    reason TEXT NOT NULL,
    reviewer_1 TEXT NOT NULL,
    reviewed_1_at TEXT NOT NULL,
    reviewer_2 TEXT,
    reviewed_2_at TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db_path(collection_id: str) -> Path:
    from services.collection_service import collection_service

    return collection_service.get_indexes_path(collection_id) / "metadata.db"


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)


def _is_effective(row: Dict[str, Any], *, two_person: bool) -> bool:
    if not row.get("reviewer_1") or not row.get("reason"):
        return False
    if two_person:
        r2 = (row.get("reviewer_2") or "").strip()
        return bool(r2 and r2.casefold() != row["reviewer_1"].strip().casefold())
    return True


def list_clearances(collection_id: str) -> List[Dict[str, Any]]:
    """Return every recorded clearance for a collection (oldest to newest)."""
    from services.static_export import disclosure

    path = _db_path(collection_id)
    if not path.exists():
        return []
    two_person = disclosure.two_person_review_enforced()
    with sqlite_connect(path) as conn:
        conn.row_factory = sqlite3.Row
        _ensure_table(conn)
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM static_export_clearances ORDER BY reviewed_1_at, finding_id"
            ).fetchall()
        ]
    for r in rows:
        r["effective"] = _is_effective(r, two_person=two_person)
        r["needs_second_reviewer"] = two_person and not r["effective"]
    return rows


def clear_finding(
    collection_id: str,
    *,
    finding_id: str,
    rule_id: str,
    document_id: str,
    text_sha256: str,
    reviewer: str,
    reason: str,
    page: Optional[int] = None,
) -> Dict[str, Any]:
    """Record a reviewer's clearance for one content-addressed finding."""
    from services import audit
    from services.static_export import disclosure

    fid = str(finding_id or "").strip()
    actor = str(reviewer or "").strip()
    why = " ".join(str(reason or "").split())
    if not fid.startswith("fnd_"):
        raise StaticExportError("finding_id must be a valid finding id (fnd_...).", "option")
    if not actor:
        raise StaticExportError("A named reviewer is required to clear a release-gate finding.", "option")
    if len(why) < MIN_REASON_CHARS or len(why) > MAX_REASON_CHARS:
        raise StaticExportError(
            f"Clearance reason must be between {MIN_REASON_CHARS} and {MAX_REASON_CHARS} characters.",
            "option",
        )
    if not rule_id or not text_sha256:
        raise StaticExportError("rule_id and text_sha256 are required to bind a clearance to content.", "option")

    path = _db_path(collection_id)
    if not path.exists():
        raise StaticExportError(f"Collection '{collection_id}' has no index database.", "not_found")

    two_person = disclosure.two_person_review_enforced()
    now = _now()
    with sqlite_connect(path) as conn:
        conn.row_factory = sqlite3.Row
        _ensure_table(conn)
        existing = conn.execute(
            "SELECT * FROM static_export_clearances WHERE finding_id = ?", (fid,)
        ).fetchone()
        if existing is not None:
            row = dict(existing)
            if two_person and not row.get("reviewer_2"):
                if row["reviewer_1"].strip().casefold() == actor.casefold():
                    raise StaticExportError(
                        "Two-person review is enforced: a second, different reviewer must co-sign this clearance.",
                        "two_person",
                    )
                conn.execute(
                    "UPDATE static_export_clearances SET reviewer_2 = ?, reviewed_2_at = ? WHERE finding_id = ?",
                    (actor, now, fid),
                )
            else:
                # Re-recording updates reason/reviewer_1 and clears reviewer_2 so co-sign must be redone.
                conn.execute(
                    """UPDATE static_export_clearances
                       SET rule_id = ?, document_id = ?, page = ?, text_sha256 = ?,
                           reason = ?, reviewer_1 = ?, reviewed_1_at = ?,
                           reviewer_2 = NULL, reviewed_2_at = NULL
                       WHERE finding_id = ?""",
                    (rule_id, document_id, page, text_sha256, why, actor, now, fid),
                )
        else:
            conn.execute(
                """INSERT INTO static_export_clearances
                   (finding_id, rule_id, document_id, page, text_sha256, reason, reviewer_1, reviewed_1_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (fid, rule_id, document_id, page, text_sha256, why, actor, now),
            )
        conn.commit()
        saved = dict(
            conn.execute("SELECT * FROM static_export_clearances WHERE finding_id = ?", (fid,)).fetchone()
        )

    saved["effective"] = _is_effective(saved, two_person=two_person)
    saved["needs_second_reviewer"] = two_person and not saved["effective"]
    audit.record(
        "collection.static_finding_cleared",
        actor=actor,
        collection_id=collection_id,
        detail={
            "finding_id": fid,
            "rule_id": rule_id,
            "document_id": document_id,
            "effective": saved["effective"],
        },
    )
    return saved


def revoke_clearance(collection_id: str, finding_id: str, *, actor: str = "operator") -> bool:
    """Remove a recorded clearance so the finding blocks export again."""
    from services import audit

    path = _db_path(collection_id)
    if not path.exists():
        return False
    with sqlite_connect(path) as conn:
        _ensure_table(conn)
        cur = conn.execute("DELETE FROM static_export_clearances WHERE finding_id = ?", (finding_id,))
        conn.commit()
        removed = cur.rowcount > 0
    if removed:
        audit.record(
            "collection.static_finding_revoked",
            actor=actor,
            collection_id=collection_id,
            detail={"finding_id": finding_id},
        )
    return removed


def prune_clearances(db_path: Path) -> None:
    """Drop clearances from a bundle database copy so approvals never survive transfer."""
    if not db_path.exists():
        return
    with sqlite_connect(db_path) as conn:
        try:
            conn.execute("DELETE FROM static_export_clearances")
            conn.commit()
        except sqlite3.OperationalError:
            pass


def filter_cleared(
    collection_id: str,
    findings: Iterable[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Partition findings into ``(active_blocking_findings, cleared_findings)``.

    A clearance applies ONLY when ``finding_id``, ``rule_id``, AND
    ``text_sha256`` all match and the clearance satisfies current review policy
    (single or two-person). Changed text automatically lapses prior clearances.
    """
    clearances = {c["finding_id"]: c for c in list_clearances(collection_id)}
    active: List[Dict[str, Any]] = []
    cleared: List[Dict[str, Any]] = []
    for f in findings or ():
        fid = f.get("finding_id") or ""
        c = clearances.get(fid)
        if (
            c is not None
            and c.get("effective")
            and c.get("rule_id") == f.get("rule_id")
            and c.get("text_sha256") == f.get("text_sha256")
        ):
            cleared.append({
                **f,
                "cleared": True,
                "clearance": {
                    "reviewer_1": c["reviewer_1"],
                    "reviewed_1_at": c["reviewed_1_at"],
                    "reviewer_2": c.get("reviewer_2"),
                    "reviewed_2_at": c.get("reviewed_2_at"),
                    "reason": c["reason"],
                },
            })
        else:
            item = {**f, "cleared": False}
            if c is not None and c.get("needs_second_reviewer"):
                item["needs_second_reviewer"] = True
            active.append(item)
    return active, cleared
