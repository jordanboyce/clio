"""The gate: what may be published, decided once for the preview and the export.

Every addition to an export reads its sources from ``_survey``'s
``documents``, which already leaves out held sources and sources with a
stricter label, and refuses a collection that holds anything local only.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from services.collection_bundle import describe_model
from services.static_export.common import (
    DEFAULT_PASSAGES_PER_FILE, DESTINATION, StaticExportError, _supported, browser_model,
)


def _open(db_path: Path) -> sqlite3.Connection:
    """Read only, and one transaction: every query sees the same collection."""
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN")
    return conn


def _index_info(conn: sqlite3.Connection) -> Dict[str, Any]:
    try:
        rows = conn.execute("SELECT key, value FROM index_info").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {k: json.loads(v) for k, v in rows}


def _local_only_message(collection: Dict[str, Any]) -> str:
    from services import data_controls

    why = data_controls.local_only_summary(collection["id"])
    name = data_controls.label_of(why.get("classification")) or "local only"
    if why.get("documents"):
        n = why["documents"]
        return (f"This collection holds {n} source{'' if n == 1 else 's'} marked {name}, which keeps "
                f"{'it' if n == 1 else 'them'} on this server, so the collection cannot be exported for a "
                f"website. Move what is cleared for release to a collection of its own and export that.")
    return (f"This collection is marked {name}, which keeps it on this server, so it cannot be exported "
            f"for a website.")


def _survey(collection_id: str) -> Dict[str, Any]:
    """Everything the preview and the export both decide from.

    Returns the open connection too; the caller closes it.
    """
    from services import data_controls, governance
    from services.collection_service import collection_service
    from services.static_export import disclosure as disclosure_mod
    from services.static_export.spill_check import scan_disclosure

    collection = collection_service.get_collection(collection_id)
    if not collection:
        raise StaticExportError(f"Collection '{collection_id}' not found", "not_found")
    indexes_dir = collection_service.get_indexes_path(collection_id)
    db_path = indexes_dir / "metadata.db"
    if not db_path.exists():
        raise StaticExportError("This collection has nothing indexed to export yet.", "empty")

    blockers: List[Dict[str, str]] = []
    col_marking = data_controls.collection_classification(collection)
    col_local_only = data_controls.is_local_only(col_marking)
    col_policy = data_controls.export_policy_of(col_marking)
    local_hold = data_controls.holds_a_local_hold(collection_id) or (indexes_dir / "reindex-local-only").exists()

    sensitivity = governance.collection_sensitivity(collection)
    not_public_blocker = None
    if sensitivity != "public":
        not_public_blocker = {"code": "not_public", "message": (
            f"This collection is labelled {sensitivity.capitalize()}. Only a collection labelled Public can be "
            "exported for a website: once it is cleared for release, set its sensitivity to Public in the "
            "collection's settings.")}

    notice = disclosure_mod.load(collection_id)
    notice_approved = disclosure_mod.is_approved_and_current(notice)

    conn = _open(db_path)
    try:
        docs = [dict(r) for r in conn.execute("SELECT * FROM documents ORDER BY filename, document_id")]
        # Quarantined/held documents (independent of classification) stay out.
        from services.content_policy import HIDDEN_STATUSES
        held = [d for d in docs if (d.get("policy_status") or "clear") in HIDDEN_STATUSES]
        held_ids = {d["document_id"] for d in held}

        # Evaluate each remaining document against collection & document classification policies.
        controlled_docs: List[Dict[str, Any]] = []
        controlled_denied: List[Dict[str, Any]] = []
        controlled_notice: List[Dict[str, Any]] = []
        controlled_silent: List[Dict[str, Any]] = []
        for d in docs:
            if d["document_id"] in held_ids:
                continue
            eff = data_controls.effective_classification(collection, d.get("classification"))
            if data_controls.is_local_only(eff):
                pol = data_controls.export_policy_of(eff) or data_controls.DEFAULT_EXPORT_POLICY
                entry = {**d, "effective_classification": eff, "export_policy": pol}
                controlled_docs.append(entry)
                if pol == "deny_collection":
                    controlled_denied.append(entry)
                elif pol == "collection_notice":
                    controlled_notice.append(entry)
                else:
                    controlled_silent.append(entry)

        controlled_ids = {d["document_id"] for d in controlled_docs}

        # Fail closed when a local-only hold/reindex is active or any marking forbids collection export.
        if local_hold or (col_local_only and col_policy == "deny_collection") or controlled_denied:
            blockers.append({"code": "local_only", "message": _local_only_message(collection)})
        elif (col_local_only and col_policy == "collection_notice") or controlled_notice:
            if not notice_approved:
                labels = sorted({
                    data_controls.label_of(m) or "local only"
                    for m in ([col_marking] if col_local_only else [])
                    + [d["effective_classification"] for d in controlled_notice]
                    if m
                })
                names = ", ".join(labels) or "local only"
                if col_local_only:
                    lead = f"This collection is marked {names}, which keeps it on this server, so it cannot be exported for a website"
                else:
                    n = len(controlled_notice)
                    lead = (f"This collection holds {n} source{'' if n == 1 else 's'} marked {names}, "
                            f"which keeps {'it' if n == 1 else 'them'} on this server, so the collection cannot be exported for a website")
                blockers.append({
                    "code": "local_only",
                    "message": (
                        f"{lead} without an approved collection-level disclosure notice. Write and approve one "
                        "below to share a cleared high-level summary while withholding controlled sources, or "
                        "move cleared sources to a collection of their own."
                    ),
                })

        if not_public_blocker:
            blockers.append(not_public_blocker)

        # Spill-check any authored disclosure notice against withheld filenames and deny terms.
        withheld_filenames = [d.get("filename") or "" for d in controlled_docs]
        notice_findings = scan_disclosure(notice, withheld_filenames=withheld_filenames) if notice else []
        if notice_approved and notice_findings:
            blockers.append({
                "code": "spill_check",
                "message": f"Approved disclosure notice failed the spill check: {notice_findings[0]['message']}",
            })

        # Public sources that may actually be exported (never any local-only source).
        not_public = [d for d in docs if d["document_id"] not in (held_ids | controlled_ids)
                      and d.get("sensitivity") in governance.SENSITIVITY_LEVELS
                      and d["sensitivity"] != "public"]
        left_out = held_ids | controlled_ids | {d["document_id"] for d in not_public}
        kept = [] if col_local_only else [d for d in docs if d["document_id"] not in left_out]

        info = _index_info(conn)
        model = describe_model(info, kept)
        browser = (browser_model(model["model"])
                   if kept and model["provider"] == "local" and model["recorded"] else None)
        # No browser build: the site searches by keyword instead of refusing.
        keywords_reason = None
        if kept:
            if not model["recorded"]:
                keywords_reason = (
                    "This collection was indexed before Clio recorded its embedding model, so a website cannot "
                    "embed queries the same way: it will search by keyword. To search by meaning, re-index it, "
                    "then export.")
            elif browser is None:
                where = "" if model["provider"] == "local" else f" ({model['provider']})"
                keywords_reason = (
                    f"This collection was embedded with {model['model'] or 'an unknown model'}{where}, which has no "
                    f"browser build Clio has checked, so the website will search by keyword. To search by meaning "
                    f"there, clone or re-index the collection with {_supported()} and export that.")

        marks = ",".join("?" * len(kept))
        ids = [d["document_id"] for d in kept]
        passages, text_bytes = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(text AS BLOB))), 0) FROM chunks "
            f"WHERE document_id IN ({marks})", ids).fetchone() if ids else (0, 0)

        disclosure_ready = bool(notice_approved and not notice_findings)
        notice_only = bool(disclosure_ready and not passages)
        if not passages and not notice_only and not any(
            b["code"] in ("local_only", "not_public", "spill_check") for b in blockers
        ):
            blockers.append({"code": "empty", "message": "No passages are left to export."})
    except Exception:
        conn.close()
        raise

    return {
        "collection": collection, "indexes_dir": indexes_dir, "conn": conn,
        "blockers": blockers, "sensitivity": sensitivity,
        "documents": kept, "held": len(held), "not_public": len(not_public),
        "controlled_documents": controlled_docs,
        "controlled_excluded": len(controlled_docs),
        "controlled_notice_required": bool((col_local_only and col_policy == "collection_notice") or controlled_notice),
        "controlled_markings": sorted({
            data_controls.label_of(m) or "local only"
            for m in ([col_marking] if col_local_only else [])
            + [d["effective_classification"] for d in controlled_docs]
            if m
        }),
        "disclosure": notice,
        "disclosure_ready": disclosure_ready,
        "disclosure_findings": notice_findings,
        "notice_only": notice_only,
        "info": info, "model": model, "browser": browser, "keywords_reason": keywords_reason,
        "passages": int(passages), "text_bytes": int(text_bytes),
    }


def _scan_survey_passages(
    collection_id: str,
    survey: Dict[str, Any],
    *,
    check_pii: bool = False,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Run the exact passage + title + disclosure spill/PII scan used at export
    time, and partition findings through recorded clearances."""
    from services.static_export import adjudication
    from services.static_export.spill_check import scan_export_content

    kept = survey["documents"]
    titles = _pkg()._library_titles(collection_id, [d["document_id"] for d in kept]) if kept else {}
    withheld_names = [d.get("filename") or "" for d in (survey.get("controlled_documents") or [])]
    approved_notice = survey["disclosure"] if survey.get("disclosure_ready") else None

    passages: List[Dict[str, Any]] = []
    if kept:
        marks = ",".join("?" * len(kept))
        rows = survey["conn"].execute(
            f"SELECT c.chunk_id, c.document_id, c.page_number, c.text FROM chunks c "
            f"JOIN documents d ON d.document_id = c.document_id WHERE c.document_id IN ({marks}) "
            f"ORDER BY d.filename, c.document_id, c.page_number, c.chunk_index, c.chunk_id",
            [d["document_id"] for d in kept],
        ).fetchall()
        passages = [
            {"id": r["chunk_id"], "document_id": r["document_id"], "page": r["page_number"], "text": r["text"]}
            for r in rows
        ]

    raw_findings = scan_export_content(
        passages,
        [{"document_id": d["document_id"], "filename": d["filename"],
          "title": titles.get(d["document_id"]) or ""} for d in kept],
        disclosure=approved_notice,
        withheld_filenames=withheld_names,
        check_pii=check_pii,
    )
    return adjudication.filter_cleared(collection_id, raw_findings)


