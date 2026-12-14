"""Export-time spill and leak scanner for static web exports.

Deterministic, zero-network defense-in-depth before files leave Clio for a
website or air-gap transfer. Checks:

1. Formal classification and handling banners (OUO, FOUO, CUI//, NOFORN,
   Distribution Statement B-F, Export Controlled / ITAR / ECCN, NDA banners)
   that should never appear in public passages or in a disclosure notice's
   cleared title/summary/topics.
2. Deployment-configured forbidden terms (``EXPORT_DENY_TERMS``: program
   codenames, contract numbers, counterparty names, facility identifiers).
3. Withheld controlled-source filenames accidentally referenced inside a
   cleared disclosure notice.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from config import settings

MAX_FINDINGS = 25

# Formal handling/control markings. Written to catch real banners and control
# caveats without flagging casual words like "secret" or "proprietary" alone.
_BANNER_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("TOP SECRET / SECRET banner", re.compile(r"\b(?:TOP\s+SECRET|SECRET\s*//|CONFIDENTIAL\s*//)\b", re.I)),
    ("NOFORN / dissemination caveat", re.compile(r"\b(?:NOFORN|REL\s+TO\s+[A-Z]{3}|ORCON|IMCON|PROPIN)\b")),
    ("Official Use Only (OUO/FOUO)", re.compile(r"\b(?:FOR\s+OFFICIAL\s+USE\s+ONLY|OFFICIAL\s+USE\s+ONLY|FOUO|OUO)\b", re.I)),
    ("Controlled Unclassified Information (CUI)", re.compile(r"\b(?:CONTROLLED\s+UNCLASSIFIED\s+INFORMATION|CUI\s*//|CUI\s*/\s*SP-)", re.I)),
    ("Distribution Statement B-F", re.compile(r"\bDISTRIBUTION\s+STATEMENT\s+[B-F]\b", re.I)),
    ("Export control marking (ITAR/EAR/ECCN)", re.compile(
        r"\b(?:EXPORT\s+CONTROLLED|ITAR\s+(?:CONTROLLED|RESTRICTED|DATA)|EAR99|ECCN\s+\d[A-E]\d{3}|USML\s+CATEGORY)\b", re.I)),
    ("NDA / Proprietary confidentiality banner", re.compile(
        r"\b(?:PROPRIETARY\s+AND\s+CONFIDENTIAL|CONFIDENTIAL\s+AND\s+PROPRIETARY|SUBJECT\s+TO\s+(?:AN?\s+)?NDA|NON-DISCLOSURE\s+AGREEMENT)\b", re.I)),
)


def configured_deny_terms() -> List[str]:
    """Forbidden terms from ``EXPORT_DENY_TERMS`` (comma or newline separated)."""
    raw = str(getattr(settings, "export_deny_terms", "") or "")
    parts = [p.strip() for p in re.split(r"[\n,]+", raw) if p.strip()]
    # Ignore 1-character entries to avoid matching everything.
    seen = set()
    terms: List[str] = []
    for term in parts:
        if len(term) < 2:
            continue
        key = term.casefold()
        if key not in seen:
            seen.add(key)
            terms.append(term)
    return terms


def _filename_stems(filenames: Iterable[str]) -> List[Tuple[str, str]]:
    """Meaningful normalized stems from withheld filenames: ``(original, stem)``."""
    out: List[Tuple[str, str]] = []
    seen = set()
    for name in filenames or ():
        stem = Path(str(name or "")).stem.strip()
        readable = re.sub(r"[-_]+", " ", stem).strip()
        for candidate in (stem, readable):
            if len(candidate) < 5:
                continue
            key = candidate.casefold()
            if key not in seen:
                seen.add(key)
                out.append((str(name), candidate))
    return out


def _term_pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(term)
    left = r"(?<!\w)" if re.match(r"\w", term[0]) else ""
    right = r"(?!\w)" if re.match(r"\w", term[-1]) else ""
    return re.compile(f"{left}{escaped}{right}", re.I)


def scan_text(
    text: str,
    *,
    where: str,
    deny_terms: Optional[List[str]] = None,
    withheld_filenames: Iterable[str] = (),
    check_banners: bool = True,
    limit: int = MAX_FINDINGS,
) -> List[Dict[str, str]]:
    """Scan one text string for spill signals."""
    if not text:
        return []
    findings: List[Dict[str, str]] = []
    seen = set()

    def add(kind: str, match: str, message: str) -> None:
        key = (kind, where, match.casefold())
        if key in seen or len(findings) >= limit:
            return
        seen.add(key)
        findings.append({"kind": kind, "where": where, "match": match, "message": message})

    if check_banners:
        for label, pattern in _BANNER_RULES:
            m = pattern.search(text)
            if m:
                add("marking_banner", m.group(0),
                    f"{where} contains a control marking ({label}: “{m.group(0)}”).")

    terms = configured_deny_terms() if deny_terms is None else deny_terms
    for term in terms:
        if len(findings) >= limit:
            break
        m = _term_pattern(term).search(text)
        if m:
            add("deny_term", m.group(0),
                f"{where} contains a blocked export term (“{term}”).")

    for orig, stem in _filename_stems(withheld_filenames):
        if len(findings) >= limit:
            break
        m = _term_pattern(stem).search(text)
        if m:
            add("withheld_filename", m.group(0),
                f"{where} references a withheld source's filename (“{orig}”).")

    return findings


def scan_disclosure(
    notice: Optional[Dict[str, Any]],
    *,
    withheld_filenames: Iterable[str] = (),
    deny_terms: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    """Scan a collection-level disclosure notice before approval or export.

    ``title``, ``summary`` and ``topics`` are scanned for formal banners,
    deny terms and withheld filenames. ``control_notice`` and
    ``access_instructions`` are allowed to name the control regime (e.g.
    "Export controlled"), so they are checked for deny terms and withheld
    filenames only.
    """
    if not notice:
        return []
    terms = configured_deny_terms() if deny_terms is None else deny_terms
    withheld = list(withheld_filenames or ())
    findings: List[Dict[str, str]] = []
    findings += scan_text(str(notice.get("title") or ""), where="Disclosure title",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=True)
    findings += scan_text(str(notice.get("summary") or ""), where="Disclosure summary",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=True)
    topics = notice.get("topics") or []
    if topics:
        findings += scan_text(", ".join(str(t) for t in topics), where="Disclosure topics",
                              deny_terms=terms, withheld_filenames=withheld, check_banners=True)
    findings += scan_text(str(notice.get("control_notice") or ""), where="Control notice",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=False)
    findings += scan_text(str(notice.get("access_instructions") or ""), where="Access instructions",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=False)
    if notice.get("show_release_reference") and notice.get("release_reference"):
        findings += scan_text(str(notice.get("release_reference") or ""), where="Release reference",
                              deny_terms=terms, withheld_filenames=withheld, check_banners=False)
    return findings[:MAX_FINDINGS]


def scan_export_content(
    passages: Iterable[Dict[str, Any]],
    documents: Iterable[Dict[str, Any]],
    *,
    disclosure: Optional[Dict[str, Any]] = None,
    withheld_filenames: Iterable[str] = (),
    deny_terms: Optional[List[str]] = None,
) -> List[Dict[str, str]]:
    """Scan everything about to be published in a static web export."""
    terms = configured_deny_terms() if deny_terms is None else deny_terms
    findings: List[Dict[str, str]] = []
    if disclosure:
        findings += scan_disclosure(disclosure, withheld_filenames=withheld_filenames, deny_terms=terms)
    doc_names: Dict[str, str] = {}
    for doc in documents or ():
        doc_id = doc.get("document_id") or doc.get("id") or ""
        name = doc.get("filename") or doc.get("name") or doc_id
        doc_names[doc_id] = name
        if len(findings) >= MAX_FINDINGS:
            break
        findings += scan_text(name, where=f"Source filename ({name})",
                              deny_terms=terms, check_banners=True, limit=MAX_FINDINGS - len(findings))
        title = doc.get("title") or ""
        if title and title != name and len(findings) < MAX_FINDINGS:
            findings += scan_text(title, where=f"Source title ({name})",
                                  deny_terms=terms, check_banners=True, limit=MAX_FINDINGS - len(findings))
    for p in passages or ():
        if len(findings) >= MAX_FINDINGS:
            break
        name = doc_names.get(p.get("document_id") or "", p.get("document_id") or "passage")
        page = p.get("page")
        loc = f"{name} (p. {page})" if page else name
        findings += scan_text(str(p.get("text") or ""), where=loc,
                              deny_terms=terms, check_banners=True, limit=MAX_FINDINGS - len(findings))
    return findings[:MAX_FINDINGS]
