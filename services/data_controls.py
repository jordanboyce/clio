"""Classification markings, and the rule that some of them keep data on this server.

A collection or a single document can carry a classification: export
controlled, CUI, proprietary, or whatever the site's own vocabulary is (Admin,
Policy). Each marking either is a label only, or is *local only*: nothing
outside this deployment may be handed the data. That is separate from the
sensitivity label (services/governance.py), which says who among the people
here should see something. This says which machines may.

What counts as outside:

- A hosted AI model, or one at an address that is not on this network.
- A hosted embedding service.
- Agents over MCP and registered apps on /api/v1. They are other programs, and
  where they send what they read is not this server's to know.
- Scholarly catalogue lookups, share and report emails, and the change webhook.

Two rules do the work, and both fail closed.

Both work on whole collections: a collection that holds anything local only,
because it is marked or because one document in it is (``holds_local_only``),
is closed to everything outside. A marked document is not picked out of its
collection and the rest served, because a collection reaches a model in many
ways besides its passages (file lists, tables, figures, overviews, statistics)
and one missed path would be a release. Someone who wants outside services
for the rest moves the marked documents to a collection of their own.

Serving. A request that will hand what it reads to something outside runs
inside ``outside_consumer``. While that is set, such a collection cannot be
opened: ``check_collection`` is called where every surface resolves a
collection. As a second line, a local-only document is also hidden the way a
quarantined one is (``governance.is_hidden``).

Processing. Work the server does on its own when a source is added (embedding,
vision OCR, figure descriptions, the model's content review) never uses an
outside service for such a collection (``local_processing``,
``LocalOnlyEmbedding``).

The marking is stored on the collection row and the document row. A document
is local only when its own marking is, or its collection's is: a document can
tighten its collection's rule and never loosen it. A marking that is no longer
in the catalogue is treated as local only, so deleting a marking cannot
quietly release what carried it.

"On this network" is decided without asking DNS, which could be made to
answer differently later: loopback, a private address written as an address, a
single-label name such as a compose service, or a host the operator listed in
CONTROLLED_DATA_HOSTS.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlsplit

from fastapi import HTTPException

from config import settings

logger = logging.getLogger(__name__)

# How a local-only classification behaves during static web export:
# - deny_collection: refuse static web export of the whole collection (strictest, default).
# - omit_silent: exclude marked sources silently while letting cleared sources export.
# - collection_notice: withhold marked sources' text/vectors/filenames, and allow export
#   only when an explicit, approved collection-level disclosure notice is in place.
EXPORT_POLICIES = ("deny_collection", "omit_silent", "collection_notice")
DEFAULT_EXPORT_POLICY = "deny_collection"

# Used until an administrator saves their own list.
DEFAULT_CLASSIFICATIONS: List[Dict[str, Any]] = [
    {"id": "export_controlled", "label": "Export controlled",
     "description": "Technical data under export control, such as ITAR or EAR.",
     "local_only": True, "export_policy": "collection_notice"},
    {"id": "cui", "label": "CUI",
     "description": "Controlled Unclassified Information.",
     "local_only": True, "export_policy": "collection_notice"},
    {"id": "ouo", "label": "OUO",
     "description": "Official Use Only / agency-controlled operational material.",
     "local_only": True, "export_policy": "collection_notice"},
    {"id": "nda", "label": "NDA",
     "description": "Third-party material governed by a non-disclosure agreement.",
     "local_only": True, "export_policy": "collection_notice"},
    {"id": "proprietary", "label": "Proprietary",
     "description": "Trade secrets and other company-confidential material.",
     "local_only": True, "export_policy": "collection_notice"},
]

MAX_CLASSIFICATIONS = 24
# A marking id: letters or digits (any alphabet) first, then those or
# underscores, at most 40 characters. ASCII-only was too narrow for a
# vocabulary an administrator writes in their own alphabet.
_ID = re.compile(r"^[^\W_][\w]{0,39}$", re.UNICODE)

# Providers that are always someone else's servers. Ollama, llama.cpp and an
# OpenAI-compatible endpoint are judged by their address instead.
_ADDRESSED_PROVIDERS = ("ollama", "llamacpp", "openai_compatible")

BLOCKED_CODE = "external_service_blocked"


# ── The catalogue ─────────────────────────────────────────────────────────

def _slug(label: str) -> str:
    """An id from a marking's name: word characters only, any alphabet."""
    return re.sub(r"[\W_]+", "_", label.lower()).strip("_")[:40]


