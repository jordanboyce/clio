"""A model's own code runs only when an operator chose the model.

sentence-transformers with trust_remote_code=True downloads a repository's
Python and runs it with the server's privileges. Clio used to pass it for
every model name, and every collection may name its own model, so anyone who
could create a collection could make the server run code from a repository
they control. Now only the catalog models that need it, and EMBEDDING_MODEL
(which only an operator sets), are trusted; and a collection model outside
the catalog is an admin's choice, as the server-wide model already was.
"""

import sys
import types

import pytest

import config
from config import settings as _import_time_settings
from services import embedder
from tests.test_access_tiers import ADMIN, admin_gate  # noqa: F401  (fixture)
from tests.test_private_collections import (  # noqa: F401  (fixtures)
    ALICE, _as, fresh_db, private_client, private_mode,
)

UNVETTED = "someone/unvetted-embedder"
CATALOG = "BAAI/bge-small-en-v1.5"


def _settings_objects():
    objs = {id(_import_time_settings): _import_time_settings}
    objs.setdefault(id(config.settings), config.settings)
    return list(objs.values())


@pytest.fixture()
def fake_sentence_transformers(monkeypatch):
    """Record how SentenceTransformer is called, without torch or a network."""
    calls = []

    class SentenceTransformer:
        def __init__(self, name, **kwargs):
            calls.append((name, kwargs))
            if kwargs.get("local_files_only"):
                raise OSError("not in the local cache")
            if not kwargs.get("trust_remote_code") and name == "needs/custom-code":
                raise ValueError("The repository needs trust_remote_code=True to load its configuration")

        def get_sentence_embedding_dimension(self):
            return 384

    module = types.ModuleType("sentence_transformers")
    module.SentenceTransformer = SentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    return calls


def test_only_catalog_models_that_need_it_and_the_operators_model_are_trusted(monkeypatch):
    for s in _settings_objects():
        monkeypatch.setattr(s, "embedding_model", "operator/chosen-model")
    assert embedder.trusts_remote_code("nomic-ai/nomic-embed-text-v1.5")
    assert embedder.trusts_remote_code("jinaai/jina-embeddings-v2-base-code")
    assert embedder.trusts_remote_code("operator/chosen-model")
    assert not embedder.trusts_remote_code(UNVETTED)
    assert not embedder.trusts_remote_code(CATALOG)  # needs no code of its own
    assert not embedder.trusts_remote_code("")


def test_a_collection_model_is_loaded_without_its_code(fake_sentence_transformers):
    embedder.EmbeddingService(model_name=UNVETTED)

    assert fake_sentence_transformers, "SentenceTransformer was not called"
    assert all(kwargs["trust_remote_code"] is False for _, kwargs in fake_sentence_transformers)


def test_a_trusted_model_still_loads_with_its_code(fake_sentence_transformers):
    embedder.EmbeddingService(model_name="nomic-ai/nomic-embed-text-v1.5")

    assert all(kwargs["trust_remote_code"] is True for _, kwargs in fake_sentence_transformers)


def test_a_model_that_needs_code_is_refused_with_the_way_out(fake_sentence_transformers):
    with pytest.raises(RuntimeError, match="EMBEDDING_MODEL"):
        embedder.EmbeddingService(model_name="needs/custom-code")


# ── Who may name a model outside the catalog ────────────────────────────────


def _collection(client, headers=None, **body):
    return client.post("/api/collections", json={"name": "Drawings", **body}, headers=headers or _as(ALICE))


def test_a_user_may_create_a_collection_with_a_catalog_model(private_client, admin_gate):  # noqa: F811
    assert _collection(private_client, embedding_model=CATALOG).status_code == 201


def test_a_user_may_not_create_a_collection_with_an_unvetted_model(private_client, admin_gate):  # noqa: F811
    r = _collection(private_client, embedding_model=UNVETTED)

    assert r.status_code == 403
    assert "not in the catalog" in r.json()["detail"]


def test_a_user_may_not_move_their_collection_to_an_unvetted_model(private_client, admin_gate):  # noqa: F811
    cid = _collection(private_client).json()["id"]

    put = private_client.put(f"/api/collections/{cid}", json={"embedding_model": UNVETTED}, headers=_as(ALICE))
    reindex = private_client.post(f"/api/collections/{cid}/reindex", json={"embedding_model": UNVETTED},
                                  headers=_as(ALICE))
    clone = private_client.post(f"/api/collections/{cid}/clone", json={"embedding_model": UNVETTED},
                                headers=_as(ALICE))

    assert (put.status_code, reindex.status_code, clone.status_code) == (403, 403, 403)


def test_an_admin_may_choose_a_model_outside_the_catalog(private_client, admin_gate):  # noqa: F811
    cid = _collection(private_client, headers=_as(ADMIN)).json()["id"]

    r = private_client.put(f"/api/collections/{cid}", json={"embedding_model": UNVETTED}, headers=_as(ADMIN))

    assert r.status_code == 200
    assert r.json()["embedding_model"] == UNVETTED


def test_a_clone_model_must_be_a_name(private_client, admin_gate):  # noqa: F811
    cid = _collection(private_client).json()["id"]

    r = private_client.post(f"/api/collections/{cid}/clone", json={"embedding_model": ["a", "b"]},
                            headers=_as(ALICE))

    assert r.status_code == 400
