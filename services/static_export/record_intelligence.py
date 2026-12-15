"""Phase 2 intelligence builders for ``clio-static-record/1`` exports.

All functions in this module are pure-Python (+ NumPy / stdlib ``re``),
zero-network, and strictly deterministic (no wall-clock timestamps, canonical
sorting, content-addressed IDs). They operate exclusively on already-gated
exported works and passages, except ``extract_facts_and_events(...,
fact_only_sources=...)`` which extracts privacy-stripped milestone dates into
``events.json`` while quarantining source traceability in the returned
``internal_dossier_notes`` list.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
from collections import Counter, defaultdict
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np

from services.csv_safety import safe_cell

# ── Shared deterministic helpers ─────────────────────────────────────────────


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _work_id(work: Dict[str, Any]) -> str:
    return str(work.get("id") or work.get("work_id") or "").strip()


def _passage_id(passage: Dict[str, Any]) -> str:
    return str(passage.get("id") or passage.get("passage_id") or "").strip()


def _passage_work_id(passage: Dict[str, Any]) -> str:
    return str(passage.get("work_id") or passage.get("document_id") or "").strip()


def _passage_page(passage: Dict[str, Any]) -> Optional[int]:
    for key in ("page_start", "page", "page_number"):
        val = passage.get(key)
        if val is not None and val != "":
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
    return None


def _slug(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-")
    return cleaned or "item"


def _norm_ws(text: str) -> str:
    return " ".join(str(text or "").split())


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _norm_report_key(report_num: str) -> str:
    # Normalize "INL/RPT-22-70543" and "INL-RPT-22-70543" to the same key.
    s = re.sub(r"[\s/]+", "-", (report_num or "").strip().upper())
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s


def _norm_doi(doi: str) -> str:
    s = (doi or "").strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^doi:\s*", "", s, flags=re.IGNORECASE)
    return s.rstrip(".,;:)]}>\"'").lower()


def _extract_osti_ids(text: str) -> List[str]:
    out: List[str] = []
    for m in _OSTI_URL_RE.finditer(text or ""):
        out.append(m.group(1))
    for m in _OSTI_TEXT_RE.finditer(text or ""):
        out.append(m.group(1))
    return out


def _parse_issued_date(issued: Any) -> Tuple[Optional[str], Optional[str]]:
    """Convert CSL ``issued`` or ISO date string into ``(iso_date, precision)``."""
    if not issued:
        return None, None
    if isinstance(issued, str):
        s = issued.strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
            return s, "day"
        if re.match(r"^\d{4}-\d{2}$", s):
            return s, "month"
        if re.match(r"^\d{4}$", s):
            return s, "year"
        return None, None
    if isinstance(issued, dict):
        parts_list = issued.get("date-parts")
        if isinstance(parts_list, list) and parts_list and isinstance(parts_list[0], (list, tuple)):
            parts = parts_list[0]
            try:
                if len(parts) >= 3 and parts[0] and parts[1] and parts[2]:
                    return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}", "day"
                if len(parts) >= 2 and parts[0] and parts[1]:
                    return f"{int(parts[0]):04d}-{int(parts[1]):02d}", "month"
                if len(parts) >= 1 and parts[0]:
                    return f"{int(parts[0]):04d}", "year"
            except (TypeError, ValueError):
                return None, None
    return None, None


def _split_sentences(text: str) -> List[str]:
    """Deterministic sentence splitter preserving abbreviations like ``Rev. 0`` and ``U.S.``."""
    flat = _norm_ws(text)
    if not flat:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])", flat)
    return [p.strip() for p in parts if p.strip()]


# ── 1. Citations ─────────────────────────────────────────────────────────────

_REPORT_NUM_RE = re.compile(
    r"\b(?:"
    r"INL[-/](?:RPT|EXT|CON|MIS|LTD|JOU|PRC|TDP)[-/]\d{2}[-/]\d{4,6}"
    r"|NUREG(?:/[A-Z]{2,4})?-\d{3,5}"
    r"|DOE/(?:NE|ID|EE|SC|EM|FE|OE|EERE|OSTI)[-/][A-Z0-9]+(?:[-/][A-Z0-9]+){0,3}"
    r"|DOE-[A-Z]{2,6}-\d{2,6}(?:-[A-Z0-9]+)?"
    r"|ORNL/(?:TM|SPR|LTR|CR)-\d{4}/\d+"
    r"|PNNL-\d{4,6}"
    r"|ANL(?:/[A-Z0-9]+)?-\d{2,6}(?:[-/]\d+)?"
    r"|SAND\d{4}-\d{4,6}[A-Z]?"
    r"|EPRI[- ]\d{6,10}"
    r")\b",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
_OSTI_URL_RE = re.compile(r"osti\.gov/(?:biblio|servlets/purl)/(\d{5,9})\b", re.IGNORECASE)
_OSTI_TEXT_RE = re.compile(r"\bOSTI(?:\s+ID)?[:#\s]+(\d{5,9})\b", re.IGNORECASE)


def build_citations(
    works: Sequence[Dict[str, Any]],
    passages: Sequence[Dict[str, Any]],
    research_refs: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Resolve internal and external citations from ``research_refs`` and passages.

    Strictly scoped to exported ``works`` and ``passages``; excluded sources or
    unresolved internal document IDs are never emitted.
    """
    exported_ids: Set[str] = set()
    by_report: Dict[str, str] = {}
    by_doi: Dict[str, str] = {}
    by_osti: Dict[str, str] = {}
    by_doc_id: Dict[str, str] = {}
    by_title: Dict[str, str] = {}
    work_self_keys: Dict[str, Dict[str, Set[str]]] = defaultdict(
        lambda: {"report": set(), "doi": set(), "osti": set()}
    )

    for w in works:
        wid = _work_id(w)
        if not wid:
            continue
        exported_ids.add(wid)

        for cand_num in (wid, w.get("number"), (w.get("custom") or {}).get("report_number")):
            if cand_num and _REPORT_NUM_RE.search(str(cand_num)):
                nk = _norm_report_key(str(cand_num))
                by_report.setdefault(nk, wid)
                work_self_keys[wid]["report"].add(nk)

        if w.get("DOI"):
            ndoi = _norm_doi(str(w["DOI"]))
            if ndoi:
                by_doi.setdefault(ndoi, wid)
                work_self_keys[wid]["doi"].add(ndoi)

        osti_vals: List[str] = []
        if w.get("OSTI"):
            m_o = re.search(r"(\d{5,9})", str(w["OSTI"]))
            if m_o:
                osti_vals.append(m_o.group(1))
        if w.get("URL"):
            osti_vals.extend(_extract_osti_ids(str(w["URL"])))
        for oid in osti_vals:
            by_osti.setdefault(oid, wid)
            work_self_keys[wid]["osti"].add(oid)

        for key in ("document_id", "canonical_document_id", "canonical_rendition_id"):
            val = w.get(key)
            if val:
                by_doc_id.setdefault(str(val), wid)
        for key in ("document_ids", "rendition_document_ids"):
            vals = w.get(key)
            if isinstance(vals, (list, tuple, set)):
                for val in vals:
                    if val:
                        by_doc_id.setdefault(str(val), wid)

        title = str(w.get("title") or "").strip()
        ntitle = _norm_title(title)
        if len(ntitle) >= 16 and len(ntitle.split()) >= 3:
            by_title.setdefault(ntitle, wid)

    # Map document_id -> work_id from exported passages and index passages by (work_id, page).
    passages_by_work_page: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
    passages_by_work: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    exported_passages: List[Dict[str, Any]] = []
    for p in passages:
        wid = _passage_work_id(p)
        pid = _passage_id(p)
        if not wid or not pid or wid not in exported_ids:
            continue
        exported_passages.append(p)
        passages_by_work[wid].append(p)
        if p.get("document_id"):
            by_doc_id.setdefault(str(p["document_id"]), wid)
        page = _passage_page(p)
        if page is not None:
            passages_by_work_page[(wid, page)].append(p)

    # Precompile title regexes for exact exported-title matching in text.
    title_patterns: List[Tuple[str, str, re.Pattern[str]]] = []
    for w in works:
        wid = _work_id(w)
        title = _norm_ws(str(w.get("title") or ""))
        ntitle = _norm_title(title)
        if wid and len(ntitle) >= 16 and len(ntitle.split()) >= 3:
            # Match title words separated by flexible whitespace/punctuation.
            tokens = [re.escape(tok) for tok in ntitle.split()]
            pat = re.compile(r"\b" + r"[\s\-:]+".join(tokens) + r"\b", re.IGNORECASE)
            title_patterns.append((wid, title, pat))
    title_patterns.sort(key=lambda item: (-len(item[1]), item[0]))

    # Edge accumulator keyed by (source_work_id, target_work_id, external_key).
    edges_acc: Dict[Tuple[str, Optional[str], str], Dict[str, Any]] = {}
    _PRIORITY = {
        "matched_document": 0,
        "doi": 1,
        "report_number": 2,
        "osti": 3,
        "title": 4,
        "research_ref": 5,
    }

    def _record_edge(
        source_wid: str,
        target_wid: Optional[str],
        target_ext: Optional[Dict[str, Any]],
        resolved_via: str,
        evidence_pids: Iterable[str],
        ordinal: Optional[int] = None,
        occurrences: int = 1,
    ) -> None:
        if source_wid not in exported_ids:
            return
        if target_wid is not None:
            if target_wid not in exported_ids or target_wid == source_wid:
                return
            ext_key = ""
            target_ext = None
        else:
            if not target_ext:
                return
            ext_key = _canonical_json(target_ext)

        key = (source_wid, target_wid, ext_key)
        entry = edges_acc.get(key)
        if entry is None:
            entry = {
                "source_work_id": source_wid,
                "target_work_id": target_wid,
                "target_external": target_ext,
                "resolved_via": resolved_via,
                "count": 0,
                "reference_ordinal": ordinal,
                "evidence_passage_ids": set(),
            }
            edges_acc[key] = entry
        else:
            if _PRIORITY.get(resolved_via, 99) < _PRIORITY.get(entry["resolved_via"], 99):
                entry["resolved_via"] = resolved_via
            if ordinal is not None and (
                entry["reference_ordinal"] is None or ordinal < entry["reference_ordinal"]
            ):
                entry["reference_ordinal"] = ordinal

        pids = [pid for pid in evidence_pids if pid]
        for pid in pids:
            entry["evidence_passage_ids"].add(pid)
        entry["count"] += max(1, occurrences)

    def _find_ref_evidence(source_wid: str, ref: Dict[str, Any], needles: Sequence[str]) -> List[str]:
        direct = ref.get("evidence_passage_id") or ref.get("passage_id")
        if direct:
            return [str(direct)]
        page_num = ref.get("page_number")
        candidates: List[Dict[str, Any]] = []
        if page_num is not None:
            try:
                candidates = list(passages_by_work_page.get((source_wid, int(page_num)), []))
            except (TypeError, ValueError):
                candidates = []
        if not candidates:
            candidates = [
                p for p in passages_by_work.get(source_wid, [])
                if p.get("block_type") == "references"
            ] or passages_by_work.get(source_wid, [])

        lowered_needles = [n.lower() for n in needles if n and len(n) >= 4]
        matched: List[str] = []
        for p in candidates:
            ptext = str(p.get("text") or "").lower()
            if any(n in ptext for n in lowered_needles):
                matched.append(_passage_id(p))
        if matched:
            return matched
        # Fallback: first passage on the cited reference page if page matched.
        if page_num is not None and candidates:
            return [_passage_id(candidates[0])]
        return []

    # Step A: Resolve rows from research_references.
    for ref in research_refs or []:
        if not isinstance(ref, dict):
            continue
        source_wid = str(ref.get("source_work_id") or "").strip()
        if not source_wid and ref.get("document_id"):
            source_wid = by_doc_id.get(str(ref["document_id"]), "")
        if not source_wid or source_wid not in exported_ids:
            continue

        raw_text = str(ref.get("raw_text") or "")
        ref_doi = _norm_doi(str(ref.get("doi") or ""))
        if not ref_doi:
            m_doi = _DOI_RE.search(raw_text)
            if m_doi:
                ref_doi = _norm_doi(m_doi.group(1))
        ref_reports = [_norm_report_key(m.group(0)) for m in _REPORT_NUM_RE.finditer(raw_text)]
        ref_ostis = _extract_osti_ids(raw_text + " " + str(ref.get("url") or "") + " " + str(ref.get("resolved_url") or ""))
        ref_title = str(ref.get("title") or "").strip()
        ref_ordinal = ref.get("ordinal")
        try:
            ref_ordinal = int(ref_ordinal) if ref_ordinal is not None else None
        except (TypeError, ValueError):
            ref_ordinal = None

        needles = [ref_doi, ref_title[:48], *ref_reports, *ref_ostis]
        evidence = _find_ref_evidence(source_wid, ref, needles)

        target_wid: Optional[str] = None
        target_ext: Optional[Dict[str, Any]] = None
        resolved_via = "research_ref"

        matched_doc = ref.get("matched_document_id")
        if matched_doc and str(matched_doc) in by_doc_id:
            cand_wid = by_doc_id[str(matched_doc)]
            if cand_wid in exported_ids and cand_wid != source_wid:
                target_wid = cand_wid
                resolved_via = str(ref.get("match_reason") or "matched_document")

        if target_wid is None and ref_doi and ref_doi in by_doi:
            target_wid = by_doi[ref_doi]
            resolved_via = "doi"

        if target_wid is None:
            for rk in ref_reports:
                if rk in by_report and by_report[rk] != source_wid:
                    target_wid = by_report[rk]
                    resolved_via = "report_number"
                    break

        if target_wid is None:
            for oid in ref_ostis:
                if oid in by_osti and by_osti[oid] != source_wid:
                    target_wid = by_osti[oid]
                    resolved_via = "osti"
                    break

        if target_wid is None and ref_title:
            nt = _norm_title(ref_title)
            if nt in by_title and by_title[nt] != source_wid:
                target_wid = by_title[nt]
                resolved_via = "title"

        if target_wid is None:
            # Skip self-references by report number / DOI / OSTI.
            if ref_doi and ref_doi in work_self_keys[source_wid]["doi"]:
                continue
            if any(rk in work_self_keys[source_wid]["report"] for rk in ref_reports):
                continue
            if any(oid in work_self_keys[source_wid]["osti"] for oid in ref_ostis):
                continue

            if ref_doi:
                target_ext = {"kind": "doi", "identifier": ref_doi, "doi": ref_doi}
                if ref_title:
                    target_ext["title"] = ref_title
                resolved_via = "doi"
            elif ref_reports:
                target_ext = {
                    "kind": "report_number",
                    "identifier": ref_reports[0],
                    "report_number": ref_reports[0],
                }
                if ref_title:
                    target_ext["title"] = ref_title
                resolved_via = "report_number"
            elif ref_ostis:
                target_ext = {"kind": "osti", "identifier": ref_ostis[0], "osti": ref_ostis[0]}
                if ref_title:
                    target_ext["title"] = ref_title
                resolved_via = "osti"
            elif ref.get("url") or ref.get("resolved_url"):
                u = str(ref.get("resolved_url") or ref.get("url")).strip()
                target_ext = {"kind": "url", "identifier": u, "url": u}
                if ref_title:
                    target_ext["title"] = ref_title
                resolved_via = "url"

        if target_wid is not None or target_ext is not None:
            _record_edge(source_wid, target_wid, target_ext, resolved_via, evidence, ordinal=ref_ordinal)

    # Step B: Scan exported passages for inline & reference-section citations.
    for p in exported_passages:
        source_wid = _passage_work_id(p)
        pid = _passage_id(p)
        text = str(p.get("text") or "")
        if not text:
            continue

        # 1. Report numbers
        seen_reports_in_p: Set[str] = set()
        for m in _REPORT_NUM_RE.finditer(text):
            rk = _norm_report_key(m.group(0))
            if rk in seen_reports_in_p or rk in work_self_keys[source_wid]["report"]:
                continue
            seen_reports_in_p.add(rk)
            if rk in by_report:
                if by_report[rk] != source_wid:
                    _record_edge(source_wid, by_report[rk], None, "report_number", [pid])
            else:
                _record_edge(
                    source_wid,
                    None,
                    {"kind": "report_number", "identifier": rk, "report_number": rk},
                    "report_number",
                    [pid],
                )

        # 2. DOIs
        seen_dois_in_p: Set[str] = set()
        for m in _DOI_RE.finditer(text):
            ndoi = _norm_doi(m.group(1))
            if not ndoi or ndoi in seen_dois_in_p or ndoi in work_self_keys[source_wid]["doi"]:
                continue
            seen_dois_in_p.add(ndoi)
            if ndoi in by_doi:
                if by_doi[ndoi] != source_wid:
                    _record_edge(source_wid, by_doi[ndoi], None, "doi", [pid])
            else:
                _record_edge(
                    source_wid,
                    None,
                    {"kind": "doi", "identifier": ndoi, "doi": ndoi},
                    "doi",
                    [pid],
                )

        # 3. OSTI IDs
        seen_ostis_in_p: Set[str] = set()
        for oid in _extract_osti_ids(text):
            if oid in seen_ostis_in_p or oid in work_self_keys[source_wid]["osti"]:
                continue
            seen_ostis_in_p.add(oid)
            if oid in by_osti:
                if by_osti[oid] != source_wid:
                    _record_edge(source_wid, by_osti[oid], None, "osti", [pid])
            else:
                _record_edge(
                    source_wid,
                    None,
                    {"kind": "osti", "identifier": oid, "osti": oid},
                    "osti",
                    [pid],
                )

        # 4. Exact exported work titles
        for target_wid, _title, pat in title_patterns:
            if target_wid == source_wid:
                continue
            if pat.search(text):
                _record_edge(source_wid, target_wid, None, "title", [pid])

    edges: List[Dict[str, Any]] = []
    for (_src, _tgt, _ext_key), entry in sorted(
        edges_acc.items(),
        key=lambda kv: (kv[0][0], "" if kv[0][1] is None else "0" + kv[0][1], kv[0][2]),
    ):
        ev_ids = sorted(entry["evidence_passage_ids"])
        edges.append(
            {
                "source_work_id": entry["source_work_id"],
                "target_work_id": entry["target_work_id"],
                "target_external": entry["target_external"],
                "resolved_via": entry["resolved_via"],
                "count": max(entry["count"], len(ev_ids), 1),
                "reference_ordinal": entry["reference_ordinal"],
                "evidence_passage_ids": ev_ids,
            }
        )

    return {
        "schema": "clio-static-citations/1",
        "edges": edges,
    }