def clean_catalog(value: Any) -> List[Dict[str, Any]]:
    """Validate a catalogue as an administrator typed it. Raises ValueError."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except json.JSONDecodeError as e:
            raise ValueError("data_classifications must be a list of markings") from e
    if not isinstance(value, list):
        raise ValueError("data_classifications must be a list of markings")
    if len(value) > MAX_CLASSIFICATIONS:
        raise ValueError(f"At most {MAX_CLASSIFICATIONS} markings")
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    labels: Set[str] = set()
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("Each marking needs a name")
        label = str(entry.get("label") or "").strip()
        if not label or len(label) > 60:
            raise ValueError("Each marking needs a name of at most 60 characters")
        # Two markings cannot share a name, whatever their case: a rename that
        # leaves "cui" and "CUI" in the list offers one marking as two.
        folded = label.casefold()
        if folded in labels:
            raise ValueError(f"Two markings are both called '{label}'")
        labels.add(folded)
        explicit_id = str(entry.get("id") or "").strip().lower()
        marking_id = explicit_id or _slug(label)
        if not _ID.match(marking_id):
            raise ValueError(f"'{label}' needs a name with letters or digits in it")
        if explicit_id and marking_id in seen:
            raise ValueError(f"Two markings are both called '{label}'")
        # A new marking may take the name an older one gave up (its id stays
        # with it), so a freshly coined id that collides takes the next free
        # spelling instead of being refused.
        base, n = marking_id, 2
        while marking_id in seen:
            marking_id = f"{base[:37].rstrip('_')}_{n}"
            n += 1
        seen.add(marking_id)
        local_only = entry.get("local_only", True)
        if not isinstance(local_only, bool):
            raise ValueError(f"'{label}': local_only must be true or false")
        raw_policy = entry.get("export_policy")
        if raw_policy is None or str(raw_policy).strip() == "":
            export_policy = DEFAULT_EXPORT_POLICY
        else:
            export_policy = str(raw_policy).strip().lower()
            if export_policy not in EXPORT_POLICIES:
                raise ValueError(
                    f"'{label}': export_policy must be one of {', '.join(EXPORT_POLICIES)}")
        out.append({"id": marking_id, "label": label,
                    "description": str(entry.get("description") or "").strip()[:300],
                    "local_only": local_only,
                    "export_policy": export_policy})
    return out


def catalog() -> List[Dict[str, Any]]:
    """The markings this deployment offers."""
    raw = settings.data_classifications
    if isinstance(raw, str):
        raw = raw.strip()
    if raw is None or raw == "":
        return [dict(m) for m in DEFAULT_CLASSIFICATIONS]
    if not raw:
        # An empty list, not an unset setting: a saved catalogue the
        # administrator emptied (the database stores it as JSON, which reads
        # back as a list). Emptied means emptied — not "use the built-ins" —
        # so every stored marking is unknown, and unknown markings are local
        # only.
        return []
    try:
        return clean_catalog(raw)
    except ValueError as e:
        # Unreadable is not the same as empty: with no catalogue every stored
        # marking is unknown, and unknown markings are local only.
        logger.error(f"DATA_CLASSIFICATIONS cannot be read, so every marking is treated as local only: {e}")
        return []


def _by_id() -> Dict[str, Dict[str, Any]]:
    return {m["id"]: m for m in catalog()}


def normalize(value: Any, current: Optional[str] = None) -> Optional[str]:
    """A marking id for storage. Empty means none. Raises ValueError for one
    this deployment does not have — unless it is the marking ``current`` says
    is already stored on this row: a marking the administrator took off the
    list keeps holding what carries it (it is treated as local only), and
    sending it back unchanged must not lock the owner out of editing."""
    if value is None or str(value).strip() == "":
        return None
    marking_id = str(value).strip().lower()
    if marking_id not in _by_id():
        if current and str(current).strip().lower() == marking_id:
            return marking_id
        offered = ", ".join(m["id"] for m in catalog()) or "none are defined"
        raise ValueError(f"Unknown classification '{marking_id}'. This server has: {offered}")
    return marking_id


def marking(marking_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """What a stored id means now. One no longer in the catalogue keeps its
    name and is local only."""
    if not marking_id:
        return None
    known = _by_id().get(marking_id)
    if known:
        return known
    return {"id": marking_id, "label": marking_id.replace("_", " "), "description": "", "local_only": True,
            "export_policy": DEFAULT_EXPORT_POLICY, "retired": True}


def is_local_only(marking_id: Optional[str]) -> bool:
    found = marking(marking_id)
    return bool(found and found["local_only"])


def export_policy_of(marking_id: Optional[str]) -> Optional[str]:
    """Static web-export policy for a local-only marking, or None when unmarked/label-only.

    Unknown or retired markings fail closed to ``deny_collection``.
    """
    found = marking(marking_id)
    if not found or not found.get("local_only"):
        return None
    policy = found.get("export_policy")
    return policy if policy in EXPORT_POLICIES else DEFAULT_EXPORT_POLICY


def catalog_locked() -> bool:
    """Whether deployment policy prevents changing classification settings at runtime."""
    return bool(getattr(settings, "data_classifications_locked", False))


def label_of(marking_id: Optional[str]) -> str:
    found = marking(marking_id)
    return found["label"] if found else ""


# ── What is on this network ───────────────────────────────────────────────

def _allowed_hosts() -> List[str]:
    return [h.strip().lower() for h in (settings.controlled_data_hosts or "").split(",") if h.strip()]


def host_is_internal(host: str) -> bool:
    """Whether a host name or address is inside this deployment's boundary."""
    host = (host or "").strip().lower().strip("[]").rstrip(".")
    if not host:
        return False
    if any(host == allowed or (allowed.startswith("*.") and host.endswith(allowed[1:]))
           for allowed in _allowed_hosts()):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # A name. One label ("ollama", "localhost") cannot be a public name;
        # anything with a dot is public unless the operator listed it.
        return host == "localhost" or host.endswith(".localhost") or "." not in host
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local


