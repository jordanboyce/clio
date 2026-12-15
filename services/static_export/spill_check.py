"""Export-time spill and personal-data scanner for static web exports.

Deterministic, zero-network defense-in-depth before files leave Clio for a
website or air-gap transfer. Checks:

1. Formal classification and handling banners (OUO, FOUO, CUI//, NOFORN,
   Distribution Statement B-F, Export Controlled / ITAR / ECCN, NDA banners).
2. Deployment-configured forbidden terms (``EXPORT_DENY_TERMS``).
3. Withheld controlled-source filenames accidentally referenced inside a
   cleared disclosure notice.
4. Personal data (email addresses, phone numbers, US street addresses, SSNs)
   via ``services/pii_detector.py``'s built-in regex engine (plus street
   address detection), controllable per export profile as ``block``,
   ``redact``, or ``off``.

Every finding carries a content-addressed ``finding_id`` (rule + document +
page + normalized text SHA-256) and a ``context_hint`` (``header_footer_banner``,
``repeated_banner``, or ``inline_prose``) to explain severity to a reviewer.
Context hints NEVER auto-clear a finding; fail-closed stays the default.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from config import settings

MAX_FINDINGS = 25
MAX_FULL_SCAN_FINDINGS = 250

# Formal handling/control markings: (rule_id, human_label, compiled_regex)
_BANNER_RULES: Tuple[Tuple[str, str, re.Pattern[str]], ...] = (
    ("banner.secret", "TOP SECRET / SECRET banner",
     re.compile(r"\b(?:TOP\s+SECRET|SECRET\s*//|CONFIDENTIAL\s*//)\b", re.I)),
    ("banner.noforn", "NOFORN / dissemination caveat",
     re.compile(r"\b(?:NOFORN|REL\s+TO\s+[A-Z]{3}|ORCON|IMCON|PROPIN)\b")),
    ("banner.ouo", "Official Use Only (OUO/FOUO)",
     re.compile(r"\b(?:FOR\s+OFFICIAL\s+USE\s+ONLY|OFFICIAL\s+USE\s+ONLY|FOUO|OUO)\b", re.I)),
    ("banner.cui", "Controlled Unclassified Information (CUI)",
     re.compile(r"\b(?:CONTROLLED\s+UNCLASSIFIED\s+INFORMATION|CUI\s*//|CUI\s*/\s*SP-)", re.I)),
    ("banner.dist_bf", "Distribution Statement B-F",
     re.compile(r"\bDISTRIBUTION\s+STATEMENT\s+[B-F]\b", re.I)),
    ("banner.export_control", "Export control marking (ITAR/EAR/ECCN)",
     re.compile(r"\b(?:EXPORT\s+CONTROLLED|ITAR\s+(?:CONTROLLED|RESTRICTED|DATA)|EAR99|ECCN\s+\d[A-E]\d{3}|USML\s+CATEGORY)\b", re.I)),
    ("banner.nda", "NDA / Proprietary confidentiality banner",
     re.compile(r"\b(?:PROPRIETARY\s+AND\s+CONFIDENTIAL|CONFIDENTIAL\s+AND\s+PROPRIETARY|SUBJECT\s+TO\s+(?:AN?\s+)?NDA|NON-DISCLOSURE\s+AGREEMENT)\b", re.I)),
)

# Personal data rules (always available with zero optional deps).
_PII_RULES: Tuple[Tuple[str, str, str, re.Pattern[str]], ...] = (
    ("pii.email", "Email address", "[REDACTED:EMAIL]",
     re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("pii.phone", "Phone number", "[REDACTED:PHONE]",
     re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\w)")),
    ("pii.ssn", "US Social Security number", "[REDACTED:SSN]",
     re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    ("pii.address", "Street address", "[REDACTED:ADDRESS]",
     re.compile(
         r"\b\d{1,5}\s+(?:[NSEW]\.?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}\s+"
         r"(?:Street|St\.|Avenue|Ave\.|Road|Rd\.|Boulevard|Blvd\.|Drive|Dr\.|Lane|Ln\.|Court|Ct\.|Way|Parkway|Pkwy\.)\b"
     )),
)


def normalized_text_hash(text: str) -> str:
    """Stable SHA-256 over whitespace-normalized text (used for clearance lapse)."""
    norm = " ".join((text or "").split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def make_finding_id(rule_id: str, document_id: str, page: Optional[int], text_sha256: str) -> str:
    """Content-addressed finding ID that changes automatically if text or rule changes."""
    key = f"{rule_id}|{document_id or ''}|{page if page is not None else ''}|{text_sha256}"
    return "fnd_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _classify_context(text: str, start: int, end: int, matched: str) -> str:
    """Classify match context for reviewer explanation ONLY (never auto-clears)."""
    total = max(1, len(text))
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end].strip()

    is_edge = (start / total) <= 0.12 or (end / total) >= 0.88
    is_short_banner_line = len(line) <= max(len(matched) + 24, 64) and (
        line.isupper() or matched.isupper() or "//" in line
    )
    if is_edge or is_short_banner_line:
        return "header_footer_banner"
    return "inline_prose"


def redact_pii_text(text: str) -> Tuple[str, int]:
    """Deterministically redact personal data spans with visible placeholders.

    Returns ``(redacted_text, replacement_count)``.
    """
    if not text:
        return text, 0
    total_count = 0
    out = text
    for _rule_id, _label, placeholder, pattern in _PII_RULES:
        out, n = pattern.subn(placeholder, out)
        total_count += n
    return out, total_count


def configured_deny_terms() -> List[str]:
    """Forbidden terms from ``EXPORT_DENY_TERMS`` (comma or newline separated)."""
    raw = str(getattr(settings, "export_deny_terms", "") or "")
    parts = [p.strip() for p in re.split(r"[\n,]+", raw) if p.strip()]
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
    document_id: str = "",
    page: Optional[int] = None,
    passage_id: str = "",
    deny_terms: Optional[List[str]] = None,
    withheld_filenames: Iterable[str] = (),
    check_banners: bool = True,
    check_pii: bool = False,
    limit: int = MAX_FINDINGS,
) -> List[Dict[str, Any]]:
    """Scan one text string for spill and (optionally) personal-data signals."""
    if not text:
        return []
    findings: List[Dict[str, Any]] = []
    seen = set()
    t_hash = normalized_text_hash(text)

    def add(
        kind: str,
        rule_id: str,
        match: str,
        message: str,
        *,
        start: int = 0,
        end: int = 0,
        context_hint: Optional[str] = None,
    ) -> None:
        key = (kind, rule_id, where, match.casefold())
        if key in seen or len(findings) >= limit:
            return
        seen.add(key)
        ctx = context_hint or _classify_context(text, start, end, match)
        fid = make_finding_id(rule_id, document_id or where, page, t_hash)
        item: Dict[str, Any] = {
            "finding_id": fid,
            "rule_id": rule_id,
            "kind": kind,
            "where": where,
            "document_id": document_id,
            "page": page,
            "passage_id": passage_id,
            "text_sha256": t_hash,
            "context_hint": ctx,
            "match": match,
            "message": message,
        }
        findings.append(item)

    if check_banners:
        for rule_id, label, pattern in _BANNER_RULES:
            m = pattern.search(text)
            if m:
                add(
                    "marking_banner",
                    rule_id,
                    m.group(0),
                    f"{where} contains a control marking ({label}: “{m.group(0)}”).",
                    start=m.start(),
                    end=m.end(),
                )

    if check_pii:
        for rule_id, label, _placeholder, pattern in _PII_RULES:
            if len(findings) >= limit:
                break
            m = pattern.search(text)
            if m:
                # Mask the preview value slightly in message while keeping rule clear.
                raw_match = m.group(0)
                add(
                    "pii",
                    rule_id,
                    raw_match,
                    f"{where} contains personal data ({label}).",
                    start=m.start(),
                    end=m.end(),
                    context_hint="personal_data",
                )

    terms = configured_deny_terms() if deny_terms is None else deny_terms
    for term in terms:
        if len(findings) >= limit:
            break
        m = _term_pattern(term).search(text)
        if m:
            add(
                "deny_term",
                f"deny_term.{term.casefold()}",
                m.group(0),
                f"{where} contains a blocked export term (“{term}”).",
                start=m.start(),
                end=m.end(),
            )

    for orig, stem in _filename_stems(withheld_filenames):
        if len(findings) >= limit:
            break
        m = _term_pattern(stem).search(text)
        if m:
            add(
                "withheld_filename",
                "withheld_filename",
                m.group(0),
                f"{where} references a withheld source's filename (“{orig}”).",
                start=m.start(),
                end=m.end(),
                context_hint="withheld_reference",
            )

    return findings


def scan_disclosure(
    notice: Optional[Dict[str, Any]],
    *,
    withheld_filenames: Iterable[str] = (),
    deny_terms: Optional[List[str]] = None,
    check_pii: bool = False,
) -> List[Dict[str, Any]]:
    """Scan a collection-level disclosure notice before approval or export."""
    if not notice:
        return []
    terms = configured_deny_terms() if deny_terms is None else deny_terms
    withheld = list(withheld_filenames or ())
    findings: List[Dict[str, Any]] = []
    findings += scan_text(str(notice.get("title") or ""), where="Disclosure title",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=True, check_pii=check_pii)
    findings += scan_text(str(notice.get("summary") or ""), where="Disclosure summary",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=True, check_pii=check_pii)
    topics = notice.get("topics") or []
    if topics:
        findings += scan_text(", ".join(str(t) for t in topics), where="Disclosure topics",
                              deny_terms=terms, withheld_filenames=withheld, check_banners=True, check_pii=check_pii)
    findings += scan_text(str(notice.get("control_notice") or ""), where="Control notice",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=False, check_pii=False)
    findings += scan_text(str(notice.get("access_instructions") or ""), where="Access instructions",
                          deny_terms=terms, withheld_filenames=withheld, check_banners=False, check_pii=False)
    if notice.get("show_release_reference") and notice.get("release_reference"):
        findings += scan_text(str(notice.get("release_reference") or ""), where="Release reference",
                              deny_terms=terms, withheld_filenames=withheld, check_banners=False, check_pii=False)
    return findings[:MAX_FINDINGS]


def scan_export_content(
    passages: Iterable[Dict[str, Any]],
    documents: Iterable[Dict[str, Any]],
    *,
    disclosure: Optional[Dict[str, Any]] = None,
    withheld_filenames: Iterable[str] = (),
    deny_terms: Optional[List[str]] = None,
    check_pii: bool = False,
    limit: int = MAX_FULL_SCAN_FINDINGS,
) -> List[Dict[str, Any]]:
    """Scan everything about to be published in a static web export.

    Also upgrades findings where the same banner rule hits ``>= 3`` distinct
    pages of the same document to ``context_hint="repeated_banner"``.
    """
    terms = configured_deny_terms() if deny_terms is None else deny_terms
    findings: List[Dict[str, Any]] = []
    if disclosure:
        findings += scan_disclosure(
            disclosure, withheld_filenames=withheld_filenames, deny_terms=terms, check_pii=check_pii
        )
    doc_names: Dict[str, str] = {}
    for doc in documents or ():
        doc_id = doc.get("document_id") or doc.get("id") or ""
        name = doc.get("filename") or doc.get("name") or doc_id
        doc_names[doc_id] = name
        if len(findings) >= limit:
            break
        findings += scan_text(
            name,
            where=f"Source filename ({name})",
            document_id=doc_id,
            deny_terms=terms,
            check_banners=True,
            check_pii=check_pii,
            limit=limit - len(findings),
        )
        title = doc.get("title") or ""
        if title and title != name and len(findings) < limit:
            findings += scan_text(
                title,
                where=f"Source title ({name})",
                document_id=doc_id,
                deny_terms=terms,
                check_banners=True,
                check_pii=check_pii,
                limit=limit - len(findings),
            )

    for p in passages or ():
        if len(findings) >= limit:
            break
        doc_id = str(p.get("document_id") or p.get("work_id") or "")
        name = doc_names.get(doc_id, doc_id or "passage")
        page = p.get("page") if p.get("page") is not None else p.get("page_start")
        loc = f"{name} (p. {page})" if page else name
        findings += scan_text(
            str(p.get("text") or ""),
            where=loc,
            document_id=doc_id,
            page=page,
            passage_id=str(p.get("id") or ""),
            deny_terms=terms,
            check_banners=True,
            check_pii=check_pii,
            limit=limit - len(findings),
        )

    # Upgrade repeated banners (>=3 pages of same document for same banner rule).
    page_hits: Dict[Tuple[str, str], set] = {}
    for f in findings:
        if f.get("kind") == "marking_banner" and f.get("document_id"):
            page_hits.setdefault((f["document_id"], f["rule_id"]), set()).add(f.get("page"))
    for f in findings:
        if f.get("kind") == "marking_banner" and len(page_hits.get((f.get("document_id", ""), f["rule_id"]), ())) >= 3:
            f["context_hint"] = "repeated_banner"

    # Sort highest-risk banners first, inline prose last, deterministically.
    rank = {"repeated_banner": 0, "header_footer_banner": 1, "withheld_reference": 2, "personal_data": 3, "inline_prose": 4}
    findings.sort(key=lambda f: (rank.get(f.get("context_hint", ""), 5), f.get("where", ""), f.get("finding_id", "")))
    return findings[:limit]
