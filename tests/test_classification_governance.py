"""Classification/label governance fixes, as focused service-level tests.

Each test here locks in one of the December 2026 audit fixes at the layer the
fix lives in, independent of the audit reproductions in
tests/test_zz_audit_marking.py:

- the scan's automatic label suggestion never lowers its collection's label
  (the floor is applied where the suggestion is applied, in
  ``DocumentIndexer._apply_policy``), while a person's own override keeps
  winning (``governance.effective_sensitivity``);
- a person's label decision (set or cleared) outlives a re-add of the same
  bytes (``sensitivity_manual``);
- a folder sync keeps a changed file's marking, label and hold, keeps a
  renamed file's document, and never sends a marked file's new text to an
  outside embedding provider while the old row is gone;
- concurrent local-only holds each release only their own (``hold_local`` /
  ``release_local`` tokens);
- a re-index by extension keeps a marked collection local throughout;
- a data folder with "#" in its path does not hide marked documents;
- the marking catalogue: no two markings share a name, ids work in any
  alphabet, a new marking may take a name an older one gave up, an emptied
  catalogue stays emptied, saving it twice is not a change;
- ``normalize`` accepts a retired marking sent back unchanged, and only there;
- ``update_document_governance`` applies fields atomically and a request
  naming none changes nothing;
- read surfaces carry what is in force: the agent file list's label, a
  spreadsheet row's label and marking, a search result's marking.
"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import collections as collections_api
from api import deps, documents as documents_api, search as search_api
from config import settings
from services import data_controls as dc
from services import governance
from services.app_database import SQLiteBackend, app_db
from services.collection_service import collection_service
from services.config_manager import config_manager
from services.indexer_manager import indexer_manager
from tests.test_collection_bundle import env  # noqa: F401 - fixture
from tests.test_governance import (  # noqa: F401 - fixtures
    BENIGN, FakeEmbedder, _make_indexer, _write, fresh_db, indexer, open_client,
)

MARKING = "export_controlled"
# Notes with an (obviously fake) private key block: the scan's "secrets"
# category must see it and suggest a label. The audit file's constant is the
# same idea; this one is written out so the pattern is visible.
SECRET_TEXT = (
    "Deployment notes for the staging cluster.\n\n"
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIBOgIBAAJBAKrnPTc8dGqhaw9YgYI9Q8yxMfLgxY46Lv4uHTYf4u4ukQhBCNvUQ\n"
    "9aWZ0gQ3MBIFDAOBgNVHQ8BAf8EBAMCAaYwDQYJKoZIhvcNAQEEBQAw\n"
    "-----END RSA PRIVATE KEY-----\n"
)


@pytest.fixture()
def catalog(monkeypatch):
    """The built-in markings, whatever an earlier test saved."""
    monkeypatch.setattr(settings, "data_classifications", "")
    monkeypatch.setattr(settings, "controlled_data_hosts", "")


@pytest.fixture()
def api(env, monkeypatch):  # noqa: F811
    """The document, collection and search routes over real collections."""
    monkeypatch.setattr(deps, "_initialized", True)
    app = FastAPI()
    app.include_router(documents_api.router)
    app.include_router(collections_api.router)
    app.include_router(search_api.router)
    return TestClient(app, raise_server_exceptions=False)


def _new_collection(name="Handbooks"):
    return collection_service.create_collection(name=name, embedding_model="fake-embed")["id"]


def _upload(api, cid, name, data):
    r = api.post("/documents/upload", params={"collection_id": cid},
                 files=[("files", (name, data, "text/plain"))])
    assert r.status_code == 201, r.text
    return r.json()["document_ids"][0]


@pytest.fixture()
def sync_world(tmp_path, monkeypatch):
    """One collection whose index jobs run on the calling thread, and a folder to sync."""
    import services.upload_service as us

    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    ix = _make_indexer(tmp_path)
    docs_dir = tmp_path / "library"
    docs_dir.mkdir()
    monkeypatch.setitem(indexer_manager._indexers, "default", ix)
    monkeypatch.setattr(indexer_manager, "get_documents_path", lambda cid: docs_dir)
    monkeypatch.setattr(deps, "_initialized", True)
    svc = us.UploadService()

    def run_now(job):
        svc._cancel_flags.setdefault(job.job_id, False)
        job.target(*job.args)

    monkeypatch.setattr(svc, "_submit", run_now)
    root = tmp_path / "project"
    root.mkdir()
    (root / "readme.txt").write_text("The canteen opens at eight and closes at four. " * 10, encoding="utf-8")
    (root / "drawing.txt").write_text("The turbine blade tolerance is 12 microns at the root fillet. " * 10,
                                      encoding="utf-8")
    return {"indexer": ix, "service": svc, "root": root}


# ── The scan's suggestion vs a person's override ───────────────────────────


def test_a_manual_override_keeps_winning(catalog):
    # The standing contract: a document's own label is a person's decision
    # about the document and wins over the collection's.
    assert governance.effective_sensitivity({"sensitivity": "confidential"}, "public") == "public"
    assert governance.effective_sensitivity({"sensitivity": "restricted"}, None) == "restricted"
    assert governance.effective_sensitivity({}, None) == "internal"


def test_a_scan_suggestion_does_not_lower_a_restricted_collection(catalog, open_client, indexer,
                                                                    fresh_db):
    """The automatic label never reads below the collection's: the floor is
    applied when the scan's suggestion is applied, not merely masked at
    read time."""
    app_db.update_collection("default", sensitivity="restricted")
    r = open_client.post("/documents/upload",
                         files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})
    assert r.status_code == 201, r.text
    doc_id = r.json()["document_ids"][0]
    store = indexer.vector_store.metadata_store
    # The scan's "confidential" was raised to the collection's own label.
    assert store.get_document_info(doc_id)["sensitivity"] == "restricted"
    row = open_client.get("/documents").json()["documents"][0]
    assert row["sensitivity_effective"] == "restricted"


def test_a_scan_suggestion_below_an_ordinary_collection_stands(catalog, open_client, indexer):
    """The floor only raises: an internal collection keeps the scan's label."""
    r = open_client.post("/documents/upload",
                         files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})
    doc_id = r.json()["document_ids"][0]
    assert indexer.vector_store.metadata_store.get_document_info(doc_id)["sensitivity"] == "confidential"