def url_is_internal(url: str) -> bool:
    url = (url or "").strip()
    if not url:
        return False
    if "://" not in url:
        url = "http://" + url
    try:
        return host_is_internal(urlsplit(url).hostname or "")
    except ValueError:
        return False


def model_is_external(provider_name: str, base_url: str = "") -> bool:
    """Whether calling this model sends what it is given off this network."""
    name = (provider_name or "").strip().lower()
    if name not in _ADDRESSED_PROVIDERS:
        return True
    if name == "ollama":
        base_url = base_url or settings.ollama_base_url
    elif name == "llamacpp":
        base_url = base_url or settings.llamacpp_base_url
    return not url_is_internal(base_url)


def provider_is_external(provider: Any) -> bool:
    """For a provider built by ``ai_service.create_provider``, which records
    where it points. One that does not say is assumed to be outside."""
    if provider is None:
        return False
    return bool(getattr(provider, "external", True))


def embedding_is_external(provider_id: Optional[str] = None, base_url: str = "") -> bool:
    """Whether the embedding provider sends text off this network."""
    provider_id = (provider_id or settings.embedding_provider or "local").strip().lower()
    if provider_id == "local":
        return False
    if provider_id == "ollama":
        return not url_is_internal(base_url or settings.ollama_base_url)
    if provider_id == "openai_compatible":
        return not url_is_internal(base_url or settings.embedding_base_url)
    return True


# ── What is marked ────────────────────────────────────────────────────────

def _collection(collection: Any) -> Optional[Dict[str, Any]]:
    """A collection row from a row or an id."""
    if collection is None or isinstance(collection, dict):
        return collection
    from services.app_database import app_db

    return app_db.get_collection(str(collection))


def collection_classification(collection: Any) -> Optional[str]:
    return (_collection(collection) or {}).get("classification") or None


def collection_local_only(collection: Any) -> bool:
    return is_local_only(collection_classification(collection))


def effective_classification(collection: Any, doc_classification: Optional[str]) -> Optional[str]:
    """What applies to a document: its own marking, else its collection's. When
    both are set, a local-only one wins over a label-only one."""
    own = doc_classification or None
    inherited = collection_classification(collection)
    if own and inherited and is_local_only(inherited) and not is_local_only(own):
        return inherited
    return own or inherited


# Collections held local only while a job rebuilds the rows that say so.
# Each holder (a re-index, a sync's swap) holds by its own token, so one
# job finishing can never release a hold another still needs.
_kept_local: Dict[str, Set[Any]] = {}
_kept_local_lock = threading.Lock()


