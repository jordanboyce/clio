"""Section-aligned cross-revision diff engine for regulatory and engineering documents.

Clean-room boundary: lives under ``adapters/regulatory_nrc/`` and reads generic
``document_revisions`` and ``citation_spans`` rows from Clio Core's
``TraceabilityStore``. Produces deterministic, auditable section diffs and
quantitative/surveillance-interval deltas without calling an LLM.
"""

from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.traceability_store import normalize_classification_tier

# Match engineering quantities with units (e.g. "31 days", "24 hr", "7.94E-04/d", "1.09e-3")
_QTY_WITH_UNIT = re.compile(
    r"(?<![A-Za-z0-9._-])"
    r"(\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"\s*"
    r"(days?|hours?|hrs?|hr|minutes?|mins?|min|months?|years?|yrs?|seconds?|sec|s|"
    r"psig|psi|gpm|mw|kw|kv|vac|vdc|hz|rpm|%|/hr|/h|/d|/yr|per\s+(?:demand|hour|year|day))?"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

# Normalize section paths so "Section 3.8.1" and "3.8.1" align cleanly.
_SECTION_PREFIX = re.compile(r"^(?:section|sec\.?|chapter|ch\.?|table|tbl\.?|sr|lco)\s+", re.IGNORECASE)
_WS = re.compile(r"\s+")


def _norm_section_key(section_path: Optional[str], page_number: int, ordinal: int) -> Tuple[str, str]:
    raw = _WS.sub(" ", str(section_path or "")).strip()
    if raw:
        key = _SECTION_PREFIX.sub("", raw).strip().lower()
        return key or raw.lower(), raw
    return f"page:{page_number}#{ordinal}", f"Page {page_number}"


def _extract_quantities(text: str) -> List[Tuple[str, str, str]]:
    """Return list of (raw_display, numeric_str, norm_unit) tuples in appearance order."""
    out: List[Tuple[str, str, str]] = []
    for match in _QTY_WITH_UNIT.finditer(text or ""):
        num_raw = match.group(1)
        unit_raw = (match.group(2) or "").strip()
        # Skip bare integers without units unless they look like scientific notation or decimals,
        # so section numbers like "3" or "1" don't create noisy deltas.
        if not unit_raw and "." not in num_raw and "e" not in num_raw.lower():
            continue
        norm_unit = _WS.sub(" ", unit_raw.lower())
        if norm_unit in {"hrs", "hour", "hours"}:
            norm_unit = "hr"
        elif norm_unit in {"day", "days"}:
            norm_unit = "days"
        elif norm_unit in {"mins", "minute", "minutes"}:
            norm_unit = "min"
        elif norm_unit in {"months", "month"}:
            norm_unit = "months"
        elif norm_unit in {"years", "year", "yrs"}:
            norm_unit = "yr"
        display = f"{num_raw} {unit_raw}".strip() if unit_raw else num_raw
        out.append((display, num_raw.replace(",", ""), norm_unit))
    return out


def extract_numeric_deltas(from_text: str, to_text: str) -> List[Dict[str, Any]]:
    """Extract concise quantitative/interval changes between two aligned passages."""
    old_qtys = _extract_quantities(from_text)
    new_qtys = _extract_quantities(to_text)
    if not old_qtys or not new_qtys:
        return []

    old_by_unit: Dict[str, List[Tuple[str, str]]] = {}
    for disp, num, unit in old_qtys:
        old_by_unit.setdefault(unit, []).append((disp, num))
    new_by_unit: Dict[str, List[Tuple[str, str]]] = {}
    for disp, num, unit in new_qtys:
        new_by_unit.setdefault(unit, []).append((disp, num))

    deltas: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str]] = set()
    for unit, old_vals in old_by_unit.items():
        new_vals = new_by_unit.get(unit)
        if not new_vals:
            continue
        old_nums = [n for _, n in old_vals]
        new_nums = [n for _, n in new_vals]
        # Pair values at corresponding positions that actually changed.
        removed = [(d, n) for d, n in old_vals if n not in new_nums]
        added = [(d, n) for d, n in new_vals if n not in old_nums]
        for (o_disp, o_num), (n_disp, n_num) in zip(removed, added):
            pair = (o_disp, n_disp)
            if pair in seen or o_num == n_num:
                continue
            seen.add(pair)
            delta_entry: Dict[str, Any] = {
                "from": o_disp,
                "to": n_disp,
                "unit": unit or None,
                "summary": f"{o_disp} -> {n_disp}",
            }
            try:
                o_f = float(o_num)
                n_f = float(n_num)
                if o_f != 0:
                    delta_entry["ratio"] = round(n_f / o_f, 4)
            except ValueError:
                pass
            deltas.append(delta_entry)
    return deltas