# ── A label decision outlives a re-add of the same bytes ──────────────────


def test_a_cleared_label_stays_cleared_when_the_same_bytes_return(catalog, open_client, indexer):
    r = open_client.post("/documents/upload",
                         files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})
    doc_id = r.json()["document_ids"][0]
    store = indexer.vector_store.metadata_store
    assert store.get_document_info(doc_id)["sensitivity"] == "confidential"

    assert open_client.patch(f"/documents/{doc_id}/governance", json={"sensitivity": ""}).status_code == 200
    assert store.get_document_info(doc_id)["sensitivity"] is None

    open_client.post("/documents/upload",
                     files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})
    assert store.get_document_info(doc_id)["sensitivity"] is None


def test_a_set_label_stays_set_when_the_same_bytes_return(catalog, open_client, indexer):
    r = open_client.post("/documents/upload", files={"files": ("h.txt", BENIGN.encode(), "text/plain")})
    doc_id = r.json()["document_ids"][0]
    assert open_client.patch(f"/documents/{doc_id}/governance",
                             json={"sensitivity": "confidential"}).status_code == 200

    open_client.post("/documents/upload", files={"files": ("h.txt", BENIGN.encode(), "text/plain")})
    assert indexer.vector_store.metadata_store.get_document_info(doc_id)["sensitivity"] == "confidential"


# ── Folder sync: governance follows the file ───────────────────────────────


def _doc_at(ix, path):
    return next(d for d in ix.list_documents() if d["source_path"] == str(path))


def test_a_sync_carries_a_changed_files_governance(catalog, sync_world):
    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    svc.sync_folder(str(root), "default")
    path = (root / "drawing.txt").resolve()
    old = _doc_at(ix, path)
    governance.set_document_classification("default", old["document_id"], MARKING)
    governance.set_document_sensitivity("default", old["document_id"], "restricted")
    ix.vector_store.metadata_store.set_document_governance(
        old["document_id"], policy_status="quarantined", policy_flags={"reason": "hold"})

    (root / "drawing.txt").write_text(
        "The turbine blade tolerance is 9 microns at the root fillet. " * 10, encoding="utf-8")
    result = svc.sync_folder(str(root), "default")

    new = _doc_at(ix, path)
    assert new["document_id"] != old["document_id"]
    assert result["replaced_count"] == 1
    assert (new["classification"], new["sensitivity"], new["policy_status"]) == (
        MARKING, "restricted", "quarantined")
    assert dc.holds_local_only("default")