# ── 2. Entities & Glossary ───────────────────────────────────────────────────

_ACRONYM_STOPWORDS = frozenset({"of", "for", "and", "the", "in", "on", "to", "a", "an", "with", "by", "at", "from"})

_LONG_THEN_SHORT_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9&'\-]+(?:\s+[A-Za-z][A-Za-z0-9&'\-]+){1,9})\s*\(([A-Z][A-Z0-9&\-]{1,10})\)"
)
_SHORT_THEN_LONG_RE = re.compile(
    r"\b([A-Z][A-Z0-9&\-]{1,10})\s*\(([A-Za-z][A-Za-z0-9&'\-]+(?:\s+[A-Za-z][A-Za-z0-9&'\-]+){1,9})\)"
)

_ORG_TAIL_WORDS = frozenset(
    {
        "laboratory",
        "laboratories",
        "university",
        "institute",
        "commission",
        "department",
        "agency",
        "administration",
        "association",
        "corporation",
        "company",
        "authority",
        "council",
        "consortium",
        "center",
        "centre",
        "program",
        "office",
        "inc",
        "llc",
        "corp",
    }
)

_ORG_PHRASE_RE = re.compile(
    r"\b(?:(?:U\.S\.\s+)?(?:Department|Office)\s+of\s+[A-Z][A-Za-z]+(?:\s+(?:and\s+)?[A-Z][A-Za-z]+){0,3}"
    r"|[A-Z][A-Za-z&.\-]+(?:\s+(?:of|for|and)\s+|\s+){0,1}(?:[A-Z][A-Za-z&.\-]+\s+){0,4}"
    r"(?:National\s+Laboratory|Laboratory|Laboratories|University|Institute|Commission|Administration"
    r"|Association|Corporation|Authority|Council|Consortium|Center|Centre))\b"
)

_REGULATION_PATTERNS: List[Tuple[re.Pattern[str], Callable[[re.Match[str]], Tuple[str, List[str]]]]] = [
    # 10 CFR 50.59, 10 CFR Part 50, 10 CFR 50 Appendix B, 15 CFR 774
    (
        re.compile(
            r"\b(\d{1,2})\s*CFR\s*(?:Part\s*)?(\d+(?:\.\d+)?(?:\s+Appendix\s+[A-Z])?)\b",
            re.IGNORECASE,
        ),
        lambda m: (
            f"{m.group(1)} CFR {_norm_ws(m.group(2))}",
            [m.group(2).strip()] if "." in m.group(2) else [],
        ),
    ),
    # NUREG-XXXX / NUREG/CR-XXXX / NUREG/BR-XXXX
    (
        re.compile(r"\b(NUREG(?:/[A-Z]{2,4})?-\d{3,5})\b", re.IGNORECASE),
        lambda m: (m.group(1).upper(), []),
    ),
    # ASME standards / organization codes
    (
        re.compile(
            r"\b(ASME(?:\s+(?:BPVC|Section\s+[IVX]+|NQA-\d+|QME-\d+|OM(?:-\d+)?|[A-Z]\d+(?:\.\d+)*))?)\b"
        ),
        lambda m: (_norm_ws(m.group(1)), []),
    ),
    # IEEE standards
    (
        re.compile(r"\b(IEEE(?:\s+(?:Std\.?\s*)?\d+(?:[.-]\d+)*)?)\b"),
        lambda m: (_norm_ws(m.group(1)), []),
    ),
    # NEI guidelines (e.g. NEI 96-07, NEI 08-09)
    (
        re.compile(r"\b(NEI\s+\d{2}-\d{2})\b"),
        lambda m: (_norm_ws(m.group(1)), []),
    ),
    # NRC Regulatory Guides
    (
        re.compile(r"\b(?:Regulatory\s+Guide|RG)\s+(\d+\.\d+)\b", re.IGNORECASE),
        lambda m: (f"Regulatory Guide {m.group(1)}", [f"RG {m.group(1)}"]),
    ),
    # Export control ECCNs (2A290, 2A291, 2B290, 2E290, 0A001, 0E001)
    (
        re.compile(r"\b(2[A-E]29[01]|0[A-E]00[1-9]|0[A-E]9\d{2})\b"),
        lambda m: (m.group(1).upper(), []),
    ),
]