def _group_spans_by_section(spans: Sequence[Dict[str, Any]]) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    order: List[str] = []
    grouped: Dict[str, Dict[str, Any]] = {}
    for idx, sp in enumerate(spans):
        page = int(sp.get("page_number") or 1)
        key, label = _norm_section_key(sp.get("section_path"), page, idx)
        if key not in grouped:
            order.append(key)
            grouped[key] = {
                "section_key": key,
                "section_path": label,
                "citation_ids": [],
                "pages": [],
                "excerpts": [],
            }
        entry = grouped[key]
        if sp.get("citation_id"):
            entry["citation_ids"].append(sp["citation_id"])
        if page not in entry["pages"]:
            entry["pages"].append(page)
        text = str(sp.get("excerpt_text") or "").strip()
        if text:
            entry["excerpts"].append(text)
    for entry in grouped.values():
        entry["text"] = "\n".join(entry["excerpts"]).strip()
    return order, grouped


def _compact_diff_lines(from_text: str, to_text: str, *, max_lines: int = 24) -> List[str]:
    a_lines = [ln.strip() for ln in from_text.splitlines() if ln.strip()]
    b_lines = [ln.strip() for ln in to_text.splitlines() if ln.strip()]
    diff = list(difflib.unified_diff(a_lines, b_lines, n=1, lineterm=""))
    # Strip the standard --- / +++ / @@ headers for concise display
    body = [ln for ln in diff if not ln.startswith(("---", "+++", "@@"))]
    return body[:max_lines]


def _revision_header(rev: Dict[str, Any], doc_info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "document_id": rev["document_id"],
        "filename": (doc_info or {}).get("filename") or rev.get("filename") or rev["document_id"],
        "doc_family_id": rev.get("doc_family_id"),
        "doc_type": rev.get("doc_type"),
        "revision_label": rev.get("revision_label") or "Rev 1",
        "revision_ordinal": rev.get("revision_ordinal"),
        "effective_date": rev.get("effective_date"),
        "is_active": bool(rev.get("is_active", True)),
        "classification_tier": rev.get("classification_tier") or "PUBLIC",
        "content_sha256": rev.get("content_sha256"),
    }