def preview(
    collection_id: str,
    passages_per_file: int = DEFAULT_PASSAGES_PER_FILE,
    *,
    check_pii: bool = False,
) -> Dict[str, Any]:
    """What a static export would hold, and what stands in its way."""
    from services.static_export import additions

    survey = _survey(collection_id)
    active_spill: List[Dict[str, Any]] = []
    cleared_spill: List[Dict[str, Any]] = []
    try:
        # Run the full passage + disclosure spill/PII check in preview so
        # --check reports every finding the real export would raise.
        active_spill, cleared_spill = _scan_survey_passages(collection_id, survey, check_pii=check_pii)
        if active_spill and not any(b["code"] == "spill_check" for b in survey["blockers"]):
            first = active_spill[0]
            survey["blockers"].append({
                "code": "spill_check",
                "message": (
                    f"Export blocked by spill scanner ({len(active_spill)} uncleared finding"
                    f"{'' if len(active_spill) == 1 else 's'}): {first['message']} "
                    f"[{first['finding_id']}, context: {first.get('context_hint', 'unknown')}]"
                ),
            })

        # Preview uses the same readiness gate as the download: a recorded
        # browser model alone does not mean all passages have vectors.
        if survey["browser"] and not survey["blockers"]:
            import faiss
            from services.indexer_manager import indexer_manager

            try:
                cached = indexer_manager._indexers.get(collection_id)
                if cached is not None:
                    cached.vector_store.save()
                index = faiss.read_index(str(survey["indexes_dir"] / "faiss.index"))
                if not isinstance(index, faiss.IndexIDMap2):
                    raise ValueError("The index uses an older layout; open the collection in Clio first.")
                dimension = int(survey["info"].get("dimension") or 0)
                if dimension and index.d != dimension:
                    raise ValueError("The recorded model does not match the index dimension. Re-index the collection.")
                present = set(map(int, faiss.vector_to_array(index.id_map)))
                kept_ids = {d["document_id"] for d in survey["documents"]}
                missing = sum(1 for row in survey["conn"].execute("SELECT id, document_id FROM chunks")
                              if row[1] in kept_ids and row[0] not in present)
                if missing:
                    raise ValueError(f"{missing} passages have no vector yet. Open the collection in Clio so it can finish embedding, then export.")
            except Exception as exc:
                survey["blockers"].append({"code": "vectors", "message": str(exc)})
        # Each addition's size, worked out while the collection is open.
        extras = additions.offers(collection_id, survey)
    finally:
        survey["conn"].close()
    semantic = survey["browser"] is not None
    dimension = int(survey["info"].get("dimension") or 0) if semantic else 0
    passages = survey["passages"]
    settings_ = _pkg().address_settings(collection_id)
    repositories = _pkg()._repositories(collection_id)
    linked = sum(1 for d in survey["documents"] if _pkg().document_link(d, settings_["files_base_url"], repositories))
    from services.static_export import disclosure as disclosure_mod

    notice = survey.get("disclosure")
    return {
        "name": survey["collection"].get("name"),
        "ready": not survey["blockers"],
        "blockers": survey["blockers"],
        "sensitivity": survey["sensitivity"],
        "documents": len(survey["documents"]),
        "passages": passages,
        "held_excluded": survey["held"],
        "not_public_excluded": survey["not_public"],
        "controlled_excluded": survey["controlled_excluded"],
        "controlled_notice_required": survey["controlled_notice_required"],
        "controlled_markings": survey["controlled_markings"],
        "notice_only": survey["notice_only"],
        "disclosure": {
            "present": bool(notice),
            "approved": survey["disclosure_ready"],
            "title": (notice or {}).get("title") or "",
            "approved_by": (notice or {}).get("approved_by"),
            "approved_at": (notice or {}).get("approved_at"),
            "spill_findings": survey["disclosure_findings"],
            "review_mode": disclosure_mod.review_mode(),
            "two_person_enforced": disclosure_mod.two_person_review_enforced(),
        },
        "spill_findings": active_spill,
        "cleared_findings": cleared_spill,
        "cleared_findings_count": len(cleared_spill),
        "embedding": survey["model"],
        "browser_model": (survey["browser"] or {}).get("model"),
        # "meaning", or "keywords" when the model has no browser build (why in keywords_reason).
        "search": "meaning" if semantic else "keywords",
        "keywords_reason": survey["keywords_reason"],
        # Where results link: how many sources carry a web address.
        "addresses": {"with_address": linked, "total": len(survey["documents"]),
                      "files_base_url": settings_["files_base_url"]},
        # One byte per dimension per passage; the text plus about 90 bytes of
        # JSON around each passage.
        "vectors_bytes": passages * dimension,
        "passages_bytes": survey["text_bytes"] + passages * 90,
        "passage_files": max(1, -(-passages // max(1, passages_per_file))),
        # A ready-to-serve site with the model and its runtime (site=True).
        "site": _pkg()._site_offer(survey["browser"]),
        # What else the export can carry (include=...): each with whether it
        # can be made here, why not, and its size in bytes.
        "additions": extras,
    }


def _pkg():
    """The package, for functions a caller (a test) may have replaced there."""
    from services import static_export

    return static_export
