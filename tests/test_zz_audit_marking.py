"""Audit, December 2026: classification markings and sensitivity labels.

Inherited audit reproductions, retained as regression tests. They cover
classification and sensitivity decisions across mutation, copy, sync, and
read/export surfaces.

Embeddings are faked, so no model loads. Everything else (routes, indexing,
jobs, the databases) is the real code.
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
from tests.test_collection_bundle import SignedEmbedder, _wait, env  # noqa: F401 - fixture
from tests.test_governance import (  # noqa: F401 - fixtures
    BENIGN, FakeEmbedder, _make_indexer, _write, fresh_db, indexer, open_client,
)

MARKING = "export_controlled"
TEXT_A = b"Staff accrue 25 days of holiday a year. " * 20
TEXT_B = b"The turbine blade tolerance is 12 microns at the root fillet. " * 20
SECRET_TEXT = ("Deployment notes for the staging cluster.\n\n-----BEGIN RSA PRIVATE KEY-----\n"
               "MIIEowIBAAKCAQEAxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyz\n-----END RSA PRIVATE KEY-----\n")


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


def _new_collection(name="Handbooks"):
    return collection_service.create_collection(name=name, embedding_model="fake-embed")["id"]


def _upload(api, cid, name, data):
    r = api.post("/documents/upload", params={"collection_id": cid}, files=[("files", (name, data, "text/plain"))])
    assert r.status_code == 201, r.text
    return r.json()["document_ids"][0]


def _row(cid, document_id):
    return indexer_manager.get_indexer(cid).vector_store.metadata_store.get_document_info(document_id)


def _marked_collection(api):
    """A collection of two sources, one of them marked export controlled and labelled restricted."""
    cid = _new_collection()
    drawing = _upload(api, cid, "drawing.txt", TEXT_B)
    _upload(api, cid, "handbook.txt", TEXT_A)
    marked = api.patch(f"/documents/{drawing}/governance", params={"collection_id": cid},
                       json={"classification": MARKING, "sensitivity": "restricted"})
    assert marked.status_code == 200, marked.text
    assert dc.holds_local_only(cid)
    return cid, drawing


# ── 1. A copy of a collection drops the marking on each source ───────────────


def test_a_copy_of_a_collection_keeps_the_marking_and_label_on_each_source(catalog, api):
    """docs/CLASSIFICATION.md: "A clone copies the marking the same way." Read access is enough to copy."""
    cid, drawing = _marked_collection(api)

    made = api.post(f"/api/collections/{cid}/clone", json={"name": "copy"})
    assert made.status_code == 201, made.text
    copy = made.json()
    assert _wait(copy["job_id"])["status"] == "completed"

    row = _row(copy["id"], drawing)
    assert row is not None
    kept = {"classification": row["classification"], "sensitivity": row["sensitivity"],
            "collection_local_only": dc.holds_local_only(copy["id"])}
    assert kept == {"classification": MARKING, "sensitivity": "restricted", "collection_local_only": True}


def test_a_copy_of_a_collection_with_a_marked_source_is_closed_to_agents(catalog, api):
    cid, _ = _marked_collection(api)

    copy = api.post(f"/api/collections/{cid}/clone", json={"name": "copy"}).json()
    assert _wait(copy["job_id"])["status"] == "completed"

    with dc.outside_consumer("an MCP client"):
        with pytest.raises(dc.ExternalServiceBlocked):
            deps.get_indexer(copy["id"])


def test_copying_a_collection_does_not_send_a_marked_source_to_a_hosted_embedder(catalog, api, monkeypatch):
    cid, _ = _marked_collection(api)
    sent = []
    real = SignedEmbedder.embed_texts

    def spy(self, texts, progress_callback=None):
        sent.extend(texts)
        return real(self, texts, progress_callback=progress_callback)

    monkeypatch.setattr(SignedEmbedder, "embed_texts", spy)
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    assert dc.embedding_is_external()

    copy = api.post(f"/api/collections/{cid}/clone", json={"name": "copy"}).json()
    assert _wait(copy["job_id"])["status"] == "completed"

    assert not [t for t in sent if "turbine" in t]


# ── 2. A synced folder: a changed or renamed file loses everything decided about it ──


def test_a_synced_file_that_changes_keeps_its_marking_label_and_hold(catalog, sync_world):
    """An upload of a new version carries all three (governance.retire_older_versions). A sync does not."""
    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    store = ix.vector_store.metadata_store
    svc.sync_folder(str(root), "default")
    path = str((root / "drawing.txt").resolve())
    old = next(d for d in ix.list_documents() if d["source_path"] == path)
    governance.set_document_classification("default", old["document_id"], MARKING)
    governance.set_document_sensitivity("default", old["document_id"], "restricted")
    store.set_document_governance(old["document_id"], policy_status="quarantined", policy_flags={"reason": "hold"})
    assert dc.holds_local_only("default")

    (root / "drawing.txt").write_text("The turbine blade tolerance is 9 microns at the root fillet. " * 10,
                                      encoding="utf-8")
    svc.sync_folder(str(root), "default")

    new = next(d for d in ix.list_documents() if d["source_path"] == path)
    assert new["document_id"] != old["document_id"]
    kept = {"classification": new["classification"], "sensitivity": new["sensitivity"],
            "policy_status": new["policy_status"], "collection_local_only": dc.holds_local_only("default")}
    assert kept == {"classification": MARKING, "sensitivity": "restricted", "policy_status": "quarantined",
                    "collection_local_only": True}


def test_a_changed_synced_file_is_not_sent_to_a_hosted_embedder_once_marked(catalog, sync_world, monkeypatch):
    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    sent = []

    class Counting(FakeEmbedder):
        def embed_texts(self, texts, progress_callback=None):
            sent.extend(texts)
            return super().embed_texts(texts, progress_callback)

    svc.sync_folder(str(root), "default")
    path = str((root / "drawing.txt").resolve())
    old = next(d for d in ix.list_documents() if d["source_path"] == path)
    governance.set_document_classification("default", old["document_id"], MARKING)
    ix.embedding_service = dc.guard_embedding(Counting(), "default")
    ix.collection_id = "default"
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    assert dc.embedding_withheld("default")

    (root / "drawing.txt").write_text("The turbine blade tolerance is 9 microns at the root fillet. " * 10,
                                      encoding="utf-8")
    svc.sync_folder(str(root), "default")

    assert not [t for t in sent if "turbine" in t]


def test_a_synced_file_that_is_renamed_keeps_its_marking(catalog, sync_world):
    """The first sync after the rename removes the source (its bytes are "unchanged", its old path is
    gone); the second adds it back as a new, unmarked source."""
    ix, svc, root = sync_world["indexer"], sync_world["service"], sync_world["root"]
    svc.sync_folder(str(root), "default", prune_missing=True)
    path = str((root / "drawing.txt").resolve())
    old = next(d for d in ix.list_documents() if d["source_path"] == path)
    governance.set_document_classification("default", old["document_id"], MARKING)

    (root / "drawing.txt").rename(root / "drawing-rev-a.txt")
    svc.sync_folder(str(root), "default", prune_missing=True)
    svc.sync_folder(str(root), "default", prune_missing=True)

    rows = {d["document_id"]: d for d in ix.list_documents()}
    assert old["document_id"] in rows, sorted(d["filename"] for d in rows.values())
    assert rows[old["document_id"]]["classification"] == MARKING


# ── 3. Re-index by extension: the collection is not local only while its marked source is swapped ──


def test_reindexing_by_extension_keeps_the_collection_local_throughout(catalog, api, monkeypatch):
    """The full re-index holds it (data_controls.keeping_local); this one does not."""
    from services import reindex_service as rs
    from services.indexing.indexer import DocumentIndexer

    cid, _ = _marked_collection(api)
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

    assert app_db.get_reindex_job(job_id)["status"] == "completed"
    assert seen and all(seen), seen


# ── 4. A data folder with "#" in its path: a marked collection reads as unmarked ──


def test_a_marked_source_is_seen_when_the_data_folder_has_a_hash_in_its_name(catalog, tmp_path, monkeypatch):
    """"file:<path>?mode=ro" is cut at the "#": sqlite opens (and creates) another file, finds no
    documents table and reports nothing marked."""
    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "clio #2" / "collections")
    cid = collection_service.create_collection(name="drawings", embedding_model="fake-embed")["id"]
    ix = _make_indexer(collection_service.base_dir / cid)
    doc = ix.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id=cid)
    ix.vector_store.metadata_store.set_document_governance(doc.document_id, classification=MARKING)
    assert (collection_service.get_indexes_path(cid) / "metadata.db").exists()

    # The collection is not open: after a restart, or when collections are listed for an agent.
    assert dc.holds_local_only(cid) is True


# ── 5. A marking taken off the list ──────────────────────────────────────────


def test_a_collection_whose_marking_was_retired_can_still_be_edited(catalog, open_client, fresh_db, monkeypatch):
    cid = open_client.post("/api/collections", json={"name": "drawings"}).json()["id"]
    assert open_client.put(f"/api/collections/{cid}", json={"classification": "cui"}).status_code == 200
    # The administrator takes CUI off the list. The collection keeps it, and stays local only.
    monkeypatch.setattr(settings, "data_classifications", json.dumps([{"label": "Proprietary"}]))
    assert dc.collection_local_only(cid)

    # The edit dialog posts the whole form, marking included (frontend/src/App.vue, saveEditCollection).
    saved = open_client.put(f"/api/collections/{cid}", json={
        "name": "drawings 2026", "description": "", "sensitivity": "internal", "classification": "cui"})

    assert saved.status_code == 200, saved.text
    assert saved.json()["name"] == "drawings 2026" and saved.json()["classification"] == "cui"


def test_a_source_keeps_a_retired_marking_that_is_sent_back_unchanged(catalog, open_client, indexer, tmp_path,
                                                                    monkeypatch):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    url = f"/documents/{doc.document_id}/governance"
    assert open_client.patch(url, json={"classification": "cui"}).status_code == 200
    monkeypatch.setattr(settings, "data_classifications", json.dumps([{"label": "Proprietary"}]))

    same = open_client.patch(url, json={"sensitivity": "confidential", "classification": "cui"})

    assert same.status_code == 200, same.text
    info = indexer.vector_store.metadata_store.get_document_info(doc.document_id)
    assert (info["classification"], info["sensitivity"]) == ("cui", "confidential")


def test_an_emptied_catalogue_is_still_empty_after_a_restart(catalog, fresh_db):
    try:
        assert config_manager.update_config({"data_classifications": []})["success"]
        assert dc.catalog() == []

        indexer_manager._apply_db_config()   # what a start does with the saved settings

        assert dc.catalog() == []
    finally:
        settings.data_classifications = ""


# ── 6. A request that is refused, or says nothing, still changes things ──────


def test_a_governance_patch_with_no_fields_changes_nothing(catalog, open_client, indexer, tmp_path):
    """api/documents.py: "A field that is left out is left alone." """
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    url = f"/documents/{doc.document_id}/governance"
    assert open_client.patch(url, json={"sensitivity": "confidential"}).status_code == 200

    assert open_client.patch(url, json={}).status_code == 200

    assert indexer.vector_store.metadata_store.get_document_info(doc.document_id)["sensitivity"] == "confidential"


def test_a_refused_governance_change_changes_nothing(catalog, open_client, indexer, tmp_path):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    url = f"/documents/{doc.document_id}/governance"

    refused = open_client.patch(url, json={"sensitivity": "public", "classification": "no_such_marking"})

    assert refused.status_code == 400
    assert indexer.vector_store.metadata_store.get_document_info(doc.document_id)["sensitivity"] is None
    assert not app_db.list_audit_events(action="document.sensitivity")


def test_a_refused_collection_save_leaves_no_unmarking_in_the_audit_trail(catalog, open_client, fresh_db):
    cid = open_client.post("/api/collections", json={"name": "drawings"}).json()["id"]
    assert open_client.put(f"/api/collections/{cid}", json={"classification": "cui"}).status_code == 200

    refused = open_client.put(f"/api/collections/{cid}", json={
        "classification": "", "sensitivity": "public", "chunk_size": "big"})

    assert refused.status_code == 400
    row = open_client.get(f"/api/collections/{cid}").json()
    assert (row["classification"], row["sensitivity"]) == ("cui", "internal")
    recorded = [json.loads(e["detail"]) for e in app_db.list_audit_events(action="collection.classification")]
    assert [d["to"] for d in recorded] == ["cui"]
    assert not app_db.list_audit_events(action="collection.sensitivity")


# ── 7. The label the scan suggests ───────────────────────────────────────────


def test_a_secret_found_in_a_file_does_not_lower_the_label_of_a_restricted_collection(catalog, open_client, indexer):
    """The scan writes "confidential" as the document's own label, and a document's own label wins."""
    app_db.update_collection("default", sensitivity="restricted")
    r = open_client.post("/documents/upload", files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})
    assert r.status_code == 201, r.text

    row = open_client.get("/documents").json()["documents"][0]

    assert row["sensitivity_effective"] == "restricted", row["sensitivity"]


def test_a_label_a_person_took_off_stays_off_when_the_file_is_added_again(catalog, open_client, indexer):
    r = open_client.post("/documents/upload", files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})
    doc_id = r.json()["document_ids"][0]
    store = indexer.vector_store.metadata_store
    assert store.get_document_info(doc_id)["sensitivity"] == "confidential"
    assert open_client.patch(f"/documents/{doc_id}/governance", json={"sensitivity": ""}).status_code == 200
    assert store.get_document_info(doc_id)["sensitivity"] is None

    open_client.post("/documents/upload", files={"files": ("keys.txt", SECRET_TEXT.encode(), "text/plain")})

    assert store.get_document_info(doc_id)["sensitivity"] is None


# ── 8. Read paths that disagree or leave the marking out ─────────────────────


def test_the_agent_file_list_gives_the_label_in_force(catalog, indexer, tmp_path):
    """MCP list_documents and GET /api/v1/collections/{id}/documents share this payload. Their
    "sensitivity" is the document's own override; in search results, read_document and the ask
    sources the same key is the label in force."""
    from services import mcp_server as mcp

    indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    app_db.update_collection("default", sensitivity="confidential")

    listed = mcp.list_documents_payload("default", 10, 0, None, None, "newest")["documents"][0]

    assert listed.get("sensitivity") == "confidential"


def test_a_spreadsheet_row_in_search_carries_its_documents_label(catalog, open_client, indexer):
    csv = b"sku,item,stock\nKX-4471,copper kettle,12\nKX-9902,steel ladle,40\n"
    r = open_client.post("/documents/upload", files={"files": ("stock.csv", csv, "text/csv")})
    assert r.status_code == 201, r.text
    doc_id = r.json()["document_ids"][0]
    assert open_client.patch(f"/documents/{doc_id}/governance", json={"sensitivity": "restricted"}).status_code == 200

    found = open_client.post("/search", json={"query": "KX-4471", "top_k": 5, "mode": "keyword"}).json()["results"]

    rows = [r for r in found if r["document_id"] == doc_id]
    assert rows, found
    assert {r["sensitivity"] for r in rows} == {"restricted"}


def test_the_file_list_export_says_how_each_source_is_marked(catalog, open_client, indexer, tmp_path):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    open_client.patch(f"/documents/{doc.document_id}/governance", json={"classification": "cui"})
    app_db.update_collection("default", sensitivity="confidential")

    line = json.loads(open_client.get("/documents/export?format=jsonl").text.splitlines()[0])

    assert {"classification": line.get("classification"), "sensitivity": line.get("sensitivity")} == {
        "classification": "cui", "sensitivity": "confidential"}


def test_a_search_result_says_how_its_source_is_marked(catalog, open_client, indexer, tmp_path):
    doc = indexer.index_document(_write(tmp_path, "h.txt", BENIGN), "h.txt", collection_id="default")
    assert open_client.patch(f"/documents/{doc.document_id}/governance",
                             json={"classification": "cui"}).status_code == 200

    hit = open_client.post("/search", json={"query": "holiday policy", "top_k": 3}).json()["results"][0]

    assert hit["document_id"] == doc.document_id
    assert hit.get("classification") == "cui"


# ── 9. The list of markings: checked by ids the administrator never sees ─────


def test_two_markings_cannot_share_a_name(catalog):
    """Renaming "Proprietary" to "CUI" leaves two entries called CUI, one of them a label only."""
    with pytest.raises(ValueError):
        dc.clean_catalog([{"id": "cui", "label": "CUI", "local_only": True},
                          {"id": "proprietary", "label": "cui", "local_only": False}])


def test_a_new_marking_can_take_the_name_an_older_one_gave_up(catalog):
    """"Internal note" was renamed to "Draft" (its id stays internal_note); a new "Internal note"
    is then refused as "Two markings are both called 'Internal note'"."""
    cleaned = dc.clean_catalog([{"id": "internal_note", "label": "Draft", "local_only": False},
                                {"label": "Internal note", "local_only": True}])
    assert len({m["id"] for m in cleaned}) == 2


def test_a_marking_can_be_named_in_another_alphabet(catalog):
    cleaned = dc.clean_catalog([{"label": "Секретно", "local_only": True}])
    assert cleaned[0]["label"] == "Секретно" and cleaned[0]["id"]


def test_saving_the_same_catalogue_twice_is_not_a_change(catalog, fresh_db):
    """The audit trail's config.update names data_classifications on every save of the panel."""
    try:
        wanted = [{"label": "Attorney-client", "local_only": True}]
        assert "data_classifications" in config_manager.update_config({"data_classifications": wanted})["changed_fields"]
        shown = config_manager.get_current_config()["data_classifications"]
        again = config_manager.update_config({"data_classifications": shown})
        assert "data_classifications" not in again["changed_fields"]
    finally:
        settings.data_classifications = ""