@contextmanager
def keeping_local(collection_id: str, local_only: bool):
    """Hold a collection local only for the length of a job that empties its index.

    A full re-index deletes every document row and writes them again one by
    one. A collection kept local by a marking on one document therefore
    stopped being local the moment the rows went, and the rest of its text
    was sent to the outside embedding provider. The caller reads
    ``holds_local_only`` before clearing and passes the answer here.
    """
    if not local_only:
        yield
        return
    token = hold_local(collection_id)
    try:
        yield
    finally:
        release_local(collection_id, token)


def hold_local(collection_id: str) -> Any:
    """Hold a collection local only until ``release_local`` — the non-context
    form of ``keeping_local``, for holds that must outlive the call that set
    them: a sync that removes a marked source on the request thread and
    re-indexes it in a background job keeps the collection closed for the
    whole swap, and the job releases it when it is done. Returns the token
    that releases exactly this hold. A hold that is never released (a job that
    died) leaks fail-closed until the next start."""
    token = object()
    with _kept_local_lock:
        _kept_local.setdefault(collection_id, set()).add(token)
    return token


def release_local(collection_id: str, token: Any) -> None:
    """Give up one hold. Releasing twice, or someone else's token, is a no-op."""
    with _kept_local_lock:
        held = _kept_local.get(collection_id)
        if held is not None:
            held.discard(token)
            if not held:
                _kept_local.pop(collection_id, None)


def holds_a_local_hold(collection_id: Optional[str]) -> bool:
    """Whether a ``hold_local`` token is currently in force (tests)."""
    with _kept_local_lock:
        return bool(_kept_local.get(collection_id))


def _held_collections() -> Set[str]:
    with _kept_local_lock:
        return set(_kept_local)


def holds_local_only(collection_id: Optional[str]) -> bool:
    """Whether the collection is local only or has a local-only document in it.

    Not being able to tell counts as yes.
    """
    if not collection_id:
        return False
    if collection_id in _kept_local:
        return True
    try:
        # A re-index of a local-only collection that the server stopped in the
        # middle of: the rows that carried the marking are not all back yet.
        from services.collection_service import collection_service

        if (collection_service.base_dir / collection_id / "indexes" / "reindex-local-only").exists():
            return True
    except Exception:  # noqa: BLE001 - the ordinary checks below still run
        pass
    try:
        if collection_local_only(collection_id):
            return True
        return any(is_local_only(m) for m in _document_markings(collection_id).values())
    except Exception as e:  # noqa: BLE001
        logger.error(f"Could not read the classification of {collection_id}; treating it as local only: {e}")
        return True


def _document_markings(collection_id: str) -> Dict[str, str]:
    """document_id -> classification for the marked documents of a collection.

    From the open index when there is one, else straight from the collection's
    database: listing collections must not load every one of their indexes.
    """
    from services.indexer_manager import indexer_manager

    indexer = indexer_manager._indexers.get(collection_id)
    if indexer is not None:
        return indexer.vector_store.metadata_store.classified_document_ids()

    import sqlite3
    from urllib.parse import quote

    from services.collection_service import collection_service

    db_path = collection_service.get_indexes_path(collection_id) / "metadata.db"
    if not db_path.exists():
        return {}
    # Percent-escape the path: a folder with "#" (or "?", "%", a space) in its
    # name would otherwise be cut at that character, sqlite would open (and
    # create) another file, find no documents table, and the collection would
    # read as unmarked — a marked collection open to outside services.
    conn = sqlite3.connect(f"file:{quote(db_path.as_posix(), safe='/:')}?mode=ro", uri=True)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
        if "classification" not in columns:
            return {}  # from before markings, so nothing in it is marked
        return dict(conn.execute(
            "SELECT document_id, classification FROM documents "
            "WHERE classification IS NOT NULL AND classification != ''"))
    finally:
        conn.close()


