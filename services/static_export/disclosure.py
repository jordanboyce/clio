"""Collection-level cleared disclosure notices for controlled research.

When a collection holds controlled sources (e.g. Export Controlled, CUI, OUO,
NDA, Proprietary) whose marking allows ``collection_notice`` export, Clio never
publishes those sources' passages, vectors, filenames, hashes, or exact counts.
Instead, the owner can author and approve a separate, high-level disclosure
notice (broad topic/capability hint, control caveat, and access pathway / POC).

Review workflow adapts to the deployment:
- Solo / self-hosted (no ``IDENTITY_PROVIDER``): explicit single-person
  self-review and sign-off after the local spill scanner passes.
- Multi-user / enclave (``IDENTITY_PROVIDER`` active and
  ``EXPORT_REQUIRE_TWO_PERSON_REVIEW=true``): two-person integrity — the
  approver must be a different verified identity than the author.

Any edit to the notice text changes its SHA-256 digest and automatically
revokes prior approval. Bundles and clones carry the draft unapproved.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from config import settings
from services.static_export.common import StaticExportError
from services.static_export.spill_check import scan_disclosure

_SETTINGS = "static_export_disclosure:{}"

MAX_TITLE = 160
MAX_SUMMARY = 2000
MAX_TOPICS = 12
MAX_TOPIC_CHARS = 60
MAX_CONTROL_NOTICE = 300
MAX_ACCESS = 500
MAX_RELEASE_REF = 120
MAX_REVIEW_NOTE = 400


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def two_person_review_enforced() -> bool:
    """True when deployment requires a second verified person to approve."""
    return bool(
        getattr(settings, "export_require_two_person_review", False)
        and str(getattr(settings, "identity_provider", "") or "").strip()
    )


def review_mode() -> str:
    return "two_person" if two_person_review_enforced() else "self"


def content_digest(notice: Dict[str, Any]) -> str:
    """Stable SHA-256 over the releasable fields of a disclosure notice."""
    payload = {
        "title": notice.get("title") or "",
        "summary": notice.get("summary") or "",
        "topics": list(notice.get("topics") or []),
        "control_notice": notice.get("control_notice") or "",
        "access_instructions": notice.get("access_instructions") or "",
        "release_reference": notice.get("release_reference") or "",
        "show_release_reference": bool(notice.get("show_release_reference", False)),
        "searchable": bool(notice.get("searchable", True)),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _clean_topics(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, list):
        items = [" ".join(str(x or "").split()) for x in raw if str(x or "").strip()]
    else:
        raise StaticExportError("Topics must be a list of short phrases.", "disclosure")
    out: List[str] = []
    seen = set()
    for item in items:
        if len(item) > MAX_TOPIC_CHARS:
            raise StaticExportError(f"Each topic must be at most {MAX_TOPIC_CHARS} characters.", "disclosure")
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    if len(out) > MAX_TOPICS:
        raise StaticExportError(f"At most {MAX_TOPICS} topics.", "disclosure")
    return out


def _clean_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    title = " ".join(str(data.get("title") or "").split())
    summary = str(data.get("summary") or "").strip()
    control_notice = " ".join(str(data.get("control_notice") or "").split())
    access_instructions = str(data.get("access_instructions") or "").strip()
    release_reference = " ".join(str(data.get("release_reference") or "").split())
    topics = _clean_topics(data.get("topics"))
    show_release_reference = bool(data.get("show_release_reference", False))
    searchable = bool(data.get("searchable", True))

    if not title or len(title) > MAX_TITLE:
        raise StaticExportError(f"A disclosure title needs 1 to {MAX_TITLE} characters.", "disclosure")
    if not summary or len(summary) > MAX_SUMMARY:
        raise StaticExportError(f"A disclosure summary needs 1 to {MAX_SUMMARY} characters.", "disclosure")
    if len(control_notice) > MAX_CONTROL_NOTICE:
        raise StaticExportError(f"Control notice must be at most {MAX_CONTROL_NOTICE} characters.", "disclosure")
    if len(access_instructions) > MAX_ACCESS:
        raise StaticExportError(f"Access instructions must be at most {MAX_ACCESS} characters.", "disclosure")
    if len(release_reference) > MAX_RELEASE_REF:
        raise StaticExportError(f"Release reference must be at most {MAX_RELEASE_REF} characters.", "disclosure")

    return {
        "title": title,
        "summary": summary,
        "topics": topics,
        "control_notice": control_notice,
        "access_instructions": access_instructions,
        "release_reference": release_reference,
        "show_release_reference": show_release_reference,
        "searchable": searchable,
    }


def load(collection_id: str) -> Optional[Dict[str, Any]]:
    from services.app_database import app_db

    saved = app_db.get_config(_SETTINGS.format(collection_id), None)
    if not isinstance(saved, dict) or not saved.get("title") or not saved.get("summary"):
        return None
    return dict(saved)


def _save(collection_id: str, record: Optional[Dict[str, Any]]) -> None:
    from services.app_database import app_db

    key = _SETTINGS.format(collection_id)
    if record is None:
        app_db.delete_config(key)
    else:
        app_db.set_config(key, record)


def delete_for_collection(collection_id: str) -> None:
    _save(collection_id, None)


def is_approved_and_current(notice: Optional[Dict[str, Any]]) -> bool:
    if not notice or not notice.get("approved_at"):
        return False
    return notice.get("approved_digest") == content_digest(notice)


def save_disclosure(collection_id: str, data: Dict[str, Any], *, actor: Optional[str]) -> Dict[str, Any]:
    """Save or update a collection-level disclosure notice draft.

    Preserves existing approval only if the releasable content digest is unchanged.
    """
    cleaned = _clean_payload(data)
    existing = load(collection_id) or {}
    digest = content_digest(cleaned)
    unchanged = existing and existing.get("approved_digest") == digest and bool(existing.get("approved_at"))
    now = _now()
    record = {
        "id": existing.get("id") or f"notice-{uuid.uuid4().hex[:12]}",
        **cleaned,
        "digest": digest,
        "authored_by": actor or "owner",
        "authored_at": now,
        "approved_by": existing.get("approved_by") if unchanged else None,
        "approved_at": existing.get("approved_at") if unchanged else None,
        "approved_digest": existing.get("approved_digest") if unchanged else None,
        "review_note": existing.get("review_note") if unchanged else "",
        "review_mode": existing.get("review_mode") if unchanged else None,
    }
    _save(collection_id, record)
    return record


def approve_disclosure(
    collection_id: str,
    *,
    approved: bool = True,
    actor: Optional[str],
    review_note: str = "",
    withheld_filenames: Iterable[str] = (),
) -> Dict[str, Any]:
    """Approve or revoke a collection-level disclosure notice."""
    record = load(collection_id)
    if not record:
        raise StaticExportError("Write and save a collection disclosure notice before approving it.", "not_found")
    note = " ".join(str(review_note or "").split())[:MAX_REVIEW_NOTE]
    if not approved:
        record["approved_by"] = None
        record["approved_at"] = None
        record["approved_digest"] = None
        record["review_note"] = note
        record["review_mode"] = None
        _save(collection_id, record)
        return record

    findings = scan_disclosure(record, withheld_filenames=withheld_filenames)
    if findings:
        raise StaticExportError(
            f"Disclosure notice failed spill check: {findings[0]['message']}",
            "spill_check",
        )

    who = (actor or "").strip() or "owner"
    if two_person_review_enforced():
        author = (record.get("authored_by") or "").strip()
        if not actor or not author or who.casefold() == author.casefold():
            raise StaticExportError(
                "Two-person review is enabled: a different signed-in reviewer must approve this disclosure notice.",
                "two_person_required",
            )

    record["approved_by"] = who
    record["approved_at"] = _now()
    record["approved_digest"] = content_digest(record)
    record["review_note"] = note
    record["review_mode"] = review_mode()
    _save(collection_id, record)
    return record


def remove_disclosure(collection_id: str) -> None:
    _save(collection_id, None)


def default_control_notice(marking_labels: Iterable[str]) -> str:
    labels = sorted({str(m).strip() for m in marking_labels if str(m).strip()})
    if labels:
        joined = ", ".join(labels)
        return (f"This collection includes controlled research ({joined}). "
                "Source documents and technical details are withheld from this web export.")
    return "Additional controlled research exists for this topic. Source details are withheld from this web export."


def public_entry(notice: Dict[str, Any], *, fallback_markings: Iterable[str] = ()) -> Dict[str, Any]:
    """Safe, published representation of an approved disclosure notice.

    Never emits withheld source counts, filenames, content hashes, author
    identities, or internal review notes.
    """
    entry: Dict[str, Any] = {
        "id": notice.get("id") or f"notice-{uuid.uuid4().hex[:12]}",
        "title": notice["title"],
        "summary": notice["summary"],
        "topics": list(notice.get("topics") or []),
        "control_notice": notice.get("control_notice") or default_control_notice(fallback_markings),
        "access_instructions": notice.get("access_instructions") or "",
        "searchable": bool(notice.get("searchable", True)),
        "approved_at": (notice.get("approved_at") or "")[:10],
    }
    if notice.get("show_release_reference") and notice.get("release_reference"):
        entry["release_reference"] = notice["release_reference"]
    return entry


def carried(collection_id: str) -> Optional[Dict[str, Any]]:
    """For a bundle or clone: draft fields only, without approval state."""
    record = load(collection_id)
    if not record:
        return None
    return {k: record.get(k) for k in (
        "title", "summary", "topics", "control_notice", "access_instructions",
        "release_reference", "show_release_reference", "searchable",
    )}


def restore(collection_id: str, payload: Any) -> bool:
    """Restore a carried disclosure notice draft, always unapproved."""
    if not isinstance(payload, dict):
        return False
    try:
        cleaned = _clean_payload(payload)
    except StaticExportError:
        return False
    record = {
        "id": f"notice-{uuid.uuid4().hex[:12]}",
        **cleaned,
        "digest": content_digest(cleaned),
        "authored_by": "import",
        "authored_at": _now(),
        "approved_by": None,
        "approved_at": None,
        "approved_digest": None,
        "review_note": "",
        "review_mode": None,
    }
    _save(collection_id, record)
    return True


def build_review_dossier(collection_id: str) -> str:
    """Plaintext Markdown Air-Gap Release Review Dossier (internal review only).

    Designed for an owner, ISSO, Derivative Classifier, or Export Control
    Officer reviewing what will cross an air gap before publication. Never
    placed inside the published website files.
    """
    from services import data_controls
    from services.static_export.gate import _survey

    survey = _survey(collection_id)
    try:
        col = survey["collection"]
        notice = load(collection_id)
        approved = is_approved_and_current(notice)
        withheld_docs = survey.get("controlled_documents") or []
        withheld_names = [d.get("filename") or "" for d in withheld_docs]
        kept_docs = survey["documents"]

        # Read passages of kept public sources for the spill check report.
        passages: List[Dict[str, Any]] = []
        if kept_docs:
            marks = ",".join("?" * len(kept_docs))
            rows = survey["conn"].execute(
                f"SELECT document_id, page_number, text FROM chunks WHERE document_id IN ({marks}) "
                f"ORDER BY document_id, page_number, chunk_index",
                [d["document_id"] for d in kept_docs],
            ).fetchall()
            passages = [{"document_id": r["document_id"], "page": r["page_number"], "text": r["text"]} for r in rows]

        from services.static_export.spill_check import scan_export_content

        findings = scan_export_content(
            passages,
            kept_docs,
            disclosure=notice if notice else None,
            withheld_filenames=withheld_names,
        )
    finally:
        survey["conn"].close()

    by_marking: Dict[str, int] = {}
    for d in withheld_docs:
        m = data_controls.label_of(d.get("effective_classification")) or "Local only"
        by_marking[m] = by_marking.get(m, 0) + 1

    lines = [
        f"# Air-Gap Release Review Dossier — {col.get('name') or collection_id}",
        "",
        "> **INTERNAL REVIEW ARTIFACT ONLY — DO NOT PUBLISH TO THE WEB ASSET.**",
        "",
        f"- **Generated (UTC):** {_now()}",
        f"- **Collection:** {col.get('name') or collection_id} (`{collection_id}`)",
        f"- **Sensitivity:** {survey['sensitivity']}",
        f"- **Collection classification:** {data_controls.label_of(col.get('classification')) or 'None'}",
        f"- **Review policy:** {'Two-person review (approver != author)' if two_person_review_enforced() else 'Self-review (single-user / local host)'}",
        f"- **Export status:** {'READY' if not survey['blockers'] and not findings else 'BLOCKED'}",
        "",
        "## 1. Source Disposition (Internal Eyes Only)",
        "",
        f"- **Public sources included in export:** {len(kept_docs)} ({survey['passages']} passages)",
        f"- **Controlled sources withheld:** {len(withheld_docs)}",
        f"- **Held for review (excluded):** {survey['held']}",
        f"- **Non-Public sensitivity (excluded):** {survey['not_public']}",
    ]
    if by_marking:
        lines.append("- **Withheld controlled sources by marking:** " + ", ".join(
            f"{label}: {count}" for label, count in sorted(by_marking.items())
        ))
    if survey["blockers"]:
        lines += ["", "### Current Blockers", ""]
        for b in survey["blockers"]:
            lines.append(f"- `{b['code']}`: {b['message']}")

    lines += ["", "## 2. Collection-Level Cleared Disclosure Notice", ""]
    if not notice:
        lines.append("_No collection-level disclosure notice authored._")
    else:
        lines += [
            f"- **Approval status:** {'APPROVED' if approved else 'UNAPPROVED (draft)'}",
            f"- **Authored by:** {notice.get('authored_by') or 'unknown'} at {notice.get('authored_at') or 'unknown'}",
            f"- **Approved by:** {notice.get('approved_by') or '—'} at {notice.get('approved_at') or '—'}",
            f"- **Content SHA-256:** `{content_digest(notice)}`",
            f"- **Release reference:** {notice.get('release_reference') or '—'} "
            f"({'published' if notice.get('show_release_reference') else 'internal only'})",
            f"- **Searchable in web widget:** {'yes (cleared notice text only)' if notice.get('searchable', True) else 'no'}",
            "",
            f"**Title:** {notice.get('title')}",
            "",
            f"**Topics:** {', '.join(notice.get('topics') or []) or '—'}",
            "",
            "**Cleared Summary:**",
            "",
            notice.get("summary") or "",
            "",
            f"**Control Notice:** {notice.get('control_notice') or default_control_notice(by_marking.keys())}",
            "",
            f"**Access Instructions:** {notice.get('access_instructions') or '—'}",
        ]
        if notice.get("review_note"):
            lines += ["", f"**Reviewer Note:** {notice.get('review_note')}"]

    lines += ["", "## 3. Automated Spill-Scanner Report", ""]
    from services.static_export import adjudication
    active_findings, cleared_findings = adjudication.filter_cleared(collection_id, findings)
    if not active_findings:
        lines.append("PASS — No uncleared formal control markings, blocked export terms, or withheld filenames detected.")
    else:
        lines.append(f"FAIL — {len(active_findings)} uncleared finding(s) must be resolved before export:")
        lines.append("")
        for f in active_findings:
            lines.append(
                f"- **[{f['kind']} · {f.get('context_hint', 'unknown')} · `{f.get('finding_id', '')}`]** {f['message']}"
            )
    if cleared_findings:
        lines += ["", "### Adjudicated Clearances (Internal Record Only)", ""]
        for cf in cleared_findings:
            cl = cf.get("clearance") or {}
            co = f" / co-signed by {cl['reviewer_2']} at {cl['reviewed_2_at']}" if cl.get("reviewer_2") else ""
            lines.append(
                f"- `{cf['finding_id']}` ({cf['rule_id']} · {cf['where']}): cleared by "
                f"**{cl.get('reviewer_1')}** at {cl.get('reviewed_1_at')}{co} — _{cl.get('reason')}_"
            )

    lines += ["", "## 4. Public Sources Included in Export", ""]
    if not kept_docs:
        lines.append("_None (notice-only export)._")
    else:
        for d in kept_docs:
            lines.append(f"- `{d['filename']}` ({d.get('num_pages') or 0} pages)")

    return "\n".join(lines) + "\n"
