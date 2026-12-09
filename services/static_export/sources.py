"""What the manifest says about each source: its entry, its readable title."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from services.static_export.common import _title

logger = logging.getLogger(__name__)


def _library_titles(collection_id: str, document_ids: List[str]) -> Dict[str, str]:
    """Titles the Library holds for these sources, where it is sure of them:
    one marked "needs checking" is left out, and the file name is shown."""
    from services.collection_service import collection_service
    from services.research import library
    from services.research.store import ResearchStore

    if not document_ids:
        return {}
    try:
        # Titles are optional read-only metadata. Do not initialize research
        # tables or leave connections keeping this collection locked on Windows.
        from services.static_export.gate import _open
        conn = _open(collection_service.get_indexes_path(collection_id) / "metadata.db")
        try:
            papers = {}
            for start in range(0, len(document_ids), 500):
                batch = document_ids[start:start + 500]
                marks = ",".join("?" for _ in batch)
                for row in conn.execute(f"SELECT * FROM research_papers WHERE document_id IN ({marks})", batch):
                    papers[row["document_id"]] = ResearchStore._paper_row(row)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 - a nicer title, never a reason to fail
        logger.info(f"Static export: no Library titles for {collection_id}: {e}")
        return {}
    titles = {}
    for doc_id, paper in (papers or {}).items():
        title = str((paper or {}).get("title") or "").strip()
        if title and "title" not in library.needs_checking(paper):
            titles[doc_id] = title
    return titles


def _source_format(doc: Dict[str, Any]) -> Optional[str]:
    """Short lowercase format label (pdf, md, txt, url, note, docx, xlsx, audio...)."""
    fmt = str(doc.get("source_format") or "").strip().lower()
    if fmt:
        return fmt
    stype = str(doc.get("source_type") or "").strip().lower()
    if stype == "url":
        return "web"
    if stype == "text":
        return "note"
    name = str(doc.get("filename") or "")
    dot = name.rfind(".")
    if 0 < dot < len(name) - 1 and len(name) - dot <= 8:
        ext = name[dot + 1:].lower()
        if ext.isalnum():
            return ext
    return None


def _source_folder(doc: Dict[str, Any]) -> Optional[str]:
    """Folder path relative to the collection root, stripped of the file name."""
    raw = str(doc.get("tree_path") or "").strip("/")
    name = str(doc.get("filename") or "")
    if raw:
        parts = [p for p in raw.split("/") if p]
        if len(parts) > 1 and name and parts[-1] == name:
            parts.pop()
        if parts and (not name or parts != [name]):
            return " / ".join(parts)
    if "/" in name:
        parts = [p for p in name.rsplit("/", 1)[0].split("/") if p]
        if parts:
            return " / ".join(parts)
    return None


def _document_entry(doc: Dict[str, Any], passages: int, link: Optional[Dict[str, Any]],
                    title: Optional[str] = None) -> Dict[str, Any]:
    entry = {"id": doc["document_id"], "name": doc["filename"], "title": title or _title(doc["filename"]),
             "pages": doc.get("num_pages"), "passages": passages}
    fmt = _source_format(doc)
    if fmt:
        entry["format"] = fmt
    folder = _source_folder(doc)
    if folder:
        entry["folder"] = folder
    if link:
        entry["link"] = link
    return entry