def local_only_summary(collection: Any) -> Dict[str, Any]:
    """Why a collection is closed to outside services, for messages and the UI.

    Takes a collection row or an id; a row is used as given, with no second
    ``get_collection`` round trip — a listing that already holds the row
    passes it straight in.
    """
    row = _collection(collection)
    cid = (row or {}).get("id") or (collection if isinstance(collection, str) else None)
    own = collection_classification(row)
    if is_local_only(own):
        return {"local_only": True, "classification": own, "documents": 0}
    if cid and holds_a_local_hold(cid):
        # A swap is in flight (hold_local): the rows that say why are being
        # rebuilt, so the summary must not read as open while they are gone.
        return {"local_only": True, "classification": None, "documents": 0}
    try:
        marked = [m for m in _document_markings(cid).values() if is_local_only(m)]
    except Exception:  # noqa: BLE001
        return {"local_only": True, "classification": None, "documents": 0}
    return {"local_only": bool(marked), "classification": marked[0] if marked else None, "documents": len(marked)}


# ── Serving: who is asking ────────────────────────────────────────────────

_outside: ContextVar[str] = ContextVar("clio_outside_consumer", default="")
_local_processing: ContextVar[bool] = ContextVar("clio_local_processing", default=False)


def current_outside_consumer() -> str:
    """What outside this deployment the current request hands its reads to,
    or an empty string."""
    return _outside.get()


def mark_outside_consumer(name: str):
    """Set it for the rest of this context. Returns the token to reset with.
    Never replaces one that is already set: a model on this network asked by
    an MCP client is still answering an MCP client."""
    return _outside.set(_outside.get() or name)


def reset_outside_consumer(token) -> None:
    _outside.reset(token)


@contextmanager
def outside_consumer(name: str):
    """Everything read in this block is on its way to ``name``. An empty name
    changes nothing, so callers can pass ``model_destination(...)`` straight in."""
    if not name:
        yield
        return
    token = mark_outside_consumer(name)
    try:
        yield
    finally:
        _outside.reset(token)


def model_destination(provider_name: str, base_url: str = "") -> str:
    """The name to give ``outside_consumer`` for a model, empty when the model
    is on this network. Applies the deployment's own endpoint the way the
    provider factory does, so the answer matches where the call really goes."""
    name = (provider_name or "").strip().lower()
    if not name:
        return ""
    if not base_url and name == (settings.ai_provider or "").strip().lower():
        base_url = settings.ai_base_url
    return f"the AI model ({name})" if model_is_external(name, base_url) else ""


def provider_destination(provider: Any) -> str:
    """The same, for a provider that is already built."""
    if provider is None or not provider_is_external(provider):
        return ""
    return f"the AI model ({getattr(provider, 'egress_name', '') or 'outside this network'})"


class ExternalServiceBlocked(HTTPException):
    """A local-only marking stopped data going to something outside. A 403 whose
    detail says what was stopped and what would work instead."""

    def __init__(self, message: str, *, classification: Optional[str] = None, service: str = ""):
        super().__init__(status_code=403, detail={
            "code": BLOCKED_CODE,
            # Under both names: the app's error handling reads "detail".
            "detail": message,
            "message": message,
            "classification": classification,
            "service": service,
        })
        self.message = message

    def __str__(self) -> str:
        return self.message


REMEDY = ("Use a model on your own network (local Ollama, or an OpenAI-compatible server at an internal "
          "address), or work with it in this app without one.")


def blocked_message(collection: Any, service: str) -> str:
    row = _collection(collection) or {}
    why = local_only_summary(row) if row.get("id") else {"documents": 0, "classification": None}
    name = label_of(why.get("classification")) or "local only"
    if why.get("documents"):
        n = why["documents"]
        return (f"This collection holds {n} source{'' if n == 1 else 's'} marked {name}, so nothing in it can "
                f"go to {service}. {REMEDY} To use an outside service with the rest, move the marked "
                f"source{'' if n == 1 else 's'} to a collection of {'its' if n == 1 else 'their'} own.")
    return f"This collection is marked {name}, so nothing in it can go to {service}. {REMEDY}"


def check_collection(collection: Any) -> None:
    """Refuse to open a local-only collection for an outside consumer.

    Called where each surface resolves a collection (``api.deps.get_indexer``
    and the MCP resolver), so a new endpoint is covered by using either.
    """
    service = _outside.get()
    if not service:
        return
    row = _collection(collection)
    if not row or not holds_local_only(row.get("id")):
        return
    _record_block(row, service)
    raise ExternalServiceBlocked(blocked_message(row, service),
                                 classification=collection_classification(row), service=service)


def collection_withheld(collection: Any) -> bool:
    """The same test without raising or auditing, for listings."""
    return bool(_outside.get()) and holds_local_only((_collection(collection) or {}).get("id"))


