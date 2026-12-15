"""Connections and dependents of a collection's sources.

Clio already records how a collection's pieces depend on one another:
explicit links between notes (``services/research/doclinks.py``), citations
between papers (``services/research/graph.py``), owner-recorded replacements
(``services/supersede.py``), and collection objects that cite sources (tasks,
skills, coverage questions and saved answers).

This module reads those facts together—deterministically, with no model calls
and with hidden/quarantined sources kept out—so one helper can serve:

* the **Replaced by** dialog and ``GET /api/documents/{id}/connections``;
* the **Updates** feed (``GET /api/documents/changes`` and MCP ``list_changes``);
* MCP ``get_document_metadata`` (so an agent reading one source sees what
  replaces it, cites it, links to it, or is governed by it).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from services import governance
from services.sqlite_utils import sqlite_connect

logger = logging.getLogger(__name__)

MAX_AFFECTED_ITEMS = 10
_CHUNK_LOOKUP_BATCH = 400


def _short_title(doc: Optional[dict], paper: Optional[dict] = None) -> Optional[str]:
    if paper and paper.get("title"):
        return paper["title"]
    return (doc or {}).get("filename")


def _safe_research_state(indexer) -> Tuple[Any, Dict[str, dict], List[dict]]:
    """Return ``(store, papers_by_id, references)`` or empty fallbacks when the
    Library tables are not initialized for this collection."""
    try:
        from services.research.library import research_store

        store = research_store(indexer)
        refs = store.list_references(kind="reference")
        return store, {}, refs
    except Exception:  # noqa: BLE001 - Library tables are optional
        logger.debug("Research store unavailable while reading connections", exc_info=True)
        return None, {}, []


def _saved_answer_doc_map(collection_id: str, metadata_store) -> List[Tuple[dict, Set[str]]]:
    """Return ``[(answer_row, {document_id, ...}), ...]`` for saved answers
    whose cited passages can be resolved in ``metadata_store``."""
    try:
        from services.static_export import answers as static_answers

        rows = static_answers._load(collection_id)
    except Exception:  # noqa: BLE001 - saved answers are optional
        logger.debug("Could not load saved answers for %s", collection_id, exc_info=True)
        return []
    if not rows or metadata_store is None:
        return []

    chunk_ids: List[str] = []
    seen: Set[str] = set()
    for row in rows:
        for cid in row.get("citations") or []:
            text = str(cid or "").strip()
            if text and text not in seen:
                seen.add(text)
                chunk_ids.append(text)

    chunk_to_doc: Dict[str, str] = {}
    if chunk_ids:
        try:
            with sqlite_connect(metadata_store.db_path) as conn:
                for start in range(0, len(chunk_ids), _CHUNK_LOOKUP_BATCH):
                    batch = chunk_ids[start:start + _CHUNK_LOOKUP_BATCH]
                    marks = ",".join("?" for _ in batch)
                    for cid, did in conn.execute(
                        f"SELECT chunk_id, document_id FROM chunks WHERE chunk_id IN ({marks})",
                        batch,
                    ).fetchall():
                        chunk_to_doc[cid] = did
        except Exception:  # noqa: BLE001
            logger.debug("Could not resolve saved-answer passages for %s", collection_id, exc_info=True)
            return []

    out: List[Tuple[dict, Set[str]]] = []
    for row in rows:
        docs = {chunk_to_doc[c] for c in (row.get("citations") or []) if c in chunk_to_doc}
        out.append((row, docs))
    return out


def _safe_metadata_lists(metadata_store) -> Tuple[List[dict], List[dict], List[dict]]:
    """Return ``(tasks, skills, coverage_questions)`` with safe empty defaults."""
    if metadata_store is None:
        return [], [], []
    tasks: List[dict] = []
    skills: List[dict] = []
    questions: List[dict] = []
    try:
        tasks = metadata_store.list_tasks()
    except Exception:  # noqa: BLE001
        logger.debug("Could not read tasks", exc_info=True)
    try:
        skills = metadata_store.list_skills()
    except Exception:  # noqa: BLE001
        logger.debug("Could not read skills", exc_info=True)
    try:
        questions = metadata_store.list_coverage_questions()
    except Exception:  # noqa: BLE001
        logger.debug("Could not read coverage questions", exc_info=True)
    return tasks, skills, questions


def _citation_neighbors(
    document_id: str,
    references: List[dict],
    by_id: Dict[str, dict],
    papers: Dict[str, dict],
) -> Tuple[List[dict], List[dict]]:
    """Internal citations to and from ``document_id`` among visible sources."""
    cites_seen: Set[str] = set()
    cited_by_seen: Set[str] = set()
    cites: List[dict] = []
    cited_by: List[dict] = []

    for ref in references:
        src = ref.get("document_id")
        dst = ref.get("matched_document_id")
        if not src or not dst or src == dst:
            continue
        if src == document_id and dst in by_id and dst not in cites_seen:
            cites_seen.add(dst)
            cites.append({
                "document_id": dst,
                "filename": by_id[dst].get("filename"),
                "title": _short_title(by_id[dst], papers.get(dst)),
                "reason": ref.get("match_reason") or "",
            })
        elif dst == document_id and src in by_id and src not in cited_by_seen:
            cited_by_seen.add(src)
            cited_by.append({
                "document_id": src,
                "filename": by_id[src].get("filename"),
                "title": _short_title(by_id[src], papers.get(src)),
                "reason": ref.get("match_reason") or "",
            })

    cites.sort(key=lambda r: (r["title"] or r["filename"] or "").casefold())
    cited_by.sort(key=lambda r: (r["title"] or r["filename"] or "").casefold())
    return cites, cited_by


def document_connections(
    collection_id: str,
    indexer,
    document_id: str,
) -> Optional[Dict[str, Any]]:
    """Every recorded connection and dependent of one visible source.

    Returns ``None`` when ``document_id`` is absent or hidden (quarantined).
    Hidden targets never appear in any returned list.
    """
    visible_docs = [d for d in indexer.list_documents() if not governance.is_hidden(d)]
    by_id = {d["document_id"]: d for d in visible_docs}
    doc = by_id.get(document_id)
    if doc is None:
        return None
    visible_ids = set(by_id)

    store, _, references = _safe_research_state(indexer)
    read_by_library = False
    properties: Dict[str, Any] = {}
    links_to: List[dict] = []
    linked_from: List[dict] = []
    papers: Dict[str, dict] = {}

    if store is not None:
        try:
            from services.research import doclinks

            raw_links = doclinks.links_of(store, document_id, visible_docs, visible_ids)
            record = store.get_papers([document_id]).get(document_id) or {}
            read_by_library = bool(record.get("analyzed_at"))
            properties = record.get("properties") or {}

            def brief(row: dict) -> dict:
                return {
                    "says": row["says"],
                    "kind": row["kind"],
                    "as_written": row["target"],
                    "document_id": row["document_id"],
                    "title": row["title"],
                    "filename": row["filename"],
                    "missing_file": row["missing_file"],
                }

            links_to = [brief(r) for r in raw_links["links_to"]]
            linked_from = [brief(r) for r in raw_links["linked_from"]]

            ref_ids = {
                r.get("document_id") for r in references if r.get("matched_document_id") == document_id
            } | {
                r.get("matched_document_id") for r in references if r.get("document_id") == document_id
            }
            ref_ids = {rid for rid in ref_ids if rid in visible_ids}
            if ref_ids:
                papers = store.get_papers(ref_ids)
        except Exception:  # noqa: BLE001
            logger.debug("Could not read Library links for %s", document_id, exc_info=True)

    cites, cited_by = _citation_neighbors(document_id, references, by_id, papers)

    replaced_by: Optional[dict] = None
    target_id = doc.get("superseded_by")
    if target_id and target_id in by_id:
        replaced_by = {
            "document_id": target_id,
            "filename": by_id[target_id].get("filename"),
            "note": doc.get("superseded_note"),
            "at": doc.get("superseded_at"),
        }

    replaces = [
        {
            "document_id": other["document_id"],
            "filename": other.get("filename"),
            "note": other.get("superseded_note"),
            "at": other.get("superseded_at"),
        }
        for other in visible_docs
        if other.get("superseded_by") == document_id
    ]
    replaces.sort(key=lambda r: (r["filename"] or "").casefold())

    metadata_store = getattr(getattr(indexer, "vector_store", None), "metadata_store", None)
    all_tasks, all_skills, all_questions = _safe_metadata_lists(metadata_store)

    tasks = [
        {"id": t["id"], "name": t["name"]}
        for t in all_tasks
        if any((c or {}).get("document_id") == document_id for c in (t.get("documents") or []))
    ]
    skills = [
        {"id": s["id"], "name": s["name"]}
        for s in all_skills
        if any((c or {}).get("document_id") == document_id for c in (s.get("documents") or []))
    ]
    coverage_questions = [
        {"id": q["id"], "question": q["question"]}
        for q in all_questions
        if any((c or {}).get("document_id") == document_id for c in (q.get("expected_documents") or []))
    ]

    saved_answers = [
        {"id": row["id"], "question": row["question"], "approved": bool(row.get("approved_at"))}
        for row, cited_docs in _saved_answer_doc_map(collection_id, metadata_store)
        if document_id in cited_docs
    ]

    dependent_sources = (
        {r["document_id"] for r in linked_from if r.get("document_id")}
        | {r["document_id"] for r in cited_by if r.get("document_id")}
    )
    total_dependents = (
        len(dependent_sources)
        + len(tasks)
        + len(skills)
        + len(saved_answers)
        + len(coverage_questions)
    )

    return {
        "document_id": document_id,
        "filename": doc.get("filename"),
        "read_by_library": read_by_library,
        "properties": properties,
        "links_to": links_to,
        "linked_from": linked_from,
        "cites": cites,
        "cited_by": cited_by,
        "replaced_by": replaced_by,
        "replaces": replaces,
        "tasks": tasks,
        "skills": skills,
        "saved_answers": saved_answers,
        "coverage_questions": coverage_questions,
        "summary": {
            "linked_from": len(linked_from),
            "cited_by": len(cited_by),
            "replaces": len(replaces),
            "tasks": len(tasks),
            "skills": len(skills),
            "saved_answers": len(saved_answers),
            "coverage_questions": len(coverage_questions),
            "total_dependents": total_dependents,
        },
    }


# ── Change-event impact ────────────────────────────────────────────────────

def _path_keys(path_text: str) -> Set[str]:
    """Candidate normalized keys for matching a relative sync path against
    stored document filenames (including folder-flattened ``a_b.md`` names)."""
    raw = (path_text or "").strip().replace("\\", "/").lstrip("./")
    if not raw:
        return set()
    low = raw.casefold()
    keys = {low, low.replace("/", "_")}
    base = Path(raw).name.casefold()
    if base:
        keys.add(base)
    return keys


def _index_visible_docs(visible_docs: Sequence[dict]) -> Dict[str, Set[str]]:
    """Map normalized filename / flattened path / source-path keys to doc ids."""
    index: Dict[str, Set[str]] = {}
    for doc in visible_docs:
        did = doc["document_id"]
        fn = (doc.get("filename") or "").strip()
        if fn:
            for key in _path_keys(fn):
                index.setdefault(key, set()).add(did)
        sp = (doc.get("source_path") or "").strip()
        if sp:
            for key in _path_keys(sp):
                index.setdefault(key, set()).add(did)
    return index


def _match_paths_to_doc_ids(paths: Iterable[str], doc_index: Dict[str, Set[str]]) -> Set[str]:
    matched: Set[str] = set()
    for path in paths or ():
        raw = (path or "").strip().replace("\\", "/").lstrip("./")
        if not raw:
            continue
        low = raw.casefold()
        flat = low.replace("/", "_")
        if low in doc_index:
            matched.update(doc_index[low])
            continue
        if flat in doc_index:
            matched.update(doc_index[flat])
            continue
        base = Path(raw).name.casefold()
        if base in doc_index and len(doc_index[base]) == 1:
            matched.update(doc_index[base])
    return matched


def attach_change_impact(
    collection_id: str,
    indexer,
    events: Sequence[dict],
) -> List[dict]:
    """Return shallow copies of change events with deterministic ``affects``
    (and ``document_ids`` for visible added/changed sources) attached.

    Reads each collection table at most once across the whole event batch.
    Events with no dependents leave ``affects`` unset so ordinary feeds stay
    compact.
    """
    if not events:
        return []

    visible_docs = [d for d in indexer.list_documents() if not governance.is_hidden(d)]
    by_id = {d["document_id"]: d for d in visible_docs}
    visible_ids = set(by_id)
    doc_index = _index_visible_docs(visible_docs)

    # Inbound links by target document_id and by missing target filename key.
    inbound_links: Dict[str, Set[str]] = {}
    missing_links: Dict[str, Set[str]] = {}
    inbound_citations: Dict[str, Set[str]] = {}

    store, _, references = _safe_research_state(indexer)
    if store is not None:
        try:
            from services.research import doclinks

            for link in doclinks.written_links(store.list_links(), visible_ids):
                src = link.get("document_id")
                if src not in visible_ids:
                    continue
                target = link.get("matched_document_id")
                if target and target in visible_ids and target != src:
                    inbound_links.setdefault(target, set()).add(src)
                elif not target and link.get("missing_file"):
                    for key in _path_keys(link.get("target") or ""):
                        missing_links.setdefault(key, set()).add(src)
        except Exception:  # noqa: BLE001
            logger.debug("Could not read links for change impact", exc_info=True)

        for ref in references:
            src = ref.get("document_id")
            dst = ref.get("matched_document_id")
            if src in visible_ids and dst in visible_ids and src != dst:
                inbound_citations.setdefault(dst, set()).add(src)

    metadata_store = getattr(getattr(indexer, "vector_store", None), "metadata_store", None)
    all_tasks, all_skills, all_questions = _safe_metadata_lists(metadata_store)
    answer_docs = _saved_answer_doc_map(collection_id, metadata_store)

    def _matches_citation_list(items: Sequence[dict], target_ids: Set[str], target_keys: Set[str]) -> bool:
        for item in items or ():
            if not isinstance(item, dict):
                continue
            if item.get("document_id") in target_ids:
                return True
            fn = item.get("filename") or ""
            if fn and (_path_keys(fn) & target_keys):
                return True
        return False

    out: List[dict] = []
    for event in events:
        copy = dict(event)
        touched_paths = list(event.get("changed") or []) + list(event.get("removed") or [])
        changed_ids = _match_paths_to_doc_ids(event.get("changed") or [], doc_index)
        added_ids = _match_paths_to_doc_ids(event.get("added") or [], doc_index)
        removed_ids = _match_paths_to_doc_ids(event.get("removed") or [], doc_index)
        target_ids = changed_ids | removed_ids
        target_keys: Set[str] = set()
        for path in touched_paths:
            target_keys.update(_path_keys(path))

        active_doc_ids = sorted(added_ids | changed_ids)
        if active_doc_ids:
            copy["document_ids"] = active_doc_ids[:MAX_AFFECTED_ITEMS * 5]

        if not touched_paths:
            out.append(copy)
            continue

        linked_from_ids: Set[str] = set()
        cited_by_ids: Set[str] = set()
        for did in target_ids:
            linked_from_ids.update(inbound_links.get(did, ()))
            cited_by_ids.update(inbound_citations.get(did, ()))
        for key in target_keys:
            linked_from_ids.update(missing_links.get(key, ()))
        # Exclude the changed sources themselves so self-references do not read as external impact.
        linked_from_ids -= target_ids
        cited_by_ids -= target_ids

        aff_tasks = [
            {"id": t["id"], "name": t["name"]}
            for t in all_tasks
            if _matches_citation_list(t.get("documents") or [], target_ids, target_keys)
        ]
        aff_skills = [
            {"id": s["id"], "name": s["name"]}
            for s in all_skills
            if _matches_citation_list(s.get("documents") or [], target_ids, target_keys)
        ]
        aff_questions = [
            {"id": q["id"], "question": q["question"]}
            for q in all_questions
            if _matches_citation_list(q.get("expected_documents") or [], target_ids, target_keys)
        ]
        aff_answers = [
            {"id": row["id"], "question": row["question"], "approved": bool(row.get("approved_at"))}
            for row, docs in answer_docs
            if docs & target_ids
        ]

        distinct_sources = linked_from_ids | cited_by_ids
        total = (
            len(distinct_sources)
            + len(aff_tasks)
            + len(aff_skills)
            + len(aff_answers)
            + len(aff_questions)
        )
        if total > 0:
            def _source_entries(ids: Set[str]) -> List[dict]:
                rows = [
                    {"document_id": did, "filename": by_id[did].get("filename")}
                    for did in ids if did in by_id
                ]
                rows.sort(key=lambda r: (r["filename"] or "").casefold())
                return rows[:MAX_AFFECTED_ITEMS]

            copy["affects"] = {
                "linked_from": _source_entries(linked_from_ids),
                "linked_from_count": len(linked_from_ids),
                "cited_by": _source_entries(cited_by_ids),
                "cited_by_count": len(cited_by_ids),
                "tasks": aff_tasks[:MAX_AFFECTED_ITEMS],
                "tasks_count": len(aff_tasks),
                "skills": aff_skills[:MAX_AFFECTED_ITEMS],
                "skills_count": len(aff_skills),
                "saved_answers": aff_answers[:MAX_AFFECTED_ITEMS],
                "saved_answers_count": len(aff_answers),
                "coverage_questions": aff_questions[:MAX_AFFECTED_ITEMS],
                "coverage_questions_count": len(aff_questions),
                "total": total,
            }
        out.append(copy)
    return out