def test_a_sync_keeps_a_marked_collection_local_while_replacing(catalog, sync_world, monkeypatch):
    """The old row is deliberately kept until the replacement carries its
    governance, so the collection never opens up mid-swap — with no
    in-memory hold to lose."""
    from services.indexing.indexer import DocumentIndexer

    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    seen = []
    real = DocumentIndexer.index_prepared_documents

    def spy(self, prepared, **kw):
        seen.append(dc.holds_local_only("default"))
        return real(self, prepared, **kw)

    monkeypatch.setattr(DocumentIndexer, "index_prepared_documents", spy)
    svc.sync_folder(str(root), "default")
    governance.set_document_classification(
        "default", _doc_at(ix, (root / "drawing.txt").resolve())["document_id"], MARKING)
    seen.clear()   # only the replacement run matters below

    (root / "drawing.txt").write_text(
        "The turbine blade tolerance is 9 microns at the root fillet. " * 10, encoding="utf-8")
    svc.sync_folder(str(root), "default")

    # The marked old row was there for every embed call of the replacement.
    assert seen and all(seen), seen
    # Nothing was held in memory: the old row did the holding, and it has now
    # handed its marking to the new one.
    assert not dc.holds_a_local_hold("default")
    assert dc.holds_local_only("default")


def test_a_queued_replacement_keeps_the_marked_old_row_through_cancel_and_memory_loss(
        catalog, sync_world, monkeypatch):
    """The audit's fail-closed rule cannot live in process memory: a replaced
    source's marking survives a cancelled job and a lost queue."""
    from services.upload_service import UploadService

    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    svc.sync_folder(str(root), "default")
    old = _doc_at(ix, (root / "drawing.txt").resolve())
    governance.set_document_classification("default", old["document_id"], MARKING)
    (root / "drawing.txt").write_text(
        "The turbine blade tolerance is 9 microns at the root fillet. " * 10, encoding="utf-8")

    # The replacement waits behind other work rather than starting inline.
    monkeypatch.setattr(svc, "_submit", UploadService._submit.__get__(svc))
    monkeypatch.setattr(svc, "_dispatch", lambda: None)
    result = svc.sync_folder(str(root), "default")

    store = ix.vector_store.metadata_store
    previous = store.get_document_info(old["document_id"])
    assert previous is not None, "queued sync removed the only persisted copy of its source marking"
    assert previous["classification"] == MARKING
    # Losing process memory must not lose the restriction.
    with dc._kept_local_lock:
        dc._kept_local.clear()
    assert dc.holds_local_only("default")
    assert svc.cancel_job(result["job_id"]) == "cancelled"
    assert store.get_document_info(old["document_id"])["classification"] == MARKING
    assert dc.holds_local_only("default")


def test_a_sync_never_sends_a_marked_files_new_text_to_an_outside_embedder(catalog, sync_world, monkeypatch):
    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    sent = []

    class Counting(FakeEmbedder):
        def embed_texts(self, texts, progress_callback=None):
            sent.extend(texts)
            return super().embed_texts(texts, progress_callback)

    svc.sync_folder(str(root), "default")
    governance.set_document_classification(
        "default", _doc_at(ix, (root / "drawing.txt").resolve())["document_id"], MARKING)
    ix.embedding_service = dc.guard_embedding(Counting(), "default")
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    assert dc.embedding_withheld("default")

    (root / "drawing.txt").write_text(
        "The turbine blade tolerance is 9 microns at the root fillet. " * 10, encoding="utf-8")
    svc.sync_folder(str(root), "default")

    assert not [t for t in sent if "turbine" in t]


def test_a_sync_keeps_a_renamed_files_document_and_marking(catalog, sync_world):
    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    svc.sync_folder(str(root), "default", prune_missing=True)
    path = (root / "drawing.txt").resolve()
    old = _doc_at(ix, path)
    governance.set_document_classification("default", old["document_id"], MARKING)

    (root / "drawing.txt").rename(root / "drawing-rev-a.txt")
    result = svc.sync_folder(str(root), "default", prune_missing=True)
    svc.sync_folder(str(root), "default", prune_missing=True)

    row = ix.vector_store.metadata_store.get_document_info(old["document_id"])
    assert row is not None and row["classification"] == MARKING
    assert result["renamed_count"] == 1
    assert _doc_at(ix, (root / "drawing-rev-a.txt").resolve())["document_id"] == old["document_id"]


# ── Local-only holds are held and released per holder ──────────────────────