def document_withheld(doc_info: Optional[Dict[str, Any]]) -> bool:
    """Whether this document row must stay out of what the current request reads."""
    return bool(doc_info) and bool(_outside.get()) and is_local_only(doc_info.get("classification"))


def external_allowed(collection: Any, doc_info: Optional[Dict[str, Any]] = None) -> bool:
    """Whether a service outside may be told anything about this collection:
    its name in an email, a filename in a webhook, a DOI in a lookup."""
    return not (is_local_only((doc_info or {}).get("classification"))
                or holds_local_only((_collection(collection) or {}).get("id")))


def _record_block(row: Optional[Dict[str, Any]], service: str, **detail: Any) -> None:
    """A refusal is evidence the control held, so it goes in the audit trail."""
    try:
        from services import audit

        audit.record("classification.blocked", collection_id=(row or {}).get("id"), target=service,
                     detail={"classification": collection_classification(row), **detail})
    except Exception as e:  # noqa: BLE001 - never turn a refusal into an error
        logger.debug(f"Could not audit a blocked call: {e}")


# ── Processing: what the server does on its own ───────────────────────────

@contextmanager
def local_processing(collection_id: Optional[str]):
    """Index a source without outside help when its collection holds anything
    local only. Read by ``allow_outside_processing`` further down the same call."""
    with processing_locally(holds_local_only(collection_id)) as local:
        yield local


@contextmanager
def processing_locally(local_only: bool):
    """``local_processing`` for data that has no collection yet (a bundle
    being imported): the caller says whether any of it is local only."""
    if not local_only:
        yield False
        return
    token = _local_processing.set(True)
    try:
        yield True
    finally:
        _local_processing.reset(token)


def allow_outside_processing(provider: Any = None, *, external: Optional[bool] = None) -> bool:
    """Whether the step running now may call this service."""
    if not _local_processing.get():
        return True
    return not (provider_is_external(provider) if external is None else external)


def embedding_withheld(collection_id: Optional[str]) -> bool:
    """Whether this collection's text is kept from the embedding provider."""
    return embedding_is_external() and holds_local_only(collection_id)


class LocalOnlyEmbedding:
    """An embedding service that will not send a local-only collection's text to
    an outside provider.

    Refusing looks like the model being unreachable (``EmbeddingUnavailable``),
    which every caller already handles: sources index for keyword search and
    searches answer from keywords. Decided on each call, so marking a
    collection takes effect on the next one. Everything else is the wrapped
    service's.
    """

    def __init__(self, service: Any, collection_id: str):
        object.__setattr__(self, "_service", service)
        object.__setattr__(self, "_collection_id", collection_id)

    @property
    def __class__(self):  # isinstance() sees the wrapped service, as its callers expect
        return type(self._service)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._service, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._service, name, value)

    def _check(self) -> None:
        if embedding_withheld(self._collection_id):
            from services.embedder import EmbeddingUnavailable

            raise EmbeddingUnavailable(
                "This collection holds data marked local only, and this server's embedding provider is "
                "outside the network, so its text is not sent there. It is searched by keyword. Choose "
                "the built-in model or one on your own network in Settings to search it by meaning."
            )

    def embed_texts(self, *args: Any, **kwargs: Any) -> Any:
        self._check()
        return self._service.embed_texts(*args, **kwargs)

    def embed_query(self, *args: Any, **kwargs: Any) -> Any:
        self._check()
        return self._service.embed_query(*args, **kwargs)


def guard_embedding(service: Any, collection_id: Optional[str]) -> Any:
    if not collection_id or type(service) is LocalOnlyEmbedding:
        return service
    return LocalOnlyEmbedding(service, collection_id)


def public_payload() -> Dict[str, Any]:
    """What the UI needs to offer and explain the markings."""
    return {
        "classifications": catalog(),
        "embedding_external": embedding_is_external(),
        "classifications_locked": catalog_locked(),
        "export_policies": list(EXPORT_POLICIES),
    }


def guard_model_call(collection_id: str, provider: Any) -> None:
    """Refuse a model call about a collection that holds local-only data when
    the model is outside. For calls that already have their indexer in hand,
    and for each step of a background job, since a source may have been marked
    after the job began."""
    service = provider_destination(provider)
    if service:
        with outside_consumer(service):
            check_collection(collection_id)