_GENERIC_ECCN_RE = re.compile(r"\b([0-9][A-E]\d{3})\b")
_ECCN_CONTEXT_RE = re.compile(r"\b(?:ECCN|export\s+control(?:led)?|EAR|CCL|controlled\s+by)\b", re.IGNORECASE)

_SYSTEM_COMPONENT_RE = re.compile(
    r"\b(?:"
    r"(?:Main\s+)?Control\s+Room"
    r"|Human[- ]System\s+Interface"
    r"|Instrumentation\s+and\s+Control"
    r"|Steam\s+Generator"
    r"|Feedwater\s+(?:Pump|System|Valve)"
    r"|Reactor\s+(?:Core|Vessel|Protection\s+System|Coolant\s+Pump|Coolant\s+System)"
    r"|Safety\s+(?:Injection\s+System|System|Valve)"
    r"|Cooling\s+(?:System|Tower|Water\s+System)"
    r"|Containment\s+(?:Building|Vessel|Structure)"
    r"|Turbine\s+(?:Generator|Control\s+System|Building)"
    r"|Heat\s+Exchanger"
    r"|Distributed\s+Control\s+System"
    r"|Programmable\s+Logic\s+Controller"
    r"|Light[- ]Water\s+Reactor"
    r"|Pressurized\s+Water\s+Reactor"
    r"|Boiling\s+Water\s+Reactor"
    r"|Small\s+Modular\s+Reactor"
    r"|Nuclear\s+Power\s+Plant"
    r")\b",
    re.IGNORECASE,
)

_METHOD_TECH_RE = re.compile(
    r"\b(?:"
    r"Digital\s+Twin"
    r"|Online\s+Monitoring"
    r"|Condition[- ]Based\s+Maintenance"
    r"|Predictive\s+Maintenance"
    r"|Preventive\s+Maintenance"
    r"|Human\s+Factors\s+Engineering"
    r"|Probabilistic\s+Risk\s+Assessment"
    r"|Failure\s+Mode\s+and\s+Effects\s+Analysis"
    r"|Fault\s+Tree\s+Analysis"
    r"|Machine\s+Learning"
    r"|Deep\s+Learning"
    r"|Artificial\s+Intelligence"
    r"|Natural\s+Language\s+Processing"
    r"|Reinforcement\s+Learning"
    r"|Anomaly\s+Detection"
    r"|Risk[- ]Informed\s+(?:Decision\s+Making|Asset\s+Management|Maintenance|Inservice\s+Inspection)"
    r"|Monte\s+Carlo(?:\s+Simulation)?"
    r"|Finite\s+Element\s+(?:Analysis|Modeling)"
    r"|Plant\s+Modernization"
    r"|Control\s+Room\s+Modernization"
    r"|Zero\s+Trust"
    r")\b",
    re.IGNORECASE,
)

_KIND_PREFIX = {
    "person": "per",
    "organization": "org",
    "system_component": "sys",
    "method_technology": "mth",
    "regulation": "reg",
}

_KNOWN_ORG_ACRONYMS = {
    "INL": "Idaho National Laboratory",
    "DOE": "U.S. Department of Energy",
    "NRC": "U.S. Nuclear Regulatory Commission",
    "EPRI": "Electric Power Research Institute",
    "ORNL": "Oak Ridge National Laboratory",
    "PNNL": "Pacific Northwest National Laboratory",
    "ANL": "Argonne National Laboratory",
    "SNL": "Sandia National Laboratories",
    "IAEA": "International Atomic Energy Agency",
    "NEI": "Nuclear Energy Institute",
    "NIST": "National Institute of Standards and Technology",
}


def _match_acronym_expansion(acronym: str, phrase: str) -> Optional[str]:
    """Return the trimmed suffix of ``phrase`` whose initials match ``acronym``, or None."""
    acr_clean = re.sub(r"[^A-Za-z0-9&]", "", acronym).upper()
    if len(acr_clean) < 2 or len(acr_clean) > 10:
        return None
    if not any(ch.isalpha() for ch in acr_clean):
        return None

    # Expand "&" -> "A" ("I&C" -> "Instrumentation and Control") or allow skipping "&".
    acr_letters = [ch for ch in acr_clean if ch.isalnum()]
    if len(acr_letters) < 2:
        return None

    raw_words = phrase.strip().split()
    if len(raw_words) < len(acr_letters):
        # Allow hyphenated words to supply multiple initials (e.g. "Human-System Interface" -> HSI).
        expanded_units = [u for w in raw_words for u in re.split(r"[-/]", w) if u]
        if len(expanded_units) < len(acr_letters):
            return None

    # Try every suffix of raw_words starting from the longest reasonable window down to shortest.
    max_words = min(len(raw_words), len(acr_letters) * 2 + 2)
    for start in range(len(raw_words) - max_words, len(raw_words)):
        window = raw_words[start:]
        if not window:
            continue
        if window[0].lower() in _ACRONYM_STOPWORDS:
            continue
        # Flatten hyphenated parts for initial matching.
        units: List[Tuple[str, bool]] = []
        for w in window:
            parts = [p for p in re.split(r"[-/]", w) if p]
            for idx, p in enumerate(parts):
                is_stop = (idx == 0 and len(parts) == 1 and p.lower() in _ACRONYM_STOPWORDS)
                units.append((p, is_stop))
        if len(units) < len(acr_letters):
            continue
        # First letter of acronym must match first unit's first character.
        if units[0][0][0].upper() != acr_letters[0]:
            continue
        # Greedy in-order match where non-stopword units cannot be skipped arbitrarily.
        ai = 0
        skipped_content = 0
        for u_text, is_stop in units:
            if ai < len(acr_letters) and u_text[0].upper() == acr_letters[ai]:
                ai += 1
            elif not is_stop:
                skipped_content += 1
        if ai == len(acr_letters) and skipped_content <= 1:
            candidate = " ".join(window).strip(" ,;:")
            # Avoid bogus expansions that are identical to the acronym or all-caps noise.
            if candidate.upper() != acronym.upper() and len(candidate) > len(acronym) + 2:
                return candidate
    return None


