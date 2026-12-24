"""Multi-tier access & audience governance for Clio Core.

Provides a strict, fail-closed 5-tier access lattice used by document/chunk
metadata and the ceiling-gated ``.clio-pack`` v2 compiler:

    0. PUBLIC_RELEASED               Cleared for external public release
    1. LAB_INTERNAL                  Internal national-lab drafts & working reports
    2. UTILITY_PARTNER_PROPRIETARY   Consortium / utility partner proprietary data
    3. OUO_CUI                       Official Use Only / Controlled Unclassified Info
    4. EXPORT_CONTROLLED             ITAR / EAR / 10 CFR 810 / Safeguards

Everything here is domain-agnostic and backward-compatible with Clio's existing
``sensitivity`` (public/internal/confidential/restricted) and ``classification``
markings (services/data_controls.py). Unknown markings always fail closed to
``EXPORT_CONTROLLED``.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

ACCESS_TIERS: Tuple[str, ...] = (
    "PUBLIC_RELEASED",
    "LAB_INTERNAL",
    "UTILITY_PARTNER_PROPRIETARY",
    "OUO_CUI",
    "EXPORT_CONTROLLED",
)

ACCESS_TIER_RANKS: Dict[str, int] = {tier: idx for idx, tier in enumerate(ACCESS_TIERS)}

DEFAULT_DOCUMENT_TIER = "LAB_INTERNAL"

# Deterministic mapping from legacy Clio sensitivity/classification strings to the 5-tier lattice.
_LEGACY_TO_TIER: Dict[str, str] = {
    # Canonical names (case-insensitive)
    "public_released": "PUBLIC_RELEASED",
    "lab_internal": "LAB_INTERNAL",
    "utility_partner_proprietary": "UTILITY_PARTNER_PROPRIETARY",
    "ouo_cui": "OUO_CUI",
    "export_controlled": "EXPORT_CONTROLLED",
    # Legacy Clio sensitivity labels
    "public": "PUBLIC_RELEASED",
    "internal": "LAB_INTERNAL",
    "confidential": "UTILITY_PARTNER_PROPRIETARY",
    "restricted": "OUO_CUI",
    # Legacy Clio data_controls & v4 traceability classification markings
    "proprietary": "UTILITY_PARTNER_PROPRIETARY",
    "partner_proprietary": "UTILITY_PARTNER_PROPRIETARY",
    "nda": "UTILITY_PARTNER_PROPRIETARY",
    "ouo": "OUO_CUI",
    "fouo": "OUO_CUI",
    "cui": "OUO_CUI",
    "export_controlled_810": "EXPORT_CONTROLLED",
    "itar": "EXPORT_CONTROLLED",
    "ear": "EXPORT_CONTROLLED",
    "safeguards": "EXPORT_CONTROLLED",
    "sgi": "EXPORT_CONTROLLED",
}

ACCESS_TIER_LABELS: Dict[str, str] = {
    "PUBLIC_RELEASED": "Public Released",
    "LAB_INTERNAL": "Lab Internal",
    "UTILITY_PARTNER_PROPRIETARY": "Utility Partner Proprietary",
    "OUO_CUI": "OUO / CUI",
    "EXPORT_CONTROLLED": "Export Controlled",
}


def tier_rank(tier: str) -> int:
    """Numeric rank in [0..4]. Raises ValueError for an unrecognized tier."""
    if tier not in ACCESS_TIER_RANKS:
        raise ValueError(
            f"Unknown access tier '{tier}'. Must be one of: {', '.join(ACCESS_TIERS)}"
        )
    return ACCESS_TIER_RANKS[tier]


def validate_ceiling(ceiling: Optional[str]) -> str:
    """Strictly validate an explicit export ``--ceiling`` value (never silently coerces unknowns)."""
    if ceiling is None or not str(ceiling).strip():
        raise ValueError(
            f"Explicit --ceiling is required and must be one of: {', '.join(ACCESS_TIERS)}"
        )
    cleaned = str(ceiling).strip().upper()
    if cleaned not in ACCESS_TIER_RANKS:
        raise ValueError(
            f"Invalid --ceiling '{ceiling}'. Must be one of: {', '.join(ACCESS_TIERS)}"
        )
    return cleaned


def normalize_access_tier(
    value: Any,
    *,
    allow_none: bool = False,
    fail_closed: bool = True,
) -> Optional[str]:
    """Normalize a tier, sensitivity, or classification string onto the 5-tier lattice.

    When ``fail_closed=True`` (default for data rows), any unknown non-empty value
    maps to ``EXPORT_CONTROLLED`` so unrecognized markings can never silently leak
    into a lower-ceiling export. When ``fail_closed=False``, unknown values raise
    ``ValueError`` (for user input validation).
    """
    if value is None or str(value).strip() == "":
        return None if allow_none else DEFAULT_DOCUMENT_TIER
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    mapped = _LEGACY_TO_TIER.get(key)
    if mapped:
        return mapped
    if fail_closed:
        return "EXPORT_CONTROLLED"
    raise ValueError(
        f"Invalid access_tier '{value}'. Must be one of: {', '.join(ACCESS_TIERS)}"
    )


def strictest_tier(*tiers: Optional[str]) -> str:
    """Return the highest-rank (most restrictive) tier among non-empty inputs."""
    resolved = [normalize_access_tier(t, fail_closed=True) for t in tiers if t is not None and str(t).strip() != ""]
    if not resolved:
        return DEFAULT_DOCUMENT_TIER
    return max(resolved, key=tier_rank)


def is_permitted(tier: Optional[str], ceiling: str) -> bool:
    """Whether an item at ``tier`` is permitted in an export with ``ceiling``."""
    valid_ceiling = validate_ceiling(ceiling)
    resolved = normalize_access_tier(tier, fail_closed=True)
    return tier_rank(resolved) <= tier_rank(valid_ceiling)


def effective_document_tier(
    collection: Optional[Mapping[str, Any]],
    doc: Optional[Mapping[str, Any]],
) -> str:
    """Compute the fail-closed effective access tier for a document.

    Rules:
    - In a mixed-tier workspace, an explicit ``doc['access_tier']`` sets the
      document's baseline tier (allowing ``PUBLIC_RELEASED`` reports to coexist
      with ``LAB_INTERNAL`` working drafts inside a single collection).
    - Without an explicit ``doc['access_tier']``, fall back to ``doc['sensitivity']``
      then ``collection['sensitivity']``, defaulting to ``LAB_INTERNAL`` (never
      implicitly ``PUBLIC_RELEASED``).
    - Any explicit document ``classification`` marking or local-only collection
      ``classification`` can ONLY tighten (never loosen) the tier.
    """
    doc = doc or {}
    col = collection or {}

    candidates = []
    explicit = doc.get("access_tier")
    if explicit is not None and str(explicit).strip():
        candidates.append(normalize_access_tier(explicit, fail_closed=True))
    else:
        doc_sens = doc.get("sensitivity")
        col_sens = col.get("sensitivity")
        if doc_sens is not None and str(doc_sens).strip():
            candidates.append(normalize_access_tier(doc_sens, fail_closed=True))
        elif col_sens is not None and str(col_sens).strip():
            candidates.append(normalize_access_tier(col_sens, fail_closed=True))
        else:
            candidates.append(DEFAULT_DOCUMENT_TIER)

    # Classification markings always tighten (fail closed).
    doc_cls = doc.get("classification")
    if doc_cls is not None and str(doc_cls).strip():
        candidates.append(normalize_access_tier(doc_cls, fail_closed=True))

    col_cls = col.get("classification")
    if col_cls is not None and str(col_cls).strip():
        candidates.append(normalize_access_tier(col_cls, fail_closed=True))

    # v4.0 document_revisions classification_tier also tightens if passed on the row.
    rev_cls = doc.get("classification_tier")
    if rev_cls is not None and str(rev_cls).strip():
        candidates.append(normalize_access_tier(rev_cls, fail_closed=True))

    return strictest_tier(*candidates)


def effective_chunk_tier(
    doc_tier: str,
    chunk_access_tier: Optional[str],
) -> str:
    """Compute effective access tier for one chunk.

    A chunk inherits its parent document's tier when unset, and may only tighten
    (never loosen) its parent document's tier.
    """
    parent = normalize_access_tier(doc_tier, fail_closed=True)
    if chunk_access_tier is None or not str(chunk_access_tier).strip():
        return parent
    return strictest_tier(parent, chunk_access_tier)


def ensure_access_tier_columns(conn: sqlite3.Connection) -> None:
    """Add additive ``access_tier`` columns to ``documents`` and ``chunks`` if absent."""
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "documents" in tables:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "access_tier" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN access_tier TEXT DEFAULT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_access_tier ON documents(access_tier)")

    if "chunks" in tables:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(chunks)").fetchall()}
        if "access_tier" not in cols:
            conn.execute("ALTER TABLE chunks ADD COLUMN access_tier TEXT DEFAULT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_access_tier ON chunks(access_tier)")


def partition_documents_by_ceiling(
    collection: Optional[Mapping[str, Any]],
    documents: Iterable[Mapping[str, Any]],
    ceiling: str,
) -> Tuple[list[Dict[str, Any]], list[Dict[str, Any]]]:
    """Split documents into ``(permitted, excluded)`` under ``ceiling``.

    Quarantined / policy-hidden documents are ALWAYS placed in ``excluded``
    regardless of ceiling.
    """
    from services.content_policy import HIDDEN_STATUSES

    valid_ceiling = validate_ceiling(ceiling)
    permitted: list[Dict[str, Any]] = []
    excluded: list[Dict[str, Any]] = []
    for raw_doc in documents:
        doc = dict(raw_doc)
        eff_tier = effective_document_tier(collection, doc)
        doc["effective_access_tier"] = eff_tier
        policy_status = (doc.get("policy_status") or "clear").strip().lower()
        if policy_status in HIDDEN_STATUSES:
            doc["exclusion_reason"] = f"policy_status:{policy_status}"
            excluded.append(doc)
        elif not is_permitted(eff_tier, valid_ceiling):
            doc["exclusion_reason"] = f"tier:{eff_tier}>ceiling:{valid_ceiling}"
            excluded.append(doc)
        else:
            permitted.append(doc)
    return permitted, excluded
