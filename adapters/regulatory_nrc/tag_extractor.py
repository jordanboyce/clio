"""Clean-room nuclear regulatory & engineering identifier / section extractors.

Extracts first-class technical identifiers (10 CFR citations, NUREG/CR report
numbers, UFSAR/Tech Spec sections, plant equipment/valve tags like MOV-101A,
EDG-1B, AFW-P-1A) and structural section paths for exact lexical boosting
alongside dense embeddings.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

# Regulatory & licensing citations
_CFR_RE = re.compile(
    r"\b10\s*CFR\s*\d+(?:\.\d+[a-z]?)(?:\([a-z0-9]+\))*",
    re.IGNORECASE,
)
_NUREG_RE = re.compile(
    r"\bNUREG(?:/[A-Z]{2})?-\d{4}(?:\s*,?\s*(?:Rev\.?\s*\d+|Vol\.?\s*\d+|Supp\.?\s*\d+))?",
    re.IGNORECASE,
)
_REG_GUIDE_RE = re.compile(r"\b(?:RG|Reg(?:ulatory)?\.?\s*Guide)\s*\d+\.\d+\b", re.IGNORECASE)
_NEI_EPRI_RE = re.compile(r"\b(?:NEI|EPRI|WCAP|NEDO|INL/EXT)[-\s]?\d{2,6}(?:-[A-Z0-9]+)*\b", re.IGNORECASE)
_UFSAR_SEC_RE = re.compile(
    r"\b(?:U?FSAR|TS|Tech(?:nical)?\s*Spec(?:ification)?s?)\s*(?:Section|Sec\.?|LCO|SR)?\s*\d+(?:\.\d+){1,4}\b",
    re.IGNORECASE,
)
_LCO_SR_RE = re.compile(r"\b(?:LCO|SR)\s*\d+\.\d+(?:\.\d+){0,3}\b", re.IGNORECASE)

# Plant equipment / valve / component tags (MOV-101A, EDG-1B, AFW-MDP-A, AOV-204, RCP-1A, etc.)
_EQUIP_TAG_RE = re.compile(
    r"\b(?:MOV|AOV|SOV|POV|CV|RV|SV|XV|EDG|DG|AFW|HPI|LPI|CS|CCW|SW|RCP|RHR|SI|CVCS|SG|PZR|MSIV|PORV|MDP|TDP|DDP)"
    r"[-_][A-Z0-9]{1,6}(?:[-_][A-Z0-9]{1,6}){0,3}\b"
)

# Hierarchical heading / section patterns for section_path inference
_SECTION_HEADING_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(10\s*CFR\s*\d+(?:\.\d+[a-z]?)(?:\([a-z0-9]+\))*[^\n]{0,80})", re.IGNORECASE),
    re.compile(r"^\s*((?:U?FSAR|Tech(?:nical)?\s*Spec(?:ification)?s?)\s+(?:Section\s+)?\d+(?:\.\d+){0,4}[^\n]{0,80})", re.IGNORECASE),
    re.compile(r"^\s*((?:Table|Figure|Appendix)\s+[A-Z0-9]+(?:[-.][A-Z0-9]+)*[^\n]{0,80})", re.IGNORECASE),
    re.compile(r"^\s*((?:Section\s+)?\d+(?:\.\d+){1,4}\s+[A-Z][^\n]{2,80})"),
    re.compile(r"^\s*((?:LCO|SR)\s+\d+\.\d+(?:\.\d+)*[^\n]{0,80})", re.IGNORECASE),
)

_TABLE_LINE_RE = re.compile(r"(?:\|.*\|)|(?:\S+\s{3,}\S+\s{3,}\S+)")
_FORMULA_RE = re.compile(
    r"(?:\b(?:lambda|λ|beta|β|alpha|α|P\s*\(|F\s*\(|Q\s*\()\s*[^=\n]{0,30}=\s*[^\n]{1,60})"
    r"|(?:1\s*[-−]\s*e\s*\^?\s*\(?[-−]?λ)",
    re.IGNORECASE,
)


def extract_regulatory_and_equipment_tags(text: str) -> List[str]:
    """Extract normalized regulatory citations and equipment/valve tags from ``text``."""
    if not text:
        return []
    found: List[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        cleaned = " ".join(raw.strip().split())
        if not cleaned:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            found.append(cleaned)

    for pattern in (_CFR_RE, _NUREG_RE, _REG_GUIDE_RE, _NEI_EPRI_RE, _UFSAR_SEC_RE, _LCO_SR_RE, _EQUIP_TAG_RE):
        for match in pattern.finditer(text):
            _add(match.group(0))
    return found


def infer_regulatory_section_path(text: str, current_path: Optional[str] = None) -> Optional[str]:
    """Extract the most specific section/table header in ``text``."""
    if not text:
        return current_path
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    best: Optional[str] = None
    for ln in lines[:8]:
        if len(ln) > 140:
            continue
        for pat in _SECTION_HEADING_PATTERNS:
            m = pat.match(ln)
            if m:
                best = " ".join(m.group(1).split())
                break
        if best:
            break
    if best:
        if current_path and best.lower().startswith("table ") and " > " not in best:
            parent = current_path.split(" > ")[0]
            if parent.lower() != best.lower():
                return f"{parent} > {best}"
        return best
    return current_path


def classify_block_type(text: str, *, is_pra: bool = False) -> str:
    """Classify a chunk's structural block type for ``citation_spans.block_type``."""
    if is_pra:
        return "pra_record"
    if not text or not text.strip():
        return "paragraph"
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) == 1 and len(lines[0]) <= 120:
        for pat in _SECTION_HEADING_PATTERNS:
            if pat.match(lines[0]):
                return "heading"
    table_lines = sum(1 for ln in lines if _TABLE_LINE_RE.search(ln))
    if table_lines >= 2 or (lines and lines[0].lower().startswith("table ")):
        return "table"
    if _FORMULA_RE.search(text):
        return "formula"
    return "paragraph"


def infer_regulatory_doc_type(filename: str, sample_text: str = "") -> Optional[str]:
    """Classify public nuclear regulatory / engineering document types from filename & header text."""
    fn = (filename or "").lower()
    head = (sample_text or "")[:1500].lower()
    if "nureg" in fn or "nureg/" in head or "nureg-" in head:
        return "nureg"
    if "10cfr" in fn or "10_cfr" in fn or "10-cfr" in fn or "10 cfr " in head:
        return "cfr"
    if "ufsar" in fn or "fsar" in fn or "updated final safety analysis report" in head:
        return "ufsar"
    if "tech_spec" in fn or "techspec" in fn or "technical specification" in head:
        return "tech_spec"
    if "calc" in fn or "calculation" in head:
        return "calc_note"
    if "eop" in fn or "proc" in fn or "surveillance" in fn:
        return "procedure"
    return None
