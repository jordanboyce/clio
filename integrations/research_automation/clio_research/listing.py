"""Read the collection's listing in a way that cannot mix two versions of it.

A job never says which document a file turned into, so the listing is the only
place to learn it. Clio stamps every page with an opaque ``corpus_version``. If
that changes between two pages of one walk, the pages describe different
collections: the walk is thrown away and started again, a bounded number of
times, and after that it is given up on.
"""

from __future__ import annotations

from typing import Any, Optional

from clio_research.client import LIST_PAGE_SIZE, ClioClient

MAX_RESTARTS = 3


class ListingChanged(Exception):
    """The collection kept changing while it was being listed."""


def _walk(client: ClioClient, collection_id: str, name_contains: Optional[str], page_size: int) -> list[dict[str, Any]]:
    """Every document the listing returns, all from one version of the collection."""
    for _ in range(MAX_RESTARTS + 1):
        documents: list[dict[str, Any]] = []
        version = None
        offset: Any = 0
        first = True
        steady = True
        while offset is not None:
            page = client.list_documents(collection_id, name_contains=name_contains, limit=page_size, offset=offset)
            if first:
                version, first = page.get("corpus_version"), False
            elif page.get("corpus_version") != version:
                steady = False
                break
            documents.extend(page.get("documents") or [])
            offset = page.get("next_offset")
        if steady:
            return documents
    raise ListingChanged(name_contains or "the whole collection")


def list_all(client: ClioClient, collection_id: str) -> dict[str, list[str]]:
    """Every listed filename and the document ids under it."""
    listed: dict[str, list[str]] = {}
    for document in _walk(client, collection_id, None, client.list_page_size):
        listed.setdefault(str(document.get("filename")), []).append(str(document.get("document_id")))
    return listed


def find_by_name(client: ClioClient, collection_id: str, upload_name: str) -> list[dict[str, Any]]:
    """Every listed document with exactly this filename. Normally none or one.
    ``name_contains`` is a substring match that ignores case; only an exact name counts."""
    return [d for d in _walk(client, collection_id, upload_name, LIST_PAGE_SIZE) if d.get("filename") == upload_name]
