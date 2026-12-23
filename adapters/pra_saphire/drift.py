"""Stale-assumption & revision-drift propagation for PRA evidence links.

Triggered via Clio Core's ``AdapterRegistry.notify_document_superseded`` hook
whenever a document revision is superseded (e.g. ``POST /documents/{id}/supersede``).
Every PRA ``BasicEvent``, ``FaultTree``, or screening link whose cited evidence
span originated in the superseded document revision is atomically flagged as
``SUPERSEDED_BY_DOC_UPDATE`` with an immutable ``audit_verifications`` record.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from services import audit

logger = logging.getLogger(__name__)


def propagate_staleness(
    collection_id: str,
    metadata_store: Any,
    old_doc_id: str,
    new_doc_id: str,
    *,
    actor: Optional[str] = None,
) -> Dict[str, Any]:
    """Update ``document_revisions`` lineage and flag downstream evidence links as stale."""
    trace = metadata_store.traceability
    trace.mark_revision_superseded(old_doc_id, new_doc_id)
    flagged = trace.propagate_document_supersession(
        old_doc_id,
        new_doc_id,
        actor=actor or "system:drift_detector",
    )
    if flagged:
        audit.record(
            "trace.stale_flagged",
            actor=actor or "system:drift_detector",
            collection_id=collection_id,
            document_id=old_doc_id,
            target=new_doc_id,
            detail={
                "flagged_count": len(flagged),
                "affected_entities": sorted({f["entity_id"] for f in flagged}),
                "link_ids": [f["link_id"] for f in flagged],
            },
        )
        logger.info(
            "Flagged %d downstream evidence link(s) as SUPERSEDED_BY_DOC_UPDATE (%s -> %s)",
            len(flagged), old_doc_id, new_doc_id,
        )
    return {
        "old_document_id": old_doc_id,
        "new_document_id": new_doc_id,
        "flagged_count": len(flagged),
        "flagged_links": flagged,
    }