def test_concurrent_holds_each_release_only_their_own():
    a = dc.hold_local("c-holds")
    b = dc.hold_local("c-holds")
    assert dc.holds_local_only("c-holds")

    dc.release_local("c-holds", a)
    assert dc.holds_local_only("c-holds"), "one job's release must not drop another's hold"

    dc.release_local("c-holds", b)
    assert not dc.holds_local_only("c-holds")

    # Releasing a spent token is a no-op, not an error.
    dc.release_local("c-holds", a)


def test_nested_keeping_local_contexts_release_innermost_first():
    with dc.keeping_local("c-nested", True):
        assert dc.holds_local_only("c-nested")
        with dc.keeping_local("c-nested", True):
            assert dc.holds_local_only("c-nested")
        assert dc.holds_local_only("c-nested"), "the outer job still holds"
    assert not dc.holds_local_only("c-nested")


# ── Re-index by extension stays local throughout ───────────────────────────


def test_extension_reindex_keeps_a_marked_collection_local_throughout(catalog, api, monkeypatch):
    from services import reindex_service as rs
    from services.indexing.indexer import DocumentIndexer

    cid = _new_collection()
    doc_id = _upload(api, cid, "drawing.txt",
                     b"The turbine blade tolerance is 12 microns at the root fillet. " * 20)
    assert api.patch(f"/documents/{doc_id}/governance", params={"collection_id": cid},
                     json={"classification": MARKING}).status_code == 200
    assert dc.holds_local_only(cid)

    seen = []
    real = DocumentIndexer.index_prepared_documents

    def spy(self, prepared, **kw):
        seen.append(dc.holds_local_only(cid))
        return real(self, prepared, **kw)

    monkeypatch.setattr(DocumentIndexer, "index_prepared_documents", spy)
    service = rs.ReindexService()
    job_id = app_db.create_reindex_job({"collection_id": cid, "extensions": [".txt"], "scope": "extensions"})
    service._run_extension_reindex(job_id=job_id, collection_id=cid,
                                   documents_dir=collection_service.get_documents_path(cid),
                                   extensions=[".txt"], indexer_provider=indexer_manager.get_indexer)

    assert seen and all(seen), seen
    assert not dc.holds_a_local_hold(cid)


# ── The data folder's name must not matter ────────────────────────────────


def test_marked_documents_are_seen_from_a_folder_with_a_hash_in_its_name(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "clio #2" / "collections")
    cid = collection_service.create_collection(name="drawings", embedding_model="fake-embed")["id"]
    ix = _make_indexer(collection_service.base_dir / cid)
    doc = ix.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id=cid)
    ix.vector_store.metadata_store.set_document_governance(doc.document_id, classification=MARKING)

    assert dc.holds_local_only(cid) is True
    assert dc._document_markings(cid) == {doc.document_id: MARKING}


# ── The catalogue ──────────────────────────────────────────────────────────


def test_two_markings_cannot_share_a_name(catalog):
    with pytest.raises(ValueError):
        dc.clean_catalog([{"id": "cui", "label": "CUI", "local_only": True},
                          {"id": "proprietary", "label": "cui", "local_only": False}])


def test_a_marking_can_be_named_in_another_alphabet(catalog, monkeypatch):
    cleaned = dc.clean_catalog([{"label": "Секретно", "local_only": True}])
    assert cleaned[0]["label"] == "Секретно" and cleaned[0]["id"]
    # The catalogue is stored as JSON — non-ASCII names come back as \u
    # escapes and must still normalize to the marking itself.
    monkeypatch.setattr(settings, "data_classifications", json.dumps(cleaned))
    assert dc.normalize(cleaned[0]["id"]) == cleaned[0]["id"]


def test_a_new_marking_can_take_a_name_an_older_one_gave_up(catalog):
    cleaned = dc.clean_catalog([{"id": "internal_note", "label": "Draft", "local_only": False},
                                {"label": "Internal note", "local_only": True}])
    assert len({m["id"] for m in cleaned}) == 2


def test_an_explicit_duplicate_id_is_refused(catalog):
    with pytest.raises(ValueError):
        dc.clean_catalog([{"id": "cui", "label": "CUI"}, {"id": "cui", "label": "CUI"}])


def test_an_emptied_catalogue_stays_emptied_after_a_restart(catalog, fresh_db):
    try:
        assert config_manager.update_config({"data_classifications": []})["success"]
        assert dc.catalog() == []

        indexer_manager._apply_db_config()   # what a start does with the saved settings

        assert dc.catalog() == []
    finally:
        settings.data_classifications = ""


