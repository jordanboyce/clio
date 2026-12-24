#!/usr/bin/env python3
"""Atheris / ClusterFuzzLite fuzz harness for Clio's untrusted-input security boundaries.

Targets pure-Python security-critical parsers and invariants:
  1. Filename & path-traversal sanitization (`services.safe_names`)
  2. Multi-tier access governance & ceiling monotonicity (`services.access_tiers`)
  3. Indirect prompt-injection scanning (`services.prompt_injection_detector`)
  4. Deterministic claim-citation & coverage verification (`services.epistemic`)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# Allow running both directly from the repo root and from a PyInstaller bundle.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from services.access_tiers import (  # noqa: E402
    ACCESS_TIERS,
    effective_chunk_tier,
    effective_document_tier,
    is_permitted,
    normalize_access_tier,
    tier_rank,
)
from services.epistemic import (  # noqa: E402
    score_retrieval_coverage,
    verify_claim_citations,
)
from services.prompt_injection_detector import PromptInjectionDetector  # noqa: E402
from services.safe_names import safe_upload_name, stored_path  # noqa: E402

_DETECTOR = PromptInjectionDetector()
_SANDBOX_DIR = Path(tempfile.mkdtemp(prefix="clio-fuzz-"))
_SANDBOX_RESOLVED = _SANDBOX_DIR.resolve()


def fuzz_once(data: bytes) -> None:
    """Exercise security invariants on arbitrary untrusted byte input."""
    if not data:
        return

    text = data.decode("utf-8", errors="replace")

    # 1. Path traversal / filename sanitization invariants (both POSIX & Windows)
    for win_mode in (False, True):
        try:
            clean = safe_upload_name(text, windows=win_mode)
        except ValueError:
            clean = ""
        if clean:
            resolved = stored_path(_SANDBOX_DIR, clean).resolve()
            if not resolved.is_relative_to(_SANDBOX_RESOLVED):
                raise AssertionError(
                    f"Path traversal escaped sandbox: {clean!r} -> {resolved}"
                )

    # Even raw untrusted strings passed directly to stored_path must never escape.
    try:
        raw_resolved = stored_path(_SANDBOX_DIR, text).resolve()
        if not raw_resolved.is_relative_to(_SANDBOX_RESOLVED):
            raise AssertionError(
                f"stored_path escaped sandbox on raw input: {text!r} -> {raw_resolved}"
            )
    except ValueError:
        pass

    # 2. Access-tier ceiling monotonicity invariants
    collection_meta = {
        "sensitivity": text[:32],
        "classification": text[32:64] if (data[0] & 1) else "",
    }
    doc_meta = {
        "access_tier": text[64:96],
        "classification": text[96:128],
        "sensitivity": text[128:160],
    }
    doc_tier = effective_document_tier(collection_meta, doc_meta)
    chunk_tier = effective_chunk_tier(doc_tier, text[160:192])
    if tier_rank(chunk_tier) < tier_rank(doc_tier):
        raise AssertionError(
            f"Chunk tier weakened document tier: doc={doc_tier}, chunk={chunk_tier}"
        )
    # PUBLIC_RELEASED ceiling must never admit any higher tier.
    if doc_tier != "PUBLIC_RELEASED" and is_permitted(doc_tier, "PUBLIC_RELEASED"):
        raise AssertionError(f"Non-public tier {doc_tier} permitted under PUBLIC_RELEASED")
    norm = normalize_access_tier(text[:32], fail_closed=True)
    assert norm in ACCESS_TIERS

    # 3. Indirect prompt-injection scanner must never crash on malformed/adversarial text
    scan = _DETECTOR.scan(text[:4096], source_label="fuzz.txt")
    assert 0.0 <= scan.risk_score <= 1.0

    # 4. Deterministic epistemic citation verifier & coverage scorer
    spans = {
        "span-1": {"citation_span_id": "span-1", "document_id": "doc-1", "excerpt_text": text[:512]},
        "span-2": {"citation_span_id": "span-2", "document_id": "doc-2", "excerpt_text": text[512:1024]},
    }
    claims = [
        {"claim_id": "c1", "text": text[:256], "citation_span_ids": ["span-1"]},
        {"claim_id": "c2", "text": text[256:512], "citation_span_ids": ["span-missing"]},
    ]
    report = verify_claim_citations(claims, spans, strict=False)
    assert isinstance(report, dict)

    results = [
        {"document_id": "doc-1", "score": (data[0] % 100) / 100.0, "text": text[:512]},
        {"document_id": "doc-2", "score": (data[-1] % 100) / 100.0, "text": text[512:1024]},
    ]
    cov = score_retrieval_coverage(text[:256], results)
    assert cov["level"] in (
        "HIGH_EVIDENCE_DENSITY",
        "MODERATE_EVIDENCE",
        "LOW_EVIDENCE",
        "RESEARCH_GAP",
    )
    assert 0.0 <= float(cov["confidence_score"]) <= 1.0


def main() -> None:
    import atheris  # type: ignore

    atheris.instrument_all()
    atheris.Setup(sys.argv, fuzz_once)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