def _format_author_name(author: Any) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return ``(person_name, org_literal, affiliation)`` from a CSL author entry or string."""
    if isinstance(author, str):
        clean = _norm_ws(author)
        if not clean:
            return None, None, None
        if clean.startswith("{") and clean.endswith("}"):
            return None, clean[1:-1].strip() or None, None
        if "," in clean:
            family, _, given = clean.partition(",")
            name = _norm_ws(f"{given} {family}")
            return name or None, None, None
        return clean, None, None
    if isinstance(author, dict):
        aff = _norm_ws(str(author.get("affiliation") or "")) or None
        if author.get("literal"):
            return None, _norm_ws(str(author["literal"])) or None, aff
        given = _norm_ws(str(author.get("given") or ""))
        family = _norm_ws(str(author.get("family") or ""))
        suffix = _norm_ws(str(author.get("suffix") or ""))
        full = _norm_ws(f"{given} {family} {suffix}")
        return full or None, None, aff
    return None, None, None


def _title_case_canonical(text: str) -> str:
    words = _norm_ws(text).split()
    out = []
    for i, w in enumerate(words):
        if w.isupper() and len(w) >= 2:
            out.append(w)
        elif i > 0 and w.lower() in _ACRONYM_STOPWORDS:
            out.append(w.lower())
        elif "-" in w:
            out.append("-".join(p[:1].upper() + p[1:].lower() if not p.isupper() else p for p in w.split("-")))
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def build_entities_and_glossary(
    works: Sequence[Dict[str, Any]],
    passages: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Extract normalized typed entities and acronym glossary from exported works/passages."""
    exported_ids = {_work_id(w) for w in works if _work_id(w)}
    exported_passages = [
        p for p in passages
        if _passage_work_id(p) in exported_ids and _passage_id(p)
    ]
    # Deterministic passage order for selecting defining_passage_id.
    exported_passages.sort(key=lambda p: (_passage_work_id(p), _passage_page(p) or 0, _passage_id(p)))

    # ── Glossary extraction ──────────────────────────────────────────────────
    glossary_defs: Dict[str, Dict[str, Any]] = {}
    for p in exported_passages:
        pid = _passage_id(p)
        text = str(p.get("text") or "")
        if not text:
            continue
        # Pattern 1: Long Form (ACRONYM)
        for m in _LONG_THEN_SHORT_RE.finditer(text):
            phrase, acr = m.group(1), m.group(2)
            exp = _match_acronym_expansion(acr, phrase)
            if exp and acr not in glossary_defs:
                glossary_defs[acr] = {
                    "acronym": acr,
                    "expansion": exp,
                    "defining_passage_id": pid,
                }
        # Pattern 2: ACRONYM (Long Form)
        for m in _SHORT_THEN_LONG_RE.finditer(text):
            acr, phrase = m.group(1), m.group(2)
            exp = _match_acronym_expansion(acr, phrase)
            if exp and acr not in glossary_defs:
                glossary_defs[acr] = {
                    "acronym": acr,
                    "expansion": exp,
                    "defining_passage_id": pid,
                }

    # Count mentions for each glossary term across all exported passages.
    glossary_terms: List[Dict[str, Any]] = []
    for acr in sorted(glossary_defs):
        entry = glossary_defs[acr]
        exp = entry["expansion"]
        acr_pat = re.compile(r"\b" + re.escape(acr) + r"\b")
        exp_pat = re.compile(r"\b" + re.escape(exp) + r"\b", re.IGNORECASE)
        count = 0
        for p in exported_passages:
            txt = str(p.get("text") or "")
            hits = len(acr_pat.findall(txt))
            if hits == 0 and exp_pat.search(txt):
                hits = 1
            count += hits
        glossary_terms.append(
            {
                "acronym": acr,
                "expansion": exp,
                "defining_passage_id": entry["defining_passage_id"],
                "mention_count": count,
            }
        )
    glossary_terms.sort(key=lambda t: (t["acronym"], t["expansion"].lower()))

    # ── Typed entity accumulator ─────────────────────────────────────────────
    # Keyed by (kind, normalized_canonical_key)
    ent_store: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _add_entity(
        kind: str,
        canonical: str,
        *,
        work_id: Optional[str] = None,
        passage_id: Optional[str] = None,
        aliases: Iterable[str] = (),
    ) -> Tuple[str, str]:
        canon_clean = _norm_ws(canonical)
        norm_key = re.sub(r"\s+", " ", canon_clean.lower()).strip()
        key = (kind, norm_key)
        rec = ent_store.get(key)
        if rec is None:
            rec = {
                "kind": kind,
                "canonical": canon_clean,
                "aliases": set(),
                "work_ids": set(),
                "mention_passage_ids": set(),
            }
            ent_store[key] = rec
        else:
            # Prefer version with mixed/capital casing over all-lowercase.
            if rec["canonical"] == rec["canonical"].lower() and canon_clean != canon_clean.lower():
                rec["canonical"] = canon_clean
        for a in aliases:
            ac = _norm_ws(a)
            if ac and ac.lower() != rec["canonical"].lower():
                rec["aliases"].add(ac)
        if work_id and work_id in exported_ids:
            rec["work_ids"].add(work_id)
        if passage_id:
            rec["mention_passage_ids"].add(passage_id)
        return key

    # 1. Structured authors, affiliations, and publishers from works.
    known_people: List[Tuple[Tuple[str, str], str, re.Pattern[str]]] = []
    seen_person_keys: Set[Tuple[str, str]] = set()
    for w in works:
        wid = _work_id(w)
        if not wid:
            continue
        if w.get("publisher"):
            pub = _norm_ws(str(w["publisher"]))
            if pub:
                _add_entity("organization", pub, work_id=wid)
        for raw_auth in w.get("author") or []:
            person_name, org_literal, affiliation = _format_author_name(raw_auth)
            if person_name:
                pkey = _add_entity("person", person_name, work_id=wid)
                if pkey not in seen_person_keys:
                    seen_person_keys.add(pkey)
                    known_people.append(
                        (pkey, person_name, re.compile(r"\b" + re.escape(person_name) + r"\b", re.IGNORECASE))
                    )
            if org_literal:
                _add_entity("organization", org_literal, work_id=wid)
            if affiliation:
                _add_entity("organization", affiliation, work_id=wid)

    # Seed aliases from glossary terms when expansion maps to an org/system/method.
    acronym_to_ent_key: Dict[str, Tuple[str, str]] = {}
    for term in glossary_terms:
        acr = term["acronym"]
        exp = term["expansion"]
        exp_words = [w.lower().strip(".,;:") for w in exp.split()]
        if exp_words and exp_words[-1] in _ORG_TAIL_WORDS:
            ekey = _add_entity("organization", exp, aliases=[acr])
            acronym_to_ent_key[acr] = ekey
        elif _SYSTEM_COMPONENT_RE.fullmatch(exp):
            ekey = _add_entity("system_component", _title_case_canonical(exp), aliases=[acr])
            acronym_to_ent_key[acr] = ekey
        elif _METHOD_TECH_RE.fullmatch(exp):
            ekey = _add_entity("method_technology", _title_case_canonical(exp), aliases=[acr])
            acronym_to_ent_key[acr] = ekey

    # Also register known lab/agency acronym aliases when their canonical org exists or is seen.
    for acr, canon in _KNOWN_ORG_ACRONYMS.items():
        org_key = ("organization", canon.lower())
        if org_key in ent_store:
            ent_store[org_key]["aliases"].add(acr)
            acronym_to_ent_key.setdefault(acr, org_key)

    # 2. Scan passages for entities.
    cfr_shorthands: Dict[str, Tuple[str, str]] = {}  # "50.59" -> ("regulation", "10 cfr 50.59")

    for p in exported_passages:
        wid = _passage_work_id(p)
        pid = _passage_id(p)
        text = str(p.get("text") or "")
        if not text:
            continue

        # Known people mentioned in text
        for pkey, pname, pat in known_people:
            if pat.search(text):
                ent_store[pkey]["work_ids"].add(wid)
                ent_store[pkey]["mention_passage_ids"].add(pid)

        # Regulations
        for pat, norm_fn in _REGULATION_PATTERNS:
            for m in pat.finditer(text):
                canon, aliases = norm_fn(m)
                rkey = _add_entity("regulation", canon, work_id=wid, passage_id=pid, aliases=aliases)
                for a in aliases:
                    if re.match(r"^\d+\.\d+$", a):
                        cfr_shorthands.setdefault(a, rkey)

        if _ECCN_CONTEXT_RE.search(text):
            for m in _GENERIC_ECCN_RE.finditer(text):
                _add_entity("regulation", m.group(1).upper(), work_id=wid, passage_id=pid)

        # Organizations
        for m in _ORG_PHRASE_RE.finditer(text):
            org_name = _norm_ws(m.group(0)).strip(" ,;.")
            if len(org_name) >= 4 and len(org_name.split()) <= 7:
                okey = _add_entity("organization", org_name, work_id=wid, passage_id=pid)
                for acr, known_canon in _KNOWN_ORG_ACRONYMS.items():
                    if known_canon.lower() == org_name.lower():
                        ent_store[okey]["aliases"].add(acr)
                        acronym_to_ent_key.setdefault(acr, okey)

        for acr, canon in _KNOWN_ORG_ACRONYMS.items():
            if re.search(r"\b" + re.escape(acr) + r"\b", text):
                okey = _add_entity("organization", canon, work_id=wid, passage_id=pid, aliases=[acr])
                acronym_to_ent_key.setdefault(acr, okey)

        # System components
        for m in _SYSTEM_COMPONENT_RE.finditer(text):
            canon = _title_case_canonical(m.group(0))
            _add_entity("system_component", canon, work_id=wid, passage_id=pid)

        # Methods / technologies
        for m in _METHOD_TECH_RE.finditer(text):
            canon = _title_case_canonical(m.group(0))
            _add_entity("method_technology", canon, work_id=wid, passage_id=pid)

    # Second pass: link acronym aliases & CFR shorthands (e.g. "50.59" -> "10 CFR 50.59") to mentions.
    alias_patterns: List[Tuple[Tuple[str, str], re.Pattern[str]]] = []
    for acr, ekey in sorted(acronym_to_ent_key.items()):
        if ekey in ent_store:
            alias_patterns.append((ekey, re.compile(r"\b" + re.escape(acr) + r"\b")))
    for short_cfr, rkey in sorted(cfr_shorthands.items()):
        alias_patterns.append((rkey, re.compile(r"\b" + re.escape(short_cfr) + r"\b")))

    if alias_patterns:
        for p in exported_passages:
            wid = _passage_work_id(p)
            pid = _passage_id(p)
            text = str(p.get("text") or "")
            if not text:
                continue
            for ekey, pat in alias_patterns:
                if pat.search(text):
                    ent_store[ekey]["work_ids"].add(wid)
                    ent_store[ekey]["mention_passage_ids"].add(pid)

    # Also match canonical names of works-seeded orgs against passages so mentions are captured.
    for ekey, rec in ent_store.items():
        if rec["kind"] == "organization" and not rec["mention_passage_ids"]:
            pat = re.compile(r"\b" + re.escape(rec["canonical"]) + r"\b", re.IGNORECASE)
            for p in exported_passages:
                if pat.search(str(p.get("text") or "")):
                    rec["work_ids"].add(_passage_work_id(p))
                    rec["mention_passage_ids"].add(_passage_id(p))

    # Build deterministic entity IDs and sorted output.
    used_ids: Set[str] = set()
    entities_out: List[Dict[str, Any]] = []
    for (kind, norm_key), rec in sorted(
        ent_store.items(),
        key=lambda kv: (kv[0][0], kv[1]["canonical"].lower(), kv[0][1]),
    ):
        prefix = _KIND_PREFIX.get(kind, "ent")
        # Prefer short acronym slug when unambiguous and present (e.g., ent-org-inl) or normalized slug.
        base_slug = re.sub(r"[^a-z0-9]+", "", rec["canonical"].lower())[:24]
        if kind == "regulation":
            base_slug = re.sub(r"[^a-z0-9]+", "", rec["canonical"].lower())[:24]
        else:
            base_slug = _slug(rec["canonical"], max_len=28)
        cand_id = f"ent-{prefix}-{base_slug or 'item'}"
        if cand_id in used_ids:
            cand_id = f"{cand_id}-{_sha256_hex(f'{kind}|{norm_key}')[:6]}"
        used_ids.add(cand_id)

        entities_out.append(
            {
                "id": cand_id,
                "kind": kind,
                "canonical": rec["canonical"],
                "aliases": sorted(rec["aliases"], key=lambda s: (s.lower(), s)),
                "work_ids": sorted(rec["work_ids"]),
                "mention_passage_ids": sorted(rec["mention_passage_ids"]),
            }
        )

    entities_payload = {
        "schema": "clio-static-entities/1",
        "entities": entities_out,
    }
    glossary_payload = {
        "schema": "clio-static-glossary/1",
        "terms": glossary_terms,
    }
    return entities_payload, glossary_payload


# ── 3. Taxonomy Scoring ──────────────────────────────────────────────────────

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-/.][a-z0-9]+)*")
_BM25_STOP = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
        "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "was", "were",
        "will", "with",
    }
)


def _tokenize_bm25(text: str) -> List[str]:
    tokens: List[str] = []
    for raw in _TOKEN_RE.findall((text or "").lower()):
        if raw in _BM25_STOP or len(raw) < 2:
            continue
        tokens.append(raw)
        if "-" in raw or "/" in raw:
            for sub in re.split(r"[-/]", raw):
                if len(sub) >= 2 and sub not in _BM25_STOP:
                    tokens.append(sub)
    return tokens


def _normalize_taxonomy(taxonomy: Any) -> List[Dict[str, Any]]:
    """Normalize supported taxonomy shapes into flat ``[{topic_id, area_id, label, queries}]``."""
    topics: List[Dict[str, Any]] = []

    def _collect_queries(obj: Dict[str, Any], label: str) -> List[str]:
        qs: List[str] = []
        for field in ("queries", "searchQueries", "keywords", "terms"):
            val = obj.get(field)
            if isinstance(val, list):
                for item in val:
                    s = _norm_ws(str(item or ""))
                    if s and s not in qs:
                        qs.append(s)
            elif isinstance(val, str) and val.strip():
                s = _norm_ws(val)
                if s not in qs:
                    qs.append(s)
        if not qs and label:
            qs.append(label)
        if obj.get("description") and not obj.get("queries") and not obj.get("keywords"):
            desc = _norm_ws(str(obj["description"]))
            if desc and desc not in qs:
                qs.append(desc)
        return qs

    def _ingest_area(area: Dict[str, Any]) -> None:
        area_id = str(area.get("id") or area.get("slug") or area.get("area_id") or "").strip() or None
        area_label = _norm_ws(str(area.get("label") or area.get("title") or area.get("name") or area_id or ""))
        subtopics = area.get("topics") or area.get("subtopics") or area.get("focusAreas")
        if isinstance(subtopics, list) and subtopics:
            for sub in subtopics:
                if not isinstance(sub, dict):
                    continue
                raw_tid = str(sub.get("topic_id") or sub.get("id") or sub.get("slug") or "").strip()
                tlabel = _norm_ws(str(sub.get("label") or sub.get("title") or sub.get("name") or raw_tid))
                if not raw_tid:
                    raw_tid = _slug(tlabel)
                tid = raw_tid if ("/" in raw_tid or not area_id) else f"{area_id}/{raw_tid}"
                topics.append(
                    {
                        "topic_id": tid,
                        "area_id": area_id,
                        "label": tlabel,
                        "queries": _collect_queries(sub, tlabel),
                    }
                )
        elif area_id or area_label:
            tid = area_id or _slug(area_label)
            topics.append(
                {
                    "topic_id": tid,
                    "area_id": area_id,
                    "label": area_label,
                    "queries": _collect_queries(area, area_label),
                }
            )

    if isinstance(taxonomy, list):
        for item in taxonomy:
            if isinstance(item, dict):
                _ingest_area(item)
    elif isinstance(taxonomy, dict):
        if isinstance(taxonomy.get("areas"), list):
            for area in taxonomy["areas"]:
                if isinstance(area, dict):
                    _ingest_area(area)
        if isinstance(taxonomy.get("topics"), list):
            for t in taxonomy["topics"]:
                if not isinstance(t, dict):
                    continue
                tid = str(t.get("topic_id") or t.get("id") or t.get("slug") or "").strip()
                area_id = str(t.get("area_id") or "").strip() or (tid.split("/", 1)[0] if "/" in tid else None)
                tlabel = _norm_ws(str(t.get("label") or t.get("title") or t.get("name") or tid))
                if not tid:
                    tid = _slug(tlabel)
                topics.append(
                    {
                        "topic_id": tid,
                        "area_id": area_id,
                        "label": tlabel,
                        "queries": _collect_queries(t, tlabel),
                    }
                )

    # Deduplicate by topic_id preserving first definition, then sort deterministically.
    dedup: Dict[str, Dict[str, Any]] = {}
    for t in topics:
        dedup.setdefault(t["topic_id"], t)
    return [dedup[k] for k in sorted(dedup)]