def test_saving_the_same_catalogue_twice_is_not_a_change(catalog, fresh_db):
    try:
        wanted = [{"label": "Attorney-client", "local_only": True}]
        assert "data_classifications" in config_manager.update_config(
            {"data_classifications": wanted})["changed_fields"]
        shown = config_manager.get_current_config()["data_classifications"]
        again = config_manager.update_config({"data_classifications": shown})
        assert "data_classifications" not in again["changed_fields"]
    finally:
        settings.data_classifications = ""


def test_a_retired_marking_is_accepted_back_unchanged_only_where_it_already_is(catalog, monkeypatch):
    assert dc.normalize("cui") == "cui"
    monkeypatch.setattr(settings, "data_classifications", json.dumps([{"label": "Proprietary"}]))
    # CUI is now retired: unknown on its own, accepted unchanged where it is.
    with pytest.raises(ValueError):
        dc.normalize("cui")
    assert dc.normalize("cui", current="cui") == "cui"
    # It cannot move to a row that does not carry it.
    with pytest.raises(ValueError):
        dc.normalize("cui", current="proprietary")


# ── The atomic document governance change ─────────────────────────────────


def test_update_document_governance_changes_only_the_fields_it_names(catalog, indexer, tmp_path):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    store = indexer.vector_store.metadata_store

    out = governance.update_document_governance("default", doc.document_id, sensitivity="confidential")
    assert out["sensitivity"] == "confidential"
    assert store.get_document_info(doc.document_id)["classification"] is None

    # A call naming no field changes nothing (the route passes none through).
    out = governance.update_document_governance("default", doc.document_id)
    assert out == {"document_id": doc.document_id}
    assert store.get_document_info(doc.document_id)["sensitivity"] == "confidential"


def test_update_document_governance_refuses_the_whole_change_on_a_bad_value(catalog, indexer, tmp_path):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    store = indexer.vector_store.metadata_store

    with pytest.raises(ValueError):
        governance.update_document_governance("default", doc.document_id,
                                              sensitivity="public", classification="no_such_marking")
    info = store.get_document_info(doc.document_id)
    assert info["sensitivity"] is None and info["classification"] is None
    assert not app_db.list_audit_events(action="document.sensitivity")


def test_update_document_governance_accepts_a_retired_marking_unchanged(catalog, indexer, tmp_path,
                                                                         monkeypatch):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    governance.update_document_governance("default", doc.document_id, classification="cui")
    monkeypatch.setattr(settings, "data_classifications", json.dumps([{"label": "Proprietary"}]))
    out = governance.update_document_governance("default", doc.document_id,
                                                sensitivity="confidential", classification="cui")
    assert out["classification"] == "cui"


# ── Read surfaces say what is in force ─────────────────────────────────────


def test_the_agent_file_list_gives_the_label_in_force(catalog, indexer, tmp_path):
    from services import mcp_server as mcp

    indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    app_db.update_collection("default", sensitivity="confidential")

    listed = mcp.list_documents_payload("default", 10, 0, None, None, "newest")["documents"][0]
    assert listed["sensitivity"] == "confidential"


def test_a_spreadsheet_row_carries_its_documents_label_and_marking(catalog, open_client):
    csv = b"sku,item,stock\nKX-4471,copper kettle,12\n"
    r = open_client.post("/documents/upload",
                         files={"files": ("stock.csv", csv, "text/csv")})
    doc_id = r.json()["document_ids"][0]
    open_client.patch(f"/documents/{doc_id}/governance",
                      json={"sensitivity": "restricted", "classification": "cui"})

    found = open_client.post("/search", json={"query": "KX-4471", "top_k": 5, "mode": "keyword"}).json()["results"]
    rows = [x for x in found if x["document_id"] == doc_id]
    assert rows
    assert {x["sensitivity"] for x in rows} == {"restricted"}
    assert {x.get("classification") for x in rows} == {"cui"}


def test_a_search_result_carries_its_sources_marking(catalog, open_client, indexer, tmp_path):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    open_client.patch(f"/documents/{doc.document_id}/governance", json={"classification": "cui"})

    hit = open_client.post("/search", json={"query": "holiday policy", "top_k": 3}).json()["results"][0]
    assert hit["document_id"] == doc.document_id
    assert hit.get("classification") == "cui"
