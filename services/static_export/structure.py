"""Structured, non-overlapping passage builder for ``clio-static-record/1``.

Turns raw Clio chunks for canonical work renditions into structured passages:
- Strips overlapping text carried over from the previous passage (consumers
  reconstruct context via ``prev_id`` / ``next_id`` without paying double bytes).
- Classifies ``block_type`` (``body``, ``heading``, ``table``, ``figure_caption``,
  ``references``, ``toc``, ``front_matter``, ``disclaimer``, ``boilerplate``,
  ``acknowledgments``) and tracks ``section_path``.
- Scores passage quality (OCR noise, fragment length, boilerplate repetition
  across >= 3 distinct works) and computes a single authoritative ``searchable``
  flag so every downstream portal gets identical noise filtering.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAX_OVERLAP_CHARS = 340
MIN_OVERLAP_CHARS = 24
MIN_SEARCHABLE_CHARS = 45
BOILERPLATE_WORK_THRESHOLD = 3
MIN_QUALITY_SCORE = 0.55

_HEADING_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*|[A-Z]\.\d+)\s+[A-Z][^\n]{2,100}|[A-Z][A-Z0-9\s,&/-]{3,80})$"
)
_TOC_LINE_RE = re.compile(r"\.{4,}\s*\d+\s*$|^\s*(?:table\s+of\s+contents|contents|list\s+of\s+(?:figures|tables))\b", re.I)
_FIG_CAPTION_RE = re.compile(r"^\s*(?:Figure|Fig\.|Table)\s+\d+(?:[.-]\d+)*\s*[:.—-]", re.I)
_REF_HEADER_RE = re.compile(r"^\s*(?:\d+\.?\s+)?(?:references|bibliography|works\s+cited)\s*$", re.I)
_REF_ENTRY_RE = re.compile(r"^\s*(?:\[\d+\]|\d+\.\s+[A-Z][a-z]+,\s+[A-Z]\.)")
_ACK_RE = re.compile(r"^\s*(?:\d+\.?\s+)?acknowledg(?:e)?ments?\b", re.I)
_DISCLAIMER_RE = re.compile(
    r"\b(?:this\s+information\s+was\s+prepared\s+as\s+an\s+account\s+of\s+work\s+sponsored|"
    r"neither\s+the\s+united\s+states\s+government\s+nor\s+any\s+agency\s+thereof|"
    r"makes\s+any\s+warranty,\s+express\s+or\s+implied|"
    r"reference\s+herein\s+to\s+any\s+specific\s+commercial\s+product|"
    r"views\s+and\s+opinions\s+of\s+authors\s+expressed\s+herein)\b",
    re.I,
)
_FRONT_MATTER_RE = re.compile(
    r"\b(?:prepared\s+for\s+the\s+u\.?s\.?\s+department|national\s+laboratory\s+is\s+operated\s+by|"
    r"battelle\s+energy\s+alliance|contract\s+no\.|issn\s+\d|osti\.gov)\b",
    re.I,
)
_PIPE_TABLE_RE = re.compile(r"^.*\|.*\|.*$", re.M)


def strip_overlap(previous_text: str, current_text: str) -> str:
    """Remove leading overlap repeated from the tail of ``previous_text``."""
    if not previous_text or not current_text:
        return current_text
    tail = previous_text[-MAX_OVERLAP_CHARS:]
    head = current_text[:MAX_OVERLAP_CHARS]
    max_len = min(len(tail), len(head))
    # Exact suffix-prefix match (longest first)
    for size in range(max_len, MIN_OVERLAP_CHARS - 1, -1):
        if tail.endswith(head[:size]):
            remainder = current_text[size:].lstrip(" \t\r\n")
            return remainder if remainder else current_text
    # Fallback: match on whitespace-normalized tail words
    prev_words = tail.split()
    curr_words = current_text.split()
    max_w = min(len(prev_words), len(curr_words), 55)
    for w in range(max_w, 5, -1):
        if prev_words[-w:] == curr_words[:w]:
            joined = " ".join(curr_words[w:]).strip()
            return joined if joined else current_text
    return current_text


def _text_quality(text: str) -> float:
    """Heuristic 0.0–1.0 readability/OCR-quality score (pure stdlib, deterministic)."""
    s = (text or "").strip()
    if not s:
        return 0.0
    non_space = re.sub(r"\s+", "", s)
    if not non_space:
        return 0.0
    alpha = sum(1 for c in non_space if c.isalpha())
    printable = sum(1 for c in non_space if c.isprintable() and ord(c) < 0xFFFD)
    weird = sum(1 for c in non_space if c in "□■▪¤§¦~^`\\")
    alpha_ratio = alpha / len(non_space)
    weird_ratio = weird / len(non_space)
    words = re.findall(r"[A-Za-z]{2,}", s)
    word_density = len(words) / max(1, len(s.split()))
    score = 0.55 * min(1.0, alpha_ratio / 0.65) + 0.35 * min(1.0, word_density / 0.6) + 0.10 * (printable / len(non_space))
    score -= min(0.6, weird_ratio * 4.0)
    if len(non_space) < MIN_SEARCHABLE_CHARS:
        score *= len(non_space) / float(MIN_SEARCHABLE_CHARS)
    return round(max(0.0, min(1.0, score)), 3)


def _boilerplate_signature(text: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()
    if len(norm) < 60:
        return ""
    return hashlib.sha1(norm[:260].encode("utf-8")).hexdigest()


def _detect_block_type(text: str, page: int, in_references: bool) -> Tuple[str, Optional[str]]:
    """Return ``(block_type, heading_text_if_any)``."""
    stripped = (text or "").strip()
    if not stripped:
        return "boilerplate", None
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    first = lines[0] if lines else ""

    if _DISCLAIMER_RE.search(stripped):
        return "disclaimer", None

    toc_hits = sum(1 for ln in lines if _TOC_LINE_RE.search(ln))
    if toc_hits >= 2 or (toc_hits == 1 and len(lines) <= 4):
        return "toc", None

    if _REF_HEADER_RE.match(first):
        return "references", "References"

    if in_references and (len(lines) >= 2 and sum(1 for ln in lines if _REF_ENTRY_RE.match(ln)) >= 1):
        return "references", None

    if _ACK_RE.match(first) and len(stripped) < 1600:
        return "acknowledgments", "Acknowledgments"

    if _FIG_CAPTION_RE.match(first) and len(stripped) < 420:
        return "figure_caption", None

    if len(_PIPE_TABLE_RE.findall(stripped)) >= 2:
        return "table", None

    if page <= 2 and _FRONT_MATTER_RE.search(stripped) and len(stripped) < 1200:
        return "front_matter", None

    if len(lines) == 1 and len(first) <= 105 and _HEADING_RE.match(first):
        return "heading", first

    # Check if the first line of a body passage is a section heading.
    heading = first if (len(lines) >= 2 and len(first) <= 95 and _HEADING_RE.match(first)) else None
    return "body", heading


def build_structured_passages(
    work_chunks: Dict[str, List[Dict[str, Any]]],
    rendition_by_work: Dict[str, str],
    *,
    redact_pii: bool = False,
) -> Tuple[Dict[str, List[Dict[str, Any]]], int]:
    """Build structured, zero-overlap passages per work and flag cross-work boilerplate.

    ``work_chunks`` maps ``work_id`` -> ordered raw chunk dicts
    (``{id, chunk_id, document_id, page_number, text, vector_row_idx}``).
    Returns ``(passages_by_work, pii_redacted_passages_count)``.
    """
    from services.static_export.spill_check import redact_pii_text

    raw_by_work: Dict[str, List[Dict[str, Any]]] = {}
    sig_works: Dict[str, set] = {}
    pii_redacted_count = 0

    for wid in sorted(work_chunks.keys()):
        chunks = work_chunks[wid]
        rend_id = rendition_by_work.get(wid, "")
        out: List[Dict[str, Any]] = []
        prev_raw = ""
        char_cursor = 0
        page_ordinals: Counter = Counter()
        section_path: List[str] = []
        in_refs = False

        for ch in chunks:
            raw_text = str(ch.get("text") or "").strip()
            if not raw_text:
                continue
            deduped = strip_overlap(prev_raw, raw_text)
            prev_raw = raw_text

            if redact_pii:
                deduped, n_redacted = redact_pii_text(deduped)
                if n_redacted:
                    pii_redacted_count += 1

            page = int(ch.get("page_number") or ch.get("page") or 1)
            block_type, heading = _detect_block_type(deduped, page, in_refs)
            if block_type == "references":
                in_refs = True
            if heading:
                # Keep top-2 heading hierarchy cleanly.
                if re.match(r"^\d+\.\d+", heading) and section_path:
                    section_path = [section_path[0], heading]
                else:
                    section_path = [heading]

            page_ordinals[page] += 1
            pid = f"{wid}/p{page:02d}/{page_ordinals[page]:03d}"
            start = char_cursor
            end = start + len(deduped)
            char_cursor = end + 1

            q_score = _text_quality(deduped)
            sig = _boilerplate_signature(deduped)
            if sig:
                sig_works.setdefault(sig, set()).add(wid)

            out.append({
                "id": pid,
                "work_id": wid,
                "rendition_id": rend_id,
                "document_id": ch.get("document_id") or "",
                "source_chunk_id": ch.get("chunk_id") or "",
                "source_vector_row": ch.get("vector_row_idx"),
                "page_start": page,
                "page_end": page,
                "char_start": start,
                "char_end": end,
                "prev_id": None,
                "next_id": None,
                "section_path": list(section_path),
                "block_type": block_type,
                "quality": {"score": q_score, "ocr_confidence": ch.get("ocr_confidence"), "boilerplate_docs": 1},
                "language": "en",
                "searchable": True,
                "vector_row": None,
                "text": deduped,
                "_sig": sig,
            })

        # Wire prev_id / next_id links across the work.
        for i, p in enumerate(out):
            if i > 0:
                p["prev_id"] = out[i - 1]["id"]
            if i + 1 < len(out):
                p["next_id"] = out[i + 1]["id"]
        raw_by_work[wid] = out

    # Cross-work boilerplate pass & authoritative `searchable` flag.
    non_searchable_blocks = {"toc", "disclaimer", "boilerplate", "references"}
    for wid, plist in raw_by_work.items():
        for p in plist:
            sig = p.pop("_sig", "")
            bp_docs = len(sig_works.get(sig, ())) if sig else 1
            p["quality"]["boilerplate_docs"] = bp_docs
            if bp_docs >= BOILERPLATE_WORK_THRESHOLD and p["block_type"] == "body":
                p["block_type"] = "boilerplate"
            non_space_len = len(re.sub(r"\s+", "", p["text"]))
            p["searchable"] = bool(
                p["block_type"] not in non_searchable_blocks
                and non_space_len >= MIN_SEARCHABLE_CHARS
                and p["quality"]["score"] >= MIN_QUALITY_SCORE
            )

    return raw_by_work, pii_redacted_count
