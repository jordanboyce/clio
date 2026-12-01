"""Prove that an indexed source's text can be found, inside that one document.

What this shows: the document listed under the source's name holds the bytes
that were uploaded, the text Clio extracted is there to read, and a keyword
search limited to that document returns it. What it does not show: that an
answer drawn from the document would be right.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Optional

from clio_research import ledger as L
from clio_research.client import ApiError, ClientError
from clio_research.context import Context, StageError

log = logging.getLogger("clio_research")

PROBE_WORDS = 4
READ_BACK_CHARS = 2000
SEARCH_MODE = "keyword"   # does not depend on the embedding model being reachable
DOCUMENT_ID_HEX = 16      # observed in Clio's code, not promised by its contract
_WORD = re.compile(r"[^\W\d_]{3,}")


def pick_probe(chunks: list[dict[str, Any]]) -> Optional[str]:
    """A few of the document's own longer words, to search for.

    The longest, not the first: a keyword search throws away the commonest
    words, and a document that opens "What was the most that..." gave a probe
    of nothing else, which found nothing in a document that was indexed well.
    """
    for chunk in chunks:
        words = list(dict.fromkeys(_WORD.findall(chunk.get("text") or "")))
        if len(words) >= 2:
            chosen = set(sorted(words, key=len, reverse=True)[:PROBE_WORDS])
            return " ".join(word for word in words if word in chosen)
    return None


def _verify_one(ctx: Context, source: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    document_id = source["document_id"]
    expected = source["content_sha256"][:DOCUMENT_ID_HEX]
    if document_id != expected:
        # The listed document may be the version this upload was meant to replace.
        return L.VERSION_UNCONFIRMED, {"expected_document_id": expected}

    text = ctx.client.document_text(ctx.config.collection_id, document_id, max_chars=READ_BACK_CHARS)
    probe = pick_probe(text.get("chunks") or [])
    if probe is None:
        return L.NOT_RETRIEVABLE, {"why": "no_text"}

    found = ctx.client.search(ctx.config.collection_id, probe, document_ids=[document_id], mode=SEARCH_MODE)
    ids = [r.get("document_id") for r in found.get("results") or []]
    outside = sorted({str(i) for i in ids if i != document_id})
    if outside:
        raise StageError(
            "a search limited to one document returned passages from another; nothing can be verified",
            {"source_id": source["source_id"], "outside_scope": len(outside)},
        )
    if document_id not in ids:
        return L.NOT_RETRIEVABLE, {"why": "no_search_result"}
    return L.VERIFIED, {
        # The probe is source text, so only its hash is kept.
        "probe_sha256": hashlib.sha256(probe.encode("utf-8")).hexdigest(),
        "search_mode": SEARCH_MODE, "results": len(ids), "rank": ids.index(document_id) + 1,
    }


def verify_row(ctx: Context, source: dict[str, Any]) -> str:
    """Check one indexed source and record the outcome on its own row. Only a
    pass makes this version the source's current one."""
    try:
        state, detail = _verify_one(ctx, source)
    except ApiError as error:
        if error.status in (401, 403):
            raise StageError(str(error), error.as_detail()) from None
        state, detail = L.NOT_RETRIEVABLE, {"why": "read_refused", **error.as_detail()}
    except ClientError:
        state, detail = L.NOT_RETRIEVABLE, {"why": "clio_unreachable"}
    if state == L.VERIFIED:
        ctx.ledger.mark_verified(source["run_id"], source["source_id"], detail)
    else:
        ctx.ledger.set_state(source["run_id"], source["source_id"], state, detail=detail)
    log.info("%s: %s", source["source_id"], state)
    return state


def verify_retrieval(ctx: Context) -> tuple[str, dict[str, Any]]:
    verified = 0
    # ``not_retrievable`` is here for a source taken over from an earlier run: it is
    # already indexed, so it is checked again, never uploaded again.
    for state in (L.INDEXED, L.NOT_RETRIEVABLE):
        for source in ctx.ledger.sources(ctx.run_id, state):
            verified += verify_row(ctx, source) == L.VERIFIED

    # A duplicate is carried by its original's document.
    rows = {row["source_id"]: row for row in ctx.ledger.sources(ctx.run_id)}
    for row in rows.values():
        primary = rows.get(row["detail"].get("primary", "")) if row["state"] == L.DUPLICATE_OF else None
        if primary is not None and primary["document_id"]:
            ctx.ledger.set_state(ctx.run_id, row["source_id"], L.DUPLICATE_OF, document_id=primary["document_id"])

    # The operator's own checks, and the report of all of it. Imported here: retrieval needs this module's states.
    from clio_research import retrieval

    report = retrieval.write_report(ctx)
    # An unmet expectation is the operator's own definition of "not working": the stage says so.
    return ("stopped" if report["status"] == "unmet" else "ok"), {"verified": verified, "retrieval": report}