def _embed_queries(query_embedder: Callable[..., Any], queries: List[str]) -> Optional[np.ndarray]:
    """Call ``query_embedder`` whether it accepts a list of strings or one string."""
    if not queries:
        return None
    try:
        out = query_embedder(queries)
        arr = np.asarray(out, dtype=np.float32)
        if arr.ndim == 2 and arr.shape[0] == len(queries):
            return arr
    except TypeError:
        pass
    vecs = [np.asarray(query_embedder(q), dtype=np.float32).reshape(-1) for q in queries]
    return np.vstack(vecs) if vecs else None


def _run_reranker(reranker: Callable[..., Any], query: str, texts: List[str]) -> List[float]:
    """Call ``reranker`` whether it takes ``(query, texts)`` or ``[(query, text), ...]``."""
    if not texts:
        return []
    sig = None
    try:
        sig = inspect.signature(reranker)
        n_params = sum(
            1
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
    except (TypeError, ValueError):
        n_params = 2
    if n_params == 1:
        raw = reranker([(query, t) for t in texts])
    else:
        raw = reranker(query, texts)
    scores = [float(s) for s in raw]
    # Normalize logits outside [0, 1] with sigmoid so reranker scores blend cleanly.
    if any(s < 0.0 or s > 1.0 for s in scores):
        scores = [1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, s)))) for s in scores]
    return scores


