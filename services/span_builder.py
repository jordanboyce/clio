"""Deterministic CitationSpan & PDF bounding-box coordinate builder (Clio Core).

For every indexed chunk, produces a content-addressed ``citation_spans`` record:
  - ``citation_id``: deterministic ``cit_<sha256[:16]>`` over ``doc_sha256:page:char_start:char_end``
  - ``char_start`` / ``char_end``: exact character offsets within the source page text
  - ``section_path``: inferred via registered ``services.adapters.adapter_registry``
  - ``block_type``: ``paragraph`` | ``heading`` | ``table`` | ``formula`` | ``pra_record``
  - ``extracted_tags``: normalized domain identifiers from registered adapters
  - ``bbox``: PDF page-relative bounding boxes (top-left origin, matching rendered PNG previews)
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.adapters import adapter_registry
from services.traceability_store import excerpt_sha256, make_citation_id

logger = logging.getLogger(__name__)

_WORD_NORM_RE = re.compile(r"[a-z0-9]+")
_TABLE_LINE_RE = re.compile(r"(?:\|.*\|)|(?:\S+\s{3,}\S+\s{3,}\S+)")
_FORMULA_RE = re.compile(
    r"(?:\b(?:lambda|λ|beta|β|alpha|α|P\s*\(|F\s*\(|Q\s*\()\s*[^=\n]{0,30}=\s*[^\n]{1,60})"
    r"|(?:1\s*[-−]\s*e\s*\^?\s*\(?[-−]?λ)",
    re.IGNORECASE,
)


def _norm_tokens(text: str) -> List[str]:
    return _WORD_NORM_RE.findall((text or "").lower())


def _infer_block_type(text: str, *, is_pra: bool = False) -> str:
    if is_pra:
        return "pra_record"
    if not text or not text.strip():
        return "paragraph"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    table_lines = sum(1 for ln in lines if _TABLE_LINE_RE.search(ln))
    if table_lines >= 2 or (lines and lines[0].lower().startswith("table ")):
        return "table"
    if _FORMULA_RE.search(text):
        return "formula"
    if len(lines) == 1 and len(lines[0]) <= 100 and not lines[0].endswith("."):
        return "heading"
    return "paragraph"


def _locate_char_offsets(page_text: str, chunk_text: str, search_from: int = 0) -> Tuple[int, int]:
    """Find ``(char_start, char_end)`` of ``chunk_text`` inside ``page_text``."""
    if not page_text:
        return 0, len(chunk_text or "")
    needle = (chunk_text or "").strip()
    if not needle:
        return max(0, search_from), max(0, search_from)

    pos = page_text.find(needle, max(0, search_from))
    if pos != -1:
        return pos, pos + len(needle)

    # When continuous chunking prepends a carried heading line, match from the second line.
    if "\n" in needle:
        body = needle.split("\n", 1)[1].strip()
        if body:
            pos = page_text.find(body, max(0, search_from))
            if pos == -1:
                pos = page_text.find(body)
            if pos != -1:
                return pos, pos + len(body)

    # Fallback: match first 64 chars anywhere on the page
    prefix = needle[:64]
    pos = page_text.find(prefix, max(0, search_from))
    if pos == -1:
        pos = page_text.find(prefix)
    if pos != -1:
        return pos, min(len(page_text), pos + len(needle))

    start = min(max(0, search_from), len(page_text))
    return start, min(len(page_text), start + len(needle))


def _extract_pdf_page_words(pdf_path: Path) -> Dict[int, Tuple[float, float, List[Dict[str, Any]]]]:
    """Extract per-page word coordinates ``page_num -> (page_w, page_h, words)`` with pdfplumber."""
    out: Dict[int, Tuple[float, float, List[Dict[str, Any]]]] = {}
    try:
        import pdfplumber
    except Exception:  # noqa: BLE001
        return out

    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                try:
                    pw = float(page.width or 612.0)
                    ph = float(page.height or 792.0)
                    raw_words = page.extract_words(keep_blank_chars=False, use_text_flow=True) or []
                    words = []
                    for w in raw_words:
                        toks = _norm_tokens(w.get("text", ""))
                        if not toks:
                            continue
                        words.append({
                            "tok": toks[0],
                            "all_toks": toks,
                            "x0": float(w.get("x0", 0.0)),
                            "y0": float(w.get("top", 0.0)),
                            "x1": float(w.get("x1", 0.0)),
                            "y1": float(w.get("bottom", 0.0)),
                        })
                    out[page_num] = (pw, ph, words)
                except Exception as exc:  # noqa: BLE001 - isolate bad PDF page
                    logger.debug("Skipping PDF word coords for %s p.%d: %s", pdf_path.name, page_num, exc)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not extract PDF word boxes for %s: %s", pdf_path.name, exc)
    return out


def _match_chunk_bbox(
    page_num: int,
    chunk_text: str,
    page_word_info: Optional[Tuple[float, float, List[Dict[str, Any]]]],
) -> Optional[List[Dict[str, Any]]]:
    """Compute tight PDF bounding box(es) for ``chunk_text`` against extracted page words."""
    if not page_word_info:
        return None
    page_w, page_h, words = page_word_info
    if not words or page_w <= 0 or page_h <= 0:
        return None

    chunk_toks = _norm_tokens(chunk_text)
    if not chunk_toks:
        return None

    # Flatten page words to normalized token sequence with word index pointers
    flat_toks: List[str] = []
    flat_word_idx: List[int] = []
    for idx, w in enumerate(words):
        for t in w["all_toks"]:
            flat_toks.append(t)
            flat_word_idx.append(idx)

    n = len(flat_toks)
    m = len(chunk_toks)
    if n == 0:
        return None

    # Anchor on the best matching start window (first 6 tokens, falling back to first 3, or any line anchor)
    best_start: Optional[int] = None
    best_hits = 0
    window = min(6, m)
    anchor_sets = [chunk_toks[:window]]
    if "\n" in (chunk_text or ""):
        second_line_toks = _norm_tokens(chunk_text.split("\n", 1)[1])
        if second_line_toks:
            anchor_sets.append(second_line_toks[:min(6, len(second_line_toks))])

    for anchor in anchor_sets:
        if not anchor:
            continue
        first = anchor[0]
        alen = len(anchor)
        for i in range(n):
            if flat_toks[i] != first:
                continue
            hits = sum(1 for k in range(min(alen, n - i)) if flat_toks[i + k] == anchor[k])
            if hits > best_hits:
                best_hits = hits
                best_start = i
                if hits == alen:
                    break
        if best_hits >= min(3, alen):
            break

    if best_start is None or best_hits == 0:
        return None

    # Extend span across matched tokens up to chunk length
    end_idx = min(n - 1, best_start + max(m - 1, 0))
    # Trim trailing overshoot by finding the last matching anchor from the tail of chunk_toks
    tail = chunk_toks[-min(4, m):]
    if tail:
        search_lo = best_start
        search_hi = min(n, best_start + m + 12)
        for j in range(search_hi - 1, search_lo - 1, -1):
            if flat_toks[j] == tail[-1]:
                end_idx = j
                break

    w_indices = sorted(set(flat_word_idx[best_start:end_idx + 1]))
    matched_words = [words[i] for i in w_indices]
    if not matched_words:
        return None

    # Merge into clean vertical band / enclosing box (clamped to page bounds)
    x0 = max(0.0, min(w["x0"] for w in matched_words))
    y0 = max(0.0, min(w["y0"] for w in matched_words))
    x1 = min(page_w, max(w["x1"] for w in matched_words))
    y1 = min(page_h, max(w["y1"] for w in matched_words))

    return [{
        "page": int(page_num),
        "x0": round(x0, 2),
        "y0": round(y0, 2),
        "x1": round(x1, 2),
        "y1": round(y1, 2),
        "page_w": round(page_w, 2),
        "page_h": round(page_h, 2),
    }]


def build_citation_spans(
    *,
    document_id: str,
    doc_sha256: str,
    chunks: Sequence[Any],
    page_texts: Optional[Dict[int, str]] = None,
    pdf_path: Optional[Path] = None,
    source_format: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Build deterministic ``citation_spans`` rows for all chunks of one document."""
    is_pra = (source_format or "").startswith("pra")
    page_words: Dict[int, Tuple[float, float, List[Dict[str, Any]]]] = {}
    if pdf_path and Path(pdf_path).is_file() and (source_format == "pdf" or str(pdf_path).lower().endswith(".pdf")):
        page_words = _extract_pdf_page_words(Path(pdf_path))

    spans: List[Dict[str, Any]] = []
    cursors: Dict[int, int] = {}
    current_section: Optional[str] = None
    seen_cids: set[str] = set()

    for chunk in chunks:
        chunk_id = chunk.chunk_id if hasattr(chunk, "chunk_id") else chunk["chunk_id"]
        page_num = int(chunk.page_number if hasattr(chunk, "page_number") else chunk["page_number"])
        text = str(chunk.text if hasattr(chunk, "text") else chunk["text"])
        page_text = (page_texts or {}).get(page_num, "")

        char_start, char_end = _locate_char_offsets(page_text, text, cursors.get(page_num, 0))
        cursors[page_num] = max(cursors.get(page_num, 0), char_start + 1)

        current_section = adapter_registry.infer_section_path(text, current_section)
        tags = adapter_registry.extract_all_tags(text)
        block_type = _infer_block_type(text, is_pra=is_pra)
        bbox = _match_chunk_bbox(page_num, text, page_words.get(page_num))

        # Ensure unique deterministic citation_id even if two identical overlapping slices share offsets
        cid = make_citation_id(doc_sha256, page_num, char_start, char_end)
        salt = 0
        while cid in seen_cids:
            salt += 1
            cid = make_citation_id(f"{doc_sha256}:{chunk_id}:{salt}", page_num, char_start, char_end)
        seen_cids.add(cid)

        spans.append({
            "citation_id": cid,
            "document_id": document_id,
            "chunk_id": chunk_id,
            "doc_sha256": doc_sha256,
            "page_number": page_num,
            "section_path": current_section,
            "block_type": block_type,
            "char_start": char_start,
            "char_end": char_end,
            "bbox": bbox,
            "extracted_tags": tags,
            "excerpt_text": text,
            "excerpt_sha256": excerpt_sha256(text),
        })
    return spans
