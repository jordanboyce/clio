"""Trustworthy AI epistemic guardrails for Clio Core and .clio-pack bundles.

Provides two deterministic, zero-LLM mechanisms:
1. **Claim-Locked Citation Verification** (``verify_claim_citations``):
   Every AI-generated claim (whether pre-baked at authoring time or produced live
   in a downstream Portal) is checked against permitted ``citation_spans`` rows,
   supersession status, and ``services.answer_check`` deterministic figure/ID
   grounding. Produces explicit ``trust_badge`` labels and supports strict mode
   rejection of unverified synthesis.
2. **Deterministic Confidence & Coverage Scoring** (``score_retrieval_coverage``):
   Converts hybrid retrieval results into a transparent evidence-density indicator
   (``HIGH_EVIDENCE_DENSITY``, ``MODERATE_EVIDENCE``, ``LOW_EVIDENCE``, or
   ``RESEARCH_GAP``), turning "no answer found" into an explicit Open Research
   Opportunity / Pathway Gap signal.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

from services.answer_check import check_answer

TRUST_BADGE_VERIFIED = "VERIFIED_CLAIM_LOCKED"
TRUST_BADGE_GROUNDED_DRAFT = "GROUNDED_UNVERIFIED"
TRUST_BADGE_STALE = "STALE_SUPERSEDED"
TRUST_BADGE_MISMATCH = "NUMERIC_MISMATCH"
TRUST_BADGE_UNVERIFIED = "UNVERIFIED_SYNTHESIS"

COVERAGE_HIGH = "HIGH_EVIDENCE_DENSITY"
COVERAGE_MODERATE = "MODERATE_EVIDENCE"
COVERAGE_LOW = "LOW_EVIDENCE"
COVERAGE_GAP = "RESEARCH_GAP"

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}", re.IGNORECASE)
_STOP = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "what", "when", "where", "which", "who",
    "how", "why", "into", "over", "under", "about", "there", "their", "they",
    "your", "our", "can", "will", "would", "should", "could", "does", "did",
})


class EpistemicVerificationError(ValueError):
    """Raised in strict mode when synthesis contains unverified or invalid claims."""

    def __init__(self, message: str, violations: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.violations: List[Dict[str, Any]] = violations or []


def verify_claim_citations(
    claims: Sequence[Mapping[str, Any]],
    citation_spans: Mapping[str, Mapping[str, Any]],
    *,
    strict: bool = False,
    allowed_document_ids: Optional[Set[str]] = None,
    superseded_document_ids: Optional[Set[str]] = None,
    require_human_verified: bool = False,
) -> Dict[str, Any]:
    """Validate claim-by-claim citation locking against ``citation_spans``.

    Each input claim may contain:
      - ``claim_id`` (optional string)
      - ``text`` (claim sentence/statement)
      - ``citation_span_ids`` (list of ``citation_spans.citation_id``)
      - ``verification_status`` (optional: ``ENGINEER_VERIFIED``, ``DRAFT_AI_PROPOSED``, etc.)
      - ``verified_by`` (optional reviewer id)
    """
    superseded = set(superseded_document_ids or ())
    evaluated: List[Dict[str, Any]] = []
    violations: List[Dict[str, Any]] = []

    for idx, raw_claim in enumerate(claims or (), start=1):
        claim = dict(raw_claim)
        text = str(claim.get("text") or "").strip()
        raw_ids = claim.get("citation_span_ids") or []
        if isinstance(raw_ids, str):
            raw_ids = [raw_ids]
        span_ids = list(dict.fromkeys(str(s).strip() for s in raw_ids if str(s).strip()))

        resolved_spans: List[Dict[str, Any]] = []
        missing_ids: List[str] = []
        disallowed_ids: List[str] = []
        stale_doc_ids: List[str] = []

        for sid in span_ids:
            span = citation_spans.get(sid)
            if span is None:
                missing_ids.append(sid)
                continue
            doc_id = str(span.get("document_id") or "")
            if allowed_document_ids is not None and doc_id not in allowed_document_ids:
                disallowed_ids.append(sid)
                continue
            if doc_id in superseded:
                stale_doc_ids.append(doc_id)
            resolved_spans.append({
                "citation_span_id": sid,
                "document_id": doc_id,
                "chunk_id": span.get("chunk_id"),
                "page_number": span.get("page_number"),
                "char_start": span.get("char_start"),
                "char_end": span.get("char_end"),
                "bbox_json": span.get("bbox_json"),
                "section_path": span.get("section_path"),
                "excerpt_text": str(span.get("excerpt_text") or ""),
            })

        # Deterministic numeric/identifier/quote verification against cited excerpts.
        deterministic_findings: List[Dict[str, Any]] = []
        if text and resolved_spans:
            sources = [
                {
                    "n": i,
                    "filename": s.get("document_id") or "",
                    "document_id": s.get("document_id") or "",
                    "page_number": s.get("page_number"),
                    "text_snippet": s.get("excerpt_text") or "",
                }
                for i, s in enumerate(resolved_spans, start=1)
            ]
            refs = ", ".join(f"Source {i}" for i in range(1, len(sources) + 1))
            claim_body = text.rstrip(".!? \t\r\n")
            deterministic_findings = check_answer(f"{claim_body} [{refs}].", sources)

        ver_status = str(claim.get("verification_status") or "DRAFT_AI_PROPOSED").upper()
        is_human_verified = ver_status in ("ENGINEER_VERIFIED", "VERIFIED", "APPROVED")

        if not resolved_spans or missing_ids or disallowed_ids:
            badge = TRUST_BADGE_UNVERIFIED
            reason = (
                f"Disallowed citation span(s): {', '.join(disallowed_ids)}"
                if disallowed_ids
                else (
                    f"Missing citation span(s): {', '.join(missing_ids)}"
                    if missing_ids
                    else "No citation_span_id bound to claim"
                )
            )
            violations.append({
                "claim_index": idx,
                "claim_id": claim.get("claim_id") or f"claim-{idx}",
                "badge": badge,
                "reason": reason,
            })
        elif deterministic_findings:
            badge = TRUST_BADGE_MISMATCH
            reason = str(deterministic_findings[0].get("message") or "Claim specifics did not match cited passage")
            violations.append({
                "claim_index": idx,
                "claim_id": claim.get("claim_id") or f"claim-{idx}",
                "badge": badge,
                "reason": reason,
            })
        elif stale_doc_ids:
            badge = TRUST_BADGE_STALE
            reason = f"Cites superseded document(s): {', '.join(sorted(set(stale_doc_ids)))}"
        elif is_human_verified:
            badge = TRUST_BADGE_VERIFIED
            reason = "Claim locked to verified citation span(s)"
        else:
            badge = TRUST_BADGE_GROUNDED_DRAFT
            reason = "Citation span(s) resolved; awaiting human verification"
            if require_human_verified:
                violations.append({
                    "claim_index": idx,
                    "claim_id": claim.get("claim_id") or f"claim-{idx}",
                    "badge": badge,
                    "reason": "Human verification required in strict mode",
                })

        evaluated.append({
            **claim,
            "claim_id": claim.get("claim_id") or f"claim-{idx}",
            "citation_span_ids": [s["citation_span_id"] for s in resolved_spans],
            "resolved_citations": [
                {k: v for k, v in s.items() if k != "excerpt_text"}
                for s in resolved_spans
            ],
            "trust_badge": badge,
            "verification_reason": reason,
            "deterministic_findings": deterministic_findings,
            "stale_document_ids": sorted(set(stale_doc_ids)),
        })

    if strict and violations:
        raise EpistemicVerificationError(
            f"Strict claim verification failed with {len(violations)} violation(s): {violations[0]['reason']}",
            violations=violations,
        )

    counts = {
        TRUST_BADGE_VERIFIED: sum(1 for c in evaluated if c["trust_badge"] == TRUST_BADGE_VERIFIED),
        TRUST_BADGE_GROUNDED_DRAFT: sum(1 for c in evaluated if c["trust_badge"] == TRUST_BADGE_GROUNDED_DRAFT),
        TRUST_BADGE_STALE: sum(1 for c in evaluated if c["trust_badge"] == TRUST_BADGE_STALE),
        TRUST_BADGE_MISMATCH: sum(1 for c in evaluated if c["trust_badge"] == TRUST_BADGE_MISMATCH),
        TRUST_BADGE_UNVERIFIED: sum(1 for c in evaluated if c["trust_badge"] == TRUST_BADGE_UNVERIFIED),
    }
    return {
        "valid": len(violations) == 0,
        "strict": strict,
        "claims": evaluated,
        "violations": violations,
        "badge_counts": counts,
    }


def _query_terms(query: str) -> List[str]:
    terms: List[str] = []
    seen: Set[str] = set()
    for tok in _TOKEN_RE.findall((query or "").lower()):
        if tok in _STOP or tok in seen:
            continue
        seen.add(tok)
        terms.append(tok)
    return terms


def score_retrieval_coverage(
    query: str,
    results: Sequence[Mapping[str, Any]],
    *,
    ceiling: str = "PUBLIC_RELEASED",
    strong_threshold: float = 0.45,
    moderate_threshold: float = 0.22,
    weak_threshold: float = 0.10,
) -> Dict[str, Any]:
    """Deterministic retrieval-coverage & pathway-gap classifier (zero LLM).

    Inspects hybrid retrieval results (each with ``document_id``, ``score``,
    optional ``filename``, ``title``, ``text``, ``superseded_by``) and emits:
      - ``level``: ``HIGH_EVIDENCE_DENSITY`` | ``MODERATE_EVIDENCE`` |
                   ``LOW_EVIDENCE`` | ``RESEARCH_GAP``
      - ``confidence_score``: deterministic float in [0.0, 1.0]
      - ``label``: human-readable badge string
      - ``verified_document_count``: distinct non-superseded docs above moderate threshold
      - ``research_gap``: structured opportunity object when ``level == RESEARCH_GAP``
    """
    q_terms = _query_terms(query)
    scored_docs: Dict[str, Dict[str, Any]] = {}
    covered_terms: Set[str] = set()

    for r in results or ():
        doc_id = str(r.get("document_id") or "")
        if not doc_id:
            continue
        score = float(r.get("score") or 0.0)
        is_superseded = bool(r.get("superseded_by"))
        text_low = str(r.get("text") or r.get("excerpt_text") or "").lower()
        for t in q_terms:
            if t in text_low:
                covered_terms.add(t)
        prev = scored_docs.get(doc_id)
        if prev is None or score > prev["best_score"]:
            scored_docs[doc_id] = {
                "document_id": doc_id,
                "filename": r.get("filename") or "",
                "title": r.get("title") or r.get("filename") or doc_id,
                "best_score": round(score, 4),
                "superseded": is_superseded,
                "report_number": r.get("report_number"),
            }

    ranked_docs = sorted(scored_docs.values(), key=lambda d: (-d["best_score"], d["document_id"]))
    active_docs = [d for d in ranked_docs if not d["superseded"]]
    moderate_docs = [d for d in active_docs if d["best_score"] >= moderate_threshold]
    weak_docs = [d for d in active_docs if d["best_score"] >= weak_threshold]

    top_score = active_docs[0]["best_score"] if active_docs else 0.0
    term_coverage = (len(covered_terms) / len(q_terms)) if q_terms else (1.0 if active_docs else 0.0)
    uncovered_terms = [t for t in q_terms if t not in covered_terms]

    if len(moderate_docs) >= 3 and top_score >= strong_threshold:
        level = COVERAGE_HIGH
        confidence = min(1.0, round(0.55 + 0.30 * min(top_score, 1.0) + 0.15 * term_coverage, 4))
        label = (
            f"High Evidence Density: {len(moderate_docs)} verified reports "
            f"directly address this topic"
        )
    elif len(moderate_docs) >= 1 and top_score >= moderate_threshold:
        level = COVERAGE_MODERATE
        confidence = min(0.85, round(0.35 + 0.35 * min(top_score, 1.0) + 0.15 * term_coverage, 4))
        plural = "report" if len(moderate_docs) == 1 else "reports"
        label = f"Moderate Evidence: {len(moderate_docs)} verified {plural} cover this topic"
    elif weak_docs and (term_coverage >= 0.34 or top_score >= (weak_threshold + 0.05)):
        level = COVERAGE_LOW
        confidence = min(0.45, round(0.15 + 0.25 * min(top_score, 1.0) + 0.10 * term_coverage, 4))
        label = (
            f"Low Evidence Density: {len(weak_docs)} tangentially related report"
            f"{'' if len(weak_docs) == 1 else 's'} found"
        )
    else:
        level = COVERAGE_GAP
        confidence = round(min(0.15, top_score * 0.5), 4)
        label = (
            f"Research Gap: No published {ceiling} milestone directly covers this yet"
            f"—closest related work shown below"
        )

    is_gap = level == COVERAGE_GAP
    research_gap = (
        {
            "is_gap": True,
            "ceiling": ceiling,
            "query": query,
            "headline": label,
            "opportunity_summary": (
                f"Open Research Opportunity / Pathway Gap: current {ceiling} corpus lacks direct "
                f"milestone evidence for {', '.join(uncovered_terms[:6]) or query!r}."
            ),
            "uncovered_terms": uncovered_terms,
            "closest_related_documents": ranked_docs[:3],
        }
        if is_gap
        else None
    )

    return {
        "level": level,
        "confidence_score": confidence,
        "label": label,
        "is_research_gap": is_gap,
        "verified_document_count": len(moderate_docs),
        "total_matched_documents": len(active_docs),
        "superseded_document_count": len(ranked_docs) - len(active_docs),
        "top_score": round(top_score, 4),
        "query_term_coverage": round(term_coverage, 4),
        "uncovered_terms": uncovered_terms,
        "closest_related_documents": ranked_docs[:5],
        "research_gap": research_gap,
    }