def score_taxonomy(
    taxonomy: Any,
    works: Sequence[Dict[str, Any]],
    passages: Sequence[Dict[str, Any]],
    passage_vectors: Any = None,
    query_embedder: Optional[Callable[..., Any]] = None,
    reranker: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Deterministically score exported works and passages against a supplied taxonomy."""
    taxonomy_sha256 = _sha256_hex(_canonical_json(taxonomy))
    norm_topics = _normalize_taxonomy(taxonomy)

    exported_ids = {_work_id(w) for w in works if _work_id(w)}
    indexed_passages: List[Tuple[int, Dict[str, Any]]] = [
        (idx, p)
        for idx, p in enumerate(passages)
        if _passage_work_id(p) in exported_ids and _passage_id(p) and p.get("searchable", True)
    ]

    # Build aligned matrix of passage vectors if available.
    vec_matrix: Optional[np.ndarray] = None
    if passage_vectors is not None and query_embedder is not None and indexed_passages:
        if isinstance(passage_vectors, dict):
            sample = next(iter(passage_vectors.values()), None)
            if sample is not None:
                dim = int(np.asarray(sample, dtype=np.float32).reshape(-1).shape[0])
                mat = np.zeros((len(indexed_passages), dim), dtype=np.float32)
                has_any = False
                for pos, (_orig_i, p) in enumerate(indexed_passages):
                    v = passage_vectors.get(_passage_id(p))
                    if v is not None:
                        mat[pos] = np.asarray(v, dtype=np.float32).reshape(-1)
                        has_any = True
                if has_any:
                    vec_matrix = mat
        else:
            raw_mat = np.asarray(passage_vectors, dtype=np.float32)
            if raw_mat.ndim == 2 and raw_mat.shape[0] > 0 and raw_mat.shape[1] > 0:
                if raw_mat.shape[0] == len(passages):
                    vec_matrix = np.vstack([raw_mat[orig_i] for orig_i, _ in indexed_passages])
                else:
                    dim = raw_mat.shape[1]
                    mat = np.zeros((len(indexed_passages), dim), dtype=np.float32)
                    has_any = False
                    for pos, (_orig_i, p) in enumerate(indexed_passages):
                        vr = p.get("vector_row")
                        if vr is not None and 0 <= int(vr) < raw_mat.shape[0]:
                            mat[pos] = raw_mat[int(vr)]
                            has_any = True
                    if has_any:
                        vec_matrix = mat

    if vec_matrix is not None:
        norms = np.linalg.norm(vec_matrix, axis=1, keepdims=True)
        vec_matrix = vec_matrix / np.where(norms == 0.0, 1.0, norms)

    has_vectors = vec_matrix is not None and query_embedder is not None
    has_reranker = reranker is not None
    if has_vectors and has_reranker:
        pipeline = "hybrid_bm25_vector_rerank"
    elif has_vectors:
        pipeline = "hybrid_bm25_vector"
    elif has_reranker:
        pipeline = "bm25_rerank"
    else:
        pipeline = "bm25"

    # Precompute BM25 structures over searchable passages.
    n_docs = len(indexed_passages)
    doc_tf: List[Counter[str]] = []
    doc_len: List[int] = []
    df: Counter[str] = Counter()
    for _orig_i, p in indexed_passages:
        toks = _tokenize_bm25(str(p.get("text") or ""))
        tf = Counter(toks)
        doc_tf.append(tf)
        doc_len.append(len(toks))
        for tok in tf:
            df[tok] += 1
    avgdl = (sum(doc_len) / n_docs) if n_docs else 1.0
    k1 = 1.5
    b = 0.75

    def _bm25_scores(query_text: str) -> np.ndarray:
        scores = np.zeros(n_docs, dtype=np.float64)
        q_toks = list(dict.fromkeys(_tokenize_bm25(query_text)))
        if not q_toks or n_docs == 0:
            return scores
        for tok in q_toks:
            n_q = df.get(tok, 0)
            if n_q == 0:
                continue
            idf = math.log(1.0 + (n_docs - n_q + 0.5) / (n_q + 0.5))
            for i, tf in enumerate(doc_tf):
                f = tf.get(tok, 0)
                if f:
                    denom = f + k1 * (1.0 - b + b * (doc_len[i] / avgdl))
                    scores[i] += idf * (f * (k1 + 1.0)) / denom
        # Saturate into [0, 1) deterministically.
        return scores / (scores + 2.0)

    min_threshold = 0.20 if has_vectors else 0.12
    topic_results: List[Dict[str, Any]] = []
    uncovered: List[str] = []

    for topic in norm_topics:
        queries = topic["queries"]
        if n_docs == 0 or not queries:
            topic_results.append(
                {
                    "topic_id": topic["topic_id"],
                    "area_id": topic["area_id"],
                    "label": topic["label"],
                    "work_scores": [],
                }
            )
            uncovered.append(topic["topic_id"])
            continue

        bm25_best = np.zeros(n_docs, dtype=np.float64)
        for q in queries:
            bm25_best = np.maximum(bm25_best, _bm25_scores(q))

        if has_vectors and vec_matrix is not None and query_embedder is not None:
            q_mat = _embed_queries(query_embedder, queries)
            if q_mat is not None and q_mat.shape[1] == vec_matrix.shape[1]:
                q_norms = np.linalg.norm(q_mat, axis=1, keepdims=True)
                q_mat = q_mat / np.where(q_norms == 0.0, 1.0, q_norms)
                cos = np.clip(vec_matrix @ q_mat.T, 0.0, 1.0)
                vec_best = cos.max(axis=1).astype(np.float64)
                combined = 0.45 * bm25_best + 0.55 * vec_best
            else:
                combined = bm25_best
        else:
            combined = bm25_best

        if has_reranker and reranker is not None:
            cand_indices = sorted(
                range(n_docs),
                key=lambda i: (-float(combined[i]), _passage_id(indexed_passages[i][1])),
            )[:40]
            active_cands = [i for i in cand_indices if float(combined[i]) > 0.0]
            if active_cands:
                rep_query = " ".join(queries[:3])
                rr_scores = _run_reranker(
                    reranker,
                    rep_query,
                    [str(indexed_passages[i][1].get("text") or "") for i in active_cands],
                )
                for idx_i, rr in zip(active_cands, rr_scores):
                    combined[idx_i] = 0.4 * float(combined[idx_i]) + 0.6 * float(rr)

        per_work: Dict[str, List[Tuple[float, str]]] = defaultdict(list)
        for i, (_orig_i, p) in enumerate(indexed_passages):
            sc = float(combined[i])
            if sc >= min_threshold:
                per_work[_passage_work_id(p)].append((sc, _passage_id(p)))

        work_scores: List[Dict[str, Any]] = []
        for wid, hits in per_work.items():
            hits.sort(key=lambda item: (-item[0], item[1]))
            top_score = hits[0][0]
            # Mild multi-passage support bonus bounded at 1.0.
            bonus = 0.03 * min(3, len(hits) - 1)
            agg_score = round(min(1.0, top_score + bonus), 4)
            evidence_pids = [pid for _s, pid in hits[:5]]
            work_scores.append(
                {
                    "work_id": wid,
                    "score": agg_score,
                    "evidence_passage_ids": evidence_pids,
                }
            )
        work_scores.sort(key=lambda item: (-item["score"], item["work_id"]))

        if not work_scores:
            uncovered.append(topic["topic_id"])

        topic_results.append(
            {
                "topic_id": topic["topic_id"],
                "area_id": topic["area_id"],
                "label": topic["label"],
                "work_scores": work_scores,
            }
        )

    return {
        "schema": "clio-static-topics/1",
        "taxonomy_sha256": taxonomy_sha256,
        "scoring_pipeline": pipeline,
        "topics": topic_results,
        "uncovered_topic_ids": sorted(uncovered),
    }


# ── 4. Facts & Events (Including Fact-Only Sources) ──────────────────────────

_DECREASE_VERBS = (
    r"reduced|decreased|cut|lowered|saved|dropped|declined|eliminated|shortened|shrank"
    r"|reduction\s+in|decrease\s+in|savings\s+of|drop\s+in"
)
_INCREASE_VERBS = (
    r"increased|improved|raised|boosted|grew|gained|expanded|extended"
    r"|improvement\s+in|increase\s+in|gain\s+of|growth\s+in"
)
_NEUTRAL_VERBS = (
    r"achieved|reached|maintained|measured|operated\s+at|delivered|generated|totaled"
)

_FACT_DIRECTION_RE = re.compile(
    rf"\b(?P<verb>{_DECREASE_VERBS}|{_INCREASE_VERBS}|{_NEUTRAL_VERBS})\s+"
    r"(?P<metric>[A-Za-z][A-Za-z0-9\-\s/,]{2,80}?)\s+"
    r"(?:by|to|of|at)\s+"
    r"(?:(?P<currency>\$)\s*)?"
    r"(?P<value>\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|million|billion|thousand|hours?|days?|weeks?|months?|years?"
    r"|MW(?:e|t)?|kW|kWh|MWh|GWh|GW|BTU|psi|MPa|GPM|FTEs?)?"
    r"(?:\s+(?P<baseline>(?:across|compared\s+(?:to|with)|from|relative\s+to|over|during)\s+[^.;,]{3,80}))?",
    re.IGNORECASE,
)

_FACT_DIRECT_VALUE_RE = re.compile(
    rf"\b(?P<verb>{_DECREASE_VERBS}|{_INCREASE_VERBS}|{_NEUTRAL_VERBS})\s+"
    r"(?:(?P<currency>\$)\s*)?"
    r"(?P<value>\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|million|billion|thousand|hours?|days?|weeks?|months?|years?"
    r"|MW(?:e|t)?|kW|kWh|MWh|GWh|GW|FTEs?)\s+"
    r"(?:of\s+|in\s+)?"
    r"(?P<metric>[A-Za-z][A-Za-z0-9\-\s/]{2,70})"
    r"(?:\s+(?P<baseline>(?:across|compared\s+(?:to|with)|from|relative\s+to|over|during)\s+[^.;,]{3,80}))?",
    re.IGNORECASE,
)

_MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

_ISO_DATE_RE = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")
_MDY_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December"
    r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_DMY_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December"
    r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?,?\s+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_MY_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/((?:19|20)\d{2})\b")

_MILESTONE_ID_RE = re.compile(r"\b(M[2-4][A-Z]{2,4}-\d{2}[A-Z0-9]{4,12}|M[2-4]-[A-Z0-9-]{4,16})\b")
_EVENT_KIND_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("milestone_completed", re.compile(r"\b(?:milestone|completed|submitted|delivered|fulfilled)\b", re.IGNORECASE)),
    ("deployment", re.compile(r"\b(?:deploy(?:ed|ment)|install(?:ed|ation)|commissioned|went\s+live|operational)\b", re.IGNORECASE)),
    ("demonstration", re.compile(r"\b(?:demonstrat(?:ed|ion)|pilot|field\s+test|field\s+trial|tested\s+at)\b", re.IGNORECASE)),
]


def _classify_direction(verb: str) -> str:
    v = verb.lower()
    if re.fullmatch(_DECREASE_VERBS, v):
        return "decrease"
    if re.fullmatch(_INCREASE_VERBS, v):
        return "increase"
    return "neutral"


def _parse_numeric_value(raw: str) -> Any:
    cleaned = raw.replace(",", "").strip()
    try:
        f = float(cleaned)
        return int(f) if f.is_integer() and "." not in cleaned else f
    except ValueError:
        return cleaned


def _normalize_unit(currency: Optional[str], unit: Optional[str]) -> Optional[str]:
    u = (unit or "").strip()
    if u.lower() == "percent":
        u = "%"
    if currency == "$":
        return f"USD {u}".strip() if u else "USD"
    return u or None


def _extract_first_date(text: str) -> Tuple[Optional[str], Optional[str]]:
    m = _ISO_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", "day"
    m = _MDY_DATE_RE.search(text)
    if m:
        mo = _MONTHS[m.group(1).lower()]
        d, y = int(m.group(2)), int(m.group(3))
        if 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", "day"
    m = _DMY_DATE_RE.search(text)
    if m:
        d, mo, y = int(m.group(1)), _MONTHS[m.group(2).lower()], int(m.group(3))
        if 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", "day"
    m = _SLASH_DATE_RE.search(text)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", "day"
    m = _MY_DATE_RE.search(text)
    if m:
        mo, y = _MONTHS[m.group(1).lower()], int(m.group(2))
        return f"{y:04d}-{mo:02d}", "month"
    return None, None


def extract_facts_and_events(
    works: Sequence[Dict[str, Any]],
    passages: Sequence[Dict[str, Any]],
    *,
    fact_only_sources: Optional[Sequence[Dict[str, Any]]] = None,
    verified_facts: Optional[Sequence[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """Extract quantitative facts, dated events, and internal-only dossier notes.

    ``fact_only_sources`` items (e.g. milestone completion emails) produce
    privacy-stripped ``milestone_completed`` events in ``events.json`` with
    ``evidence = {"mode": "fact_only_source", "passage_id": None,
    "attested_by_profile": True}`` and **zero** sender names, email addresses,
    phone numbers, filenames, or source text. Full traceability is returned in
    the third tuple element ``internal_dossier_notes`` for ``--dossier``.
    """
    works_by_id = {_work_id(w): w for w in works if _work_id(w)}
    exported_ids = set(works_by_id.keys())
    report_to_wid: Dict[str, str] = {}
    for wid, w in works_by_id.items():
        for cand in (wid, w.get("number")):
            if cand:
                report_to_wid[_norm_report_key(str(cand))] = wid

    searchable_passages = [
        p for p in passages
        if _passage_work_id(p) in exported_ids
        and _passage_id(p)
        and p.get("searchable", True)
        and str(p.get("block_type") or "body") in ("body", "table", "figure_caption")
    ]
    searchable_passages.sort(key=lambda p: (_passage_work_id(p), _passage_page(p) or 0, _passage_id(p)))

    # ── 1. Quantitative facts from searchable body passages ──────────────────
    facts_by_id: Dict[str, Dict[str, Any]] = {}
    for p in searchable_passages:
        wid = _passage_work_id(p)
        pid = _passage_id(p)
        for sent in _split_sentences(str(p.get("text") or "")):
            matches = list(_FACT_DIRECTION_RE.finditer(sent))
            if not matches:
                matches = list(_FACT_DIRECT_VALUE_RE.finditer(sent))
            for m in matches:
                unit = _normalize_unit(m.group("currency"), m.group("unit"))
                if not unit:
                    continue
                val = _parse_numeric_value(m.group("value"))
                metric = _norm_ws(m.group("metric")).strip(" ,;:.")
                if len(metric) < 3:
                    continue
                direction = _classify_direction(m.group("verb"))
                baseline_raw = m.group("baseline")
                baseline = _norm_ws(baseline_raw).strip(" ,;:.") if baseline_raw else None
                quote = sent if len(sent) <= 280 else sent[:277].rstrip() + "..."
                fid = "fact-" + _sha256_hex(f"{wid}|{pid}|{val}|{unit}|{metric.lower()}")[:10]
                facts_by_id.setdefault(
                    fid,
                    {
                        "id": fid,
                        "work_id": wid,
                        "passage_id": pid,
                        "value": val,
                        "unit": unit,
                        "metric": metric,
                        "direction": direction,
                        "baseline": baseline,
                        "quote": quote,
                        "status": "extracted",
                        "verified_by": None,
                    },
                )

    # Apply curated / verified fact overrides strictly within exported works.
    for vf in verified_facts or []:
        if not isinstance(vf, dict):
            continue
        wid = str(vf.get("work_id") or "").strip()
        pid = str(vf.get("passage_id") or "").strip()
        fid = str(vf.get("id") or "").strip()
        if fid and fid in facts_by_id:
            rec = facts_by_id[fid]
            rec["status"] = "verified"
            rec["verified_by"] = vf.get("verified_by")
            for field in ("value", "unit", "metric", "direction", "baseline", "quote"):
                if vf.get(field) is not None:
                    rec[field] = vf[field]
            continue
        if wid not in exported_ids or not pid:
            continue
        # Match by (work_id, passage_id, value) if id wasn't provided.
        matched_existing = None
        for rec in facts_by_id.values():
            if rec["work_id"] == wid and rec["passage_id"] == pid and rec["value"] == vf.get("value"):
                matched_existing = rec
                break
        if matched_existing is not None:
            matched_existing["status"] = "verified"
            matched_existing["verified_by"] = vf.get("verified_by")
            for field in ("unit", "metric", "direction", "baseline", "quote"):
                if vf.get(field) is not None:
                    matched_existing[field] = vf[field]
        else:
            val = vf.get("value")
            unit = vf.get("unit")
            metric = _norm_ws(str(vf.get("metric") or ""))
            if val is None or not metric:
                continue
            new_fid = fid or ("fact-" + _sha256_hex(f"{wid}|{pid}|{val}|{unit}|{metric.lower()}")[:10])
            facts_by_id[new_fid] = {
                "id": new_fid,
                "work_id": wid,
                "passage_id": pid,
                "value": val,
                "unit": unit,
                "metric": metric,
                "direction": vf.get("direction"),
                "baseline": vf.get("baseline"),
                "quote": _norm_ws(str(vf.get("quote") or "")),
                "status": "verified",
                "verified_by": vf.get("verified_by"),
            }

    facts_out = sorted(
        facts_by_id.values(),
        key=lambda f: (f["work_id"], f["passage_id"], f["id"]),
    )

    # ── 2. Dated events ──────────────────────────────────────────────────────
    events_by_id: Dict[str, Dict[str, Any]] = {}

    # 2a. Published events from exported works' issued dates.
    for wid in sorted(works_by_id):
        w = works_by_id[wid]
        iso_date, precision = _parse_issued_date(w.get("issued"))
        if not iso_date or not precision:
            continue
        title = _norm_ws(str(w.get("title") or wid))
        eid = "evt-pub-" + _sha256_hex(f"{wid}|{iso_date}")[:10]
        events_by_id[eid] = {
            "id": eid,
            "kind": "published",
            "date": iso_date,
            "date_precision": precision,
            "label": f"Published: {title}",
            "work_id": wid,
            "evidence": {
                "mode": "work_metadata",
                "passage_id": None,
            },
        }

    # 2b. Dated events extracted from searchable passages.
    for p in searchable_passages:
        wid = _passage_work_id(p)
        pid = _passage_id(p)
        for sent in _split_sentences(str(p.get("text") or "")):
            iso_date, precision = _extract_first_date(sent)
            if not iso_date or not precision:
                continue
            detected_kind = None
            for kind, pat in _EVENT_KIND_PATTERNS:
                if pat.search(sent):
                    detected_kind = kind
                    break
            if not detected_kind:
                continue
            label = sent if len(sent) <= 180 else sent[:177].rstrip() + "..."
            eid = "evt-" + _sha256_hex(f"{detected_kind}|{wid}|{pid}|{iso_date}|{label[:64]}")[:12]
            events_by_id.setdefault(
                eid,
                {
                    "id": eid,
                    "kind": detected_kind,
                    "date": iso_date,
                    "date_precision": precision,
                    "label": label,
                    "work_id": wid,
                    "evidence": {
                        "mode": "passage",
                        "passage_id": pid,
                    },
                },
            )

    # 2c. Fact-only sources (strict privacy boundary: zero PII/filenames/text in public events).
    internal_dossier_notes: List[Dict[str, Any]] = []
    for src in fact_only_sources or []:
        if not isinstance(src, dict):
            continue
        raw_text = str(src.get("text") or "")
        if not raw_text.strip():
            continue

        linked_wids: List[str] = []
        for lwid in src.get("linked_work_ids") or []:
            s_wid = str(lwid or "").strip()
            if s_wid in exported_ids and s_wid not in linked_wids:
                linked_wids.append(s_wid)
        if not linked_wids:
            # Auto-link via exported report numbers mentioned in the source text.
            for m in _REPORT_NUM_RE.finditer(raw_text):
                rk = _norm_report_key(m.group(0))
                if rk in report_to_wid and report_to_wid[rk] not in linked_wids:
                    linked_wids.append(report_to_wid[rk])
        linked_wids.sort()
        if not linked_wids:
            continue

        # Extract milestone IDs and completion date from lines (preferring lines mentioning completion/milestone).
        milestone_ids = sorted(set(_MILESTONE_ID_RE.findall(raw_text)))
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]

        best_date: Optional[str] = None
        best_prec: Optional[str] = None
        matched_line = ""
        # Pass 1: lines explicitly mentioning milestone / completed / delivered / submitted.
        for ln in lines:
            if re.search(r"\b(?:milestone|complet|deliver|submit|M[2-4][A-Z0-9-]+)\b", ln, re.IGNORECASE):
                d_iso, d_prec = _extract_first_date(ln)
                if d_iso and d_prec:
                    best_date, best_prec, matched_line = d_iso, d_prec, ln
                    break
        # Pass 2: fallback to Date: header or any explicit date in the source.
        if not best_date:
            for ln in lines:
                if ln.lower().startswith("date:"):
                    d_iso, d_prec = _extract_first_date(ln)
                    if d_iso and d_prec:
                        best_date, best_prec, matched_line = d_iso, d_prec, ln
                        break
        if not best_date:
            for ln in lines:
                d_iso, d_prec = _extract_first_date(ln)
                if d_iso and d_prec:
                    best_date, best_prec, matched_line = d_iso, d_prec, ln
                    break

        if not best_date or not best_prec:
            continue

        primary_ms = milestone_ids[0] if milestone_ids else None
        for wid in linked_wids:
            # Prefer the work's own custom milestone_id if present and not overridden.
            work_ms = (works_by_id[wid].get("custom") or {}).get("milestone_id")
            ms_id = primary_ms or (str(work_ms).strip() if work_ms else None)
            if ms_id:
                label = f"Milestone {ms_id} completed"
                eid = "evt-ms-" + _sha256_hex(f"milestone_completed|{wid}|{ms_id}|{best_date}")[:10]
            else:
                label = f"Milestone completed for {wid}"
                eid = "evt-ms-" + _sha256_hex(f"milestone_completed|{wid}|{best_date}")[:10]

            events_by_id.setdefault(
                eid,
                {
                    "id": eid,
                    "kind": "milestone_completed",
                    "date": best_date,
                    "date_precision": best_prec,
                    "label": label,
                    "work_id": wid,
                    "evidence": {
                        "mode": "fact_only_source",
                        "passage_id": None,
                        "attested_by_profile": True,
                    },
                },
            )
            internal_dossier_notes.append(
                {
                    "event_id": eid,
                    "work_id": wid,
                    "date": best_date,
                    "milestone_id": ms_id,
                    "source_document_id": src.get("document_id"),
                    "source_filename": src.get("filename"),
                    "source_role": src.get("role"),
                    "source_sha256": src.get("sha256"),
                    "matched_line": matched_line[:240],
                }
            )

    events_out = sorted(
        events_by_id.values(),
        key=lambda e: (e["date"], e["kind"], e.get("work_id") or "", e["id"]),
    )
    internal_dossier_notes.sort(
        key=lambda n: (n["date"], n["work_id"], n["event_id"], str(n.get("source_document_id") or ""))
    )

    facts_payload = {"schema": "clio-static-facts/1", "facts": facts_out}
    events_payload = {"schema": "clio-static-events/1", "events": events_out}
    return facts_payload, events_payload, internal_dossier_notes


# ── 5. PDF Table Extraction ──────────────────────────────────────────────────

_PIPE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_CAPTION_RE = re.compile(r"^\s*(Table\s+\d+(?:[.\-]\d+)*\s*[:.\-–—]?\s*.+)$", re.IGNORECASE)
_INT_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})*$|^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})*\.\d+$|^[+-]?\d+\.\d+$")
_BOOL_MAP = {"true": True, "false": False, "yes": True, "no": False}


def _split_pipe_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _split_aligned_row(line: str) -> List[str]:
    if "\t" in line:
        return [c.strip() for c in line.strip().split("\t")]
    return [c.strip() for c in re.split(r"\s{2,}", line.strip())]


def _infer_column_type(values: List[str]) -> str:
    non_empty = [v for v in values if v != ""]
    if not non_empty:
        return "text"
    if all(v.lower() in _BOOL_MAP for v in non_empty):
        return "boolean"
    if all(_INT_RE.match(v) for v in non_empty):
        return "integer"
    if all(_INT_RE.match(v) or _FLOAT_RE.match(v) for v in non_empty):
        return "number"
    if all(_ISO_DATE_RE.fullmatch(v) for v in non_empty):
        return "date"
    return "text"


def _coerce_and_neutralize(raw: str, col_type: str) -> Any:
    val = raw.strip()
    if val == "":
        return None
    if col_type == "boolean":
        return _BOOL_MAP.get(val.lower(), safe_cell(val))
    if col_type == "integer":
        try:
            return int(val.replace(",", ""))
        except ValueError:
            return safe_cell(val)
    if col_type == "number":
        try:
            return float(val.replace(",", ""))
        except ValueError:
            return safe_cell(val)
    return safe_cell(val)


def _extract_tables_from_text(text: str, is_table_block: bool) -> List[Tuple[Optional[str], List[str], List[List[str]]]]:
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    found: List[Tuple[Optional[str], List[str], List[List[str]]]] = []
    caption: Optional[str] = None
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        m_cap = _CAPTION_RE.match(line)
        if m_cap and "|" not in line:
            caption = _norm_ws(m_cap.group(1))
            i += 1
            continue

        # 1. Pipe-delimited table block
        if "|" in line and len(_split_pipe_row(line)) >= 2:
            block: List[str] = []
            while i < n and "|" in lines[i]:
                block.append(lines[i])
                i += 1
            parsed_rows: List[List[str]] = []
            for bl in block:
                if _PIPE_SEP_RE.match(bl):
                    continue
                cells = _split_pipe_row(bl)
                if len(cells) >= 2:
                    parsed_rows.append(cells)
            if len(parsed_rows) >= 3:  # header + >= 2 data rows
                ncols = len(parsed_rows[0])
                headers = parsed_rows[0]
                data_rows = []
                for r in parsed_rows[1:]:
                    if len(r) == ncols:
                        data_rows.append(r)
                    elif len(r) < ncols:
                        data_rows.append(r + [""] * (ncols - len(r)))
                    else:
                        data_rows.append(r[:ncols])
                if len(data_rows) >= 2:
                    found.append((caption, headers, data_rows))
                    caption = None
            continue

        # 2. Aligned/tab-delimited table block (especially for block_type == "table")
        cells = _split_aligned_row(line)
        if len(cells) >= 2 and (is_table_block or "\t" in line):
            ncols = len(cells)
            aligned_rows = [cells]
            j = i + 1
            while j < n and lines[j].strip():
                if _PIPE_SEP_RE.match(lines[j]) or re.fullmatch(r"[-=\s]+", lines[j].strip()):
                    j += 1
                    continue
                nxt = _split_aligned_row(lines[j])
                if len(nxt) == ncols:
                    aligned_rows.append(nxt)
                    j += 1
                else:
                    break
            if len(aligned_rows) >= 3:  # header + >= 2 data rows
                found.append((caption, aligned_rows[0], aligned_rows[1:]))
                caption = None
                i = j
                continue

        i += 1

    return found


def extract_pdf_tables(passages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect and parse pipe/aligned multi-row tables embedded in exported passages."""
    tables: List[Dict[str, Any]] = []
    ordered = sorted(
        (p for p in passages if _passage_work_id(p) and _passage_id(p)),
        key=lambda p: (_passage_work_id(p), _passage_page(p) or 0, _passage_id(p)),
    )

    for p in ordered:
        wid = _passage_work_id(p)
        pid = _passage_id(p)
        page = _passage_page(p)
        is_table_block = str(p.get("block_type") or "") == "table"
        raw_tables = _extract_tables_from_text(str(p.get("text") or ""), is_table_block)
        for ordinal, (caption, headers, data_rows) in enumerate(raw_tables):
            ncols = len(headers)
            col_types = [
                _infer_column_type([row[c] for row in data_rows])
                for c in range(ncols)
            ]
            columns = [
                {"name": str(safe_cell(headers[c] or f"Column {c + 1}")), "type": col_types[c]}
                for c in range(ncols)
            ]
            typed_rows = [
                [_coerce_and_neutralize(row[c], col_types[c]) for c in range(ncols)]
                for row in data_rows
            ]
            sig = _sha256_hex(f"{pid}|{ordinal}|{'|'.join(headers)}")[:8]
            page_tag = f"p{page}" if page is not None else "p0"
            table_id = f"tbl-{_slug(wid, 24)}-{page_tag}-{sig}"
            tables.append(
                {
                    "schema": "clio-static-table/1",
                    "table_id": table_id,
                    "origin": "pdf_table",
                    "work_id": wid,
                    "page": page,
                    "caption": caption,
                    "passage_id": pid,
                    "columns": columns,
                    "rows": typed_rows,
                }
            )

    tables.sort(key=lambda t: (t["work_id"], t["page"] or 0, t["passage_id"] or "", t["table_id"]))
    return tables


# ── 6. Work-Level Changes ────────────────────────────────────────────────────

def _unwrap_items(obj: Any, key: str) -> List[Dict[str, Any]]:
    if obj is None:
        return []
    if isinstance(obj, dict) and isinstance(obj.get(key), list):
        return [x for x in obj[key] if isinstance(x, dict)]
    if isinstance(obj, (list, tuple)):
        return [x for x in obj if isinstance(x, dict)]
    return []


def _diff_work_fields(prev_work: Dict[str, Any], curr_work: Dict[str, Any]) -> List[str]:
    ignore = {"id", "work_id", "field_status"}
    changed: List[str] = []
    all_keys = sorted((set(prev_work.keys()) | set(curr_work.keys())) - ignore)
    for k in all_keys:
        if k == "custom":
            prev_c = prev_work.get("custom") if isinstance(prev_work.get("custom"), dict) else {}
            curr_c = curr_work.get("custom") if isinstance(curr_work.get("custom"), dict) else {}
            for ck in sorted(set(prev_c.keys()) | set(curr_c.keys())):
                if prev_c.get(ck) != curr_c.get(ck):
                    changed.append(f"custom.{ck}")
        else:
            if prev_work.get(k) != curr_work.get(k):
                changed.append(k)
    return sorted(changed)


def build_work_changes(
    current_works: Any,
    current_renditions: Any,
    previous_works: Any = None,
    previous_renditions: Any = None,
    previous_release_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute deterministic ``changes.json`` strictly over exported works."""
    curr_w_list = _unwrap_items(current_works, "works")
    curr_r_list = _unwrap_items(current_renditions, "renditions")

    if previous_works is None:
        return {
            "schema": "clio-static-changes/1",
            "previous_release_sha256": previous_release_sha256,
            "works": {
                "added": [],
                "changed": [],
                "superseded": [],
                "removed": [],
            },
        }

    prev_w_list = _unwrap_items(previous_works, "works")
    prev_r_list = _unwrap_items(previous_renditions, "renditions")

    curr_by_id = {_work_id(w): w for w in curr_w_list if _work_id(w)}
    prev_by_id = {_work_id(w): w for w in prev_w_list if _work_id(w)}

    curr_rends_by_work: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    for r in curr_r_list:
        wid = str(r.get("work_id") or "").strip()
        rid = str(r.get("id") or "").strip()
        if wid in curr_by_id and rid:
            curr_rends_by_work[wid][rid] = r

    prev_rends_by_work: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    for r in prev_r_list:
        wid = str(r.get("work_id") or "").strip()
        rid = str(r.get("id") or "").strip()
        if wid in prev_by_id and rid:
            prev_rends_by_work[wid][rid] = r

    added = sorted(set(curr_by_id) - set(prev_by_id))
    removed = sorted(set(prev_by_id) - set(curr_by_id))

    superseded: List[Dict[str, str]] = []
    for wid in sorted(curr_by_id):
        curr_sup = curr_by_id[wid].get("superseded_by")
        prev_sup = (prev_by_id.get(wid) or {}).get("superseded_by")
        if curr_sup and str(curr_sup) in curr_by_id and curr_sup != prev_sup:
            superseded.append({"work_id": wid, "replaced_by": str(curr_sup)})

    changed: List[Dict[str, Any]] = []
    _REND_COMPARE_KEYS = ("sha256", "is_canonical", "revision", "public_url", "kind", "pages")
    for wid in sorted(set(curr_by_id) & set(prev_by_id)):
        changed_fields = _diff_work_fields(prev_by_id[wid], curr_by_id[wid])
        p_rends = prev_rends_by_work.get(wid, {})
        c_rends = curr_rends_by_work.get(wid, {})
        changed_renditions: Set[str] = set()
        for rid in set(p_rends) ^ set(c_rends):
            changed_renditions.add(rid)
        for rid in set(p_rends) & set(c_rends):
            if any(p_rends[rid].get(k) != c_rends[rid].get(k) for k in _REND_COMPARE_KEYS):
                changed_renditions.add(rid)
        if changed_fields or changed_renditions:
            changed.append(
                {
                    "work_id": wid,
                    "changed_renditions": sorted(changed_renditions),
                    "changed_fields": changed_fields,
                }
            )

    return {
        "schema": "clio-static-changes/1",
        "previous_release_sha256": previous_release_sha256,
        "works": {
            "added": added,
            "changed": changed,
            "superseded": superseded,
            "removed": removed,
        },
    }


# ── 7. Schema.org JSON-LD & Curated llms.txt ─────────────────────────────────


def _infer_schema_org_type(work: Dict[str, Any]) -> str:
    explicit = str(work.get("schema_org_type") or "").strip()
    if explicit in ("Report", "ScholarlyArticle", "Dataset"):
        return explicit
    role = str(work.get("role") or "").lower()
    csl_type = str(work.get("type") or "").lower()
    if role == "dataset" or csl_type == "dataset":
        return "Dataset"
    if csl_type in ("article", "article-journal", "paper-conference", "chapter"):
        return "ScholarlyArticle"
    return "Report"


def build_schema_org(work: Dict[str, Any], site_url: Optional[str] = None) -> Dict[str, Any]:
    """Build deterministic schema.org JSON-LD (``Report`` / ``ScholarlyArticle`` / ``Dataset``)."""
    wid = _work_id(work)
    ld_type = _infer_schema_org_type(work)
    base = site_url.rstrip("/") if site_url else None

    ld: Dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": ld_type,
        "name": str(work.get("title") or wid),
    }

    if base and wid:
        ld["@id"] = f"{base}/schema-org/{wid}.jsonld"
    elif work.get("URL"):
        ld["@id"] = str(work["URL"])

    identifiers: List[str] = []
    if wid:
        identifiers.append(wid)
    if work.get("number") and str(work["number"]) not in identifiers:
        identifiers.append(str(work["number"]))
    if work.get("DOI"):
        identifiers.append(f"https://doi.org/{_norm_doi(str(work['DOI']))}")
    if work.get("OSTI"):
        identifiers.append(f"OSTI:{work['OSTI']}")
    if identifiers:
        ld["identifier"] = identifiers if len(identifiers) > 1 else identifiers[0]

    if ld_type == "Report" and work.get("number"):
        ld["reportNumber"] = str(work["number"])

    authors_ld: List[Dict[str, Any]] = []
    for raw_auth in work.get("author") or []:
        person_name, org_literal, affiliation = _format_author_name(raw_auth)
        if person_name:
            entry: Dict[str, Any] = {"@type": "Person", "name": person_name}
            if affiliation:
                entry["affiliation"] = {"@type": "Organization", "name": affiliation}
            if isinstance(raw_auth, dict) and raw_auth.get("orcid"):
                orcid = str(raw_auth["orcid"]).strip()
                entry["sameAs"] = orcid if orcid.startswith("http") else f"https://orcid.org/{orcid}"
            authors_ld.append(entry)
        elif org_literal:
            authors_ld.append({"@type": "Organization", "name": org_literal})
    if authors_ld:
        ld["author"] = authors_ld

    if work.get("publisher"):
        ld["publisher"] = {"@type": "Organization", "name": str(work["publisher"])}

    iso_date, _prec = _parse_issued_date(work.get("issued"))
    if iso_date:
        ld["datePublished"] = iso_date

    if work.get("abstract"):
        abstract = _norm_ws(str(work["abstract"]))
        ld["description"] = abstract
        if ld_type in ("Report", "ScholarlyArticle"):
            ld["abstract"] = abstract

    keywords = [str(k).strip() for k in (work.get("keyword") or []) if str(k).strip()]
    if keywords:
        ld["keywords"] = keywords

    if work.get("URL"):
        ld["url"] = str(work["URL"])
    elif base and wid:
        ld["url"] = f"{base}/works/{wid}"

    if work.get("license"):
        ld["license"] = str(work["license"])
    if work.get("version"):
        ld["version"] = str(work["version"])

    same_as: List[str] = []
    if work.get("DOI"):
        same_as.append(f"https://doi.org/{_norm_doi(str(work['DOI']))}")
    if work.get("OSTI"):
        same_as.append(f"https://www.osti.gov/biblio/{work['OSTI']}")
    if same_as:
        ld["sameAs"] = same_as

    return ld


def _md_escape(text: str) -> str:
    return _norm_ws(text).replace("[", r"\[").replace("]", r"\]")


def _first_abstract_sentence(abstract: Optional[str], limit: int = 180) -> str:
    flat = _norm_ws(str(abstract or ""))
    if not flat:
        return ""
    m = re.match(r"(.{20,}?[.!?])(?:\s|$)", flat)
    sent = m.group(1) if m else flat
    return sent if len(sent) <= limit else sent[: limit - 3].rstrip() + "..."


def build_curated_llms(
    collection_meta: Dict[str, Any],
    works: Sequence[Dict[str, Any]],
    site_url: Optional[str] = None,
) -> str:
    """Build curated ``llms.txt`` strictly from structured ``works.json`` records."""
    meta = collection_meta or {}
    name = _norm_ws(str(meta.get("name") or meta.get("id") or "Program Record"))
    desc = _norm_ws(str(meta.get("description") or ""))
    base = site_url.rstrip("/") if site_url else None

    def _href(rel: str) -> str:
        return f"{base}/{rel.lstrip('/')}" if base else rel

    lines: List[str] = [f"# {name}", ""]
    if desc:
        lines += [f"> {desc}", ""]

    valid_works = [w for w in works if _work_id(w)]
    count_label = "work" if len(valid_works) == 1 else "works"
    lines += [
        f"{len(valid_works)} published {count_label} in this `clio-static-record/1` export. "
        "All entries below are generated from curated bibliographic records.",
        "",
        "## Machine-Readable Indexes",
        "",
        f"- [Manifest]({_href('manifest.json')}): Export counts, checksums, and shard directory",
        f"- [Works Catalog]({_href('works.json')}): CSL-JSON metadata and custom program fields",
        f"- [Topics]({_href('topics.json')}): Scored taxonomy coverage and evidence passages",
        f"- [Citations]({_href('citations.json')}): Resolved internal and external citation graph",
        f"- [Entities]({_href('entities.json')}): Normalized people, organizations, systems, methods, and regulations",
        f"- [Glossary]({_href('glossary.json')}): Acronym definitions with source passages",
        f"- [Facts & Events]({_href('facts.json')}): Quantitative claims (`facts.json`) and dated timeline (`events.json`)",
        "",
    ]

    # Group deterministically by role, ordered by year descending then work_id ascending.
    by_role: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for w in valid_works:
        role = str(w.get("role") or "other").strip().lower() or "other"
        by_role[role].append(w)

    def _work_sort_key(w: Dict[str, Any]) -> Tuple[int, str]:
        iso, _ = _parse_issued_date(w.get("issued"))
        year = int(iso[:4]) if iso and iso[:4].isdigit() else 0
        return (-year, _work_id(w))

    role_order = ("report", "plan", "dataset", "presentation", "appendix", "other")
    sorted_roles = sorted(
        by_role.keys(),
        key=lambda r: (role_order.index(r) if r in role_order else len(role_order), r),
    )

    for role in sorted_roles:
        heading = role.replace("_", " ").title() + "s"
        lines += [f"## {heading}", ""]
        for w in sorted(by_role[role], key=_work_sort_key):
            wid = _work_id(w)
            title = _md_escape(str(w.get("title") or wid))
            link = str(w.get("URL") or "").strip() or _href(f"schema-org/{wid}.jsonld")
            iso, _ = _parse_issued_date(w.get("issued"))
            year_str = iso[:4] if iso else "n.d."
            number = str(w.get("number") or wid)
            summary = _first_abstract_sentence(w.get("abstract"))
            if not summary and w.get("keyword"):
                summary = "Keywords: " + ", ".join(str(k) for k in w["keyword"][:6])
            meta_tag = f"{number}, {year_str}"
            bullet = f"- [{title}]({link}) ({meta_tag})"
            if summary:
                bullet += f": {summary}"
            lines.append(bullet)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
