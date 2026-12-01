"""The documents a run may search and ask about: exactly the ones it has proven.

A retrieval check or a question is only ever put to this set. It is built from
the ledger, not from what Clio lists, so nothing another person added to the
collection can come into it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Optional

from clio_research import ledger as L
from clio_research.context import Context

_PROVEN = (L.VERIFIED, L.CURRENT)


@dataclass(frozen=True)
class Approved:
    entries: tuple[dict[str, Any], ...]      # one for each source: its id, name, bytes and document

    @property
    def by_document(self) -> dict[str, list[str]]:
        """document_id -> the sources it carries (more than one when files are identical)."""
        found: dict[str, list[str]] = {}
        for entry in self.entries:
            found.setdefault(entry["document_id"], []).append(entry["source_id"])
        return found

    @property
    def document_ids(self) -> list[str]:
        return sorted(self.by_document)

    @property
    def fingerprint(self) -> str:
        lines = sorted(f"{e['source_id']}\t{e['content_sha256']}\t{e['document_id']}" for e in self.entries)
        return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()

    def with_settings(self, settings: Any) -> str:
        """The fingerprint of this scope together with what is to be done with it."""
        text = self.fingerprint + json.dumps(settings, sort_keys=True, default=str)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def approved(ctx: Context) -> Optional[Approved]:
    """The run's proven sources, or None when any source in the run is not proven.

    All or nothing on purpose: a briefing drawn from part of the folder would
    read as if it covered the whole of it.
    """
    rows = {row["source_id"]: row for row in ctx.ledger.sources(ctx.run_id)}
    if not rows:
        return None
    entries = []
    for row in rows.values():
        carrier = row
        if row["state"] == L.DUPLICATE_OF:      # identical bytes: the original's document carries it
            carrier = rows.get(row["detail"].get("primary", ""), {})
        if carrier.get("state") not in _PROVEN or not carrier.get("document_id"):
            return None
        entries.append({"source_id": row["source_id"], "upload_name": carrier["upload_name"],
                        "content_sha256": row["content_sha256"], "document_id": carrier["document_id"]})
    return Approved(tuple(sorted(entries, key=lambda e: e["source_id"])))