def diff_document_revisions(
    metadata_store,
    from_doc_id: str,
    to_doc_id: str,
    *,
    classification_ceiling: str = "SAFEGUARDS",
    include_unchanged: bool = False,
) -> Dict[str, Any]:
    """Compare two indexed document revisions section-by-section with numeric deltas."""
    trace = metadata_store.traceability
    _, max_rank = normalize_classification_tier(classification_ceiling)

    from_rev = trace.get_document_revision(from_doc_id)
    to_rev = trace.get_document_revision(to_doc_id)
    if not from_rev:
        raise KeyError(f"Source revision document {from_doc_id!r} not found")
    if not to_rev:
        raise KeyError(f"Target revision document {to_doc_id!r} not found")

    for rev in (from_rev, to_rev):
        if int(rev.get("classification_rank") or 0) > max_rank:
            raise PermissionError(
                f"Document {rev['document_id']} exceeds classification ceiling {classification_ceiling}"
            )

    from_doc = metadata_store.get_document_info(from_doc_id)
    to_doc = metadata_store.get_document_info(to_doc_id)

    from_spans = trace.list_spans_for_document(from_doc_id)
    to_spans = trace.list_spans_for_document(to_doc_id)

    from_order, from_map = _group_spans_by_section(from_spans)
    to_order, to_map = _group_spans_by_section(to_spans)

    all_keys: List[str] = []
    for k in from_order + to_order:
        if k not in all_keys:
            all_keys.append(k)

    sections: List[Dict[str, Any]] = []
    all_numeric_deltas: List[Dict[str, Any]] = []
    counts = {"added": 0, "removed": 0, "modified": 0, "unchanged": 0}

    for key in all_keys:
        f_sec = from_map.get(key)
        t_sec = to_map.get(key)
        if f_sec and not t_sec:
            counts["removed"] += 1
            sections.append({
                "section_path": f_sec["section_path"],
                "change_type": "removed",
                "from_citation_id": f_sec["citation_ids"][0] if f_sec["citation_ids"] else None,
                "to_citation_id": None,
                "from_pages": f_sec["pages"],
                "to_pages": [],
                "from_excerpt": f_sec["text"][:500],
                "to_excerpt": "",
                "numeric_deltas": [],
                "diff_lines": [f"- {ln}" for ln in f_sec["text"].splitlines()[:8] if ln.strip()],
            })
        elif t_sec and not f_sec:
            counts["added"] += 1
            sections.append({
                "section_path": t_sec["section_path"],
                "change_type": "added",
                "from_citation_id": None,
                "to_citation_id": t_sec["citation_ids"][0] if t_sec["citation_ids"] else None,
                "from_pages": [],
                "to_pages": t_sec["pages"],
                "from_excerpt": "",
                "to_excerpt": t_sec["text"][:500],
                "numeric_deltas": [],
                "diff_lines": [f"+ {ln}" for ln in t_sec["text"].splitlines()[:8] if ln.strip()],
            })
        else:
            assert f_sec and t_sec
            norm_a = _WS.sub(" ", f_sec["text"]).strip()
            norm_b = _WS.sub(" ", t_sec["text"]).strip()
            if norm_a == norm_b:
                counts["unchanged"] += 1
                if include_unchanged:
                    sections.append({
                        "section_path": t_sec["section_path"] or f_sec["section_path"],
                        "change_type": "unchanged",
                        "from_citation_id": f_sec["citation_ids"][0] if f_sec["citation_ids"] else None,
                        "to_citation_id": t_sec["citation_ids"][0] if t_sec["citation_ids"] else None,
                        "from_pages": f_sec["pages"],
                        "to_pages": t_sec["pages"],
                        "from_excerpt": f_sec["text"][:300],
                        "to_excerpt": t_sec["text"][:300],
                        "numeric_deltas": [],
                        "diff_lines": [],
                    })
                continue

            counts["modified"] += 1
            deltas = extract_numeric_deltas(f_sec["text"], t_sec["text"])
            sec_label = t_sec["section_path"] or f_sec["section_path"]
            for d in deltas:
                all_numeric_deltas.append({"section_path": sec_label, **d})
            sections.append({
                "section_path": sec_label,
                "change_type": "modified",
                "from_citation_id": f_sec["citation_ids"][0] if f_sec["citation_ids"] else None,
                "to_citation_id": t_sec["citation_ids"][0] if t_sec["citation_ids"] else None,
                "from_pages": f_sec["pages"],
                "to_pages": t_sec["pages"],
                "from_excerpt": f_sec["text"][:500],
                "to_excerpt": t_sec["text"][:500],
                "numeric_deltas": deltas,
                "diff_lines": _compact_diff_lines(f_sec["text"], t_sec["text"]),
            })

    return {
        "from_revision": _revision_header(from_rev, from_doc),
        "to_revision": _revision_header(to_rev, to_doc),
        "summary": {
            **counts,
            "total_changes": counts["added"] + counts["removed"] + counts["modified"],
            "numeric_delta_count": len(all_numeric_deltas),
        },
        "numeric_deltas": all_numeric_deltas,
        "sections": sections,
    }


def _match_revision(revs: Sequence[Dict[str, Any]], label_or_id: str) -> Optional[Dict[str, Any]]:
    needle = label_or_id.strip().lower()
    for rev in revs:
        if rev["document_id"].lower() == needle:
            return rev
        if str(rev.get("revision_label") or "").strip().lower() == needle:
            return rev
    # Match bare number "12" against "Rev 12"
    digits = re.sub(r"[^0-9]", "", needle)
    if digits:
        for rev in revs:
            if str(rev.get("revision_ordinal") or "") == digits:
                return rev
    return None


def diff_family_revisions(
    metadata_store,
    doc_family_id: str,
    *,
    from_rev: Optional[str] = None,
    to_rev: Optional[str] = None,
    classification_ceiling: str = "SAFEGUARDS",
    include_unchanged: bool = False,
) -> Dict[str, Any]:
    """Compare two revisions belonging to the same ``doc_family_id``."""
    revs = metadata_store.traceability.list_family_revisions(doc_family_id)
    if len(revs) < 2:
        raise ValueError(
            f"Document family {doc_family_id!r} has {len(revs)} revision(s); at least 2 are required to compare."
        )
    # list_family_revisions returns newest first (ordinal DESC)
    target = _match_revision(revs, to_rev) if to_rev else revs[0]
    source = _match_revision(revs, from_rev) if from_rev else revs[1]
    if not source:
        raise KeyError(f"Revision {from_rev!r} not found in family {doc_family_id!r}")
    if not target:
        raise KeyError(f"Revision {to_rev!r} not found in family {doc_family_id!r}")
    return diff_document_revisions(
        metadata_store,
        source["document_id"],
        target["document_id"],
        classification_ceiling=classification_ceiling,
        include_unchanged=include_unchanged,
    )
