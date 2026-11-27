"""What happens to a person's sources when something goes wrong part-way.

Each test here is a defect found by auditing the app in November 2026 and is
written as the behaviour that should hold: an import that names a file outside
the collection, a re-index that forgot what people had decided, a collection
that could be created but never opened, and the leftovers of a half-done
upload, copy, import or delete.
"""

import asyncio
import json
import os
import shutil
import sqlite3
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import collections as collections_api
from api import deps, documents as documents_api, search as search_api
from services import collection_bundle as cb
from services import data_controls, reindex_service as rs
from services.app_database import app_db
from services.collection_service import checked_collection_settings, collection_service
from services.indexer_manager import indexer_manager
from services.safe_names import MAX_NAME_BYTES, safe_upload_name, stored_path
from services.upload_service import upload_service
from tests.test_collection_bundle import SignedEmbedder, _source_collection, _wait, env  # noqa: F401 - fixture

TEXT_A = b"Staff accrue 25 days of holiday a year. " * 20
TEXT_B = b"Expenses are reimbursed within thirty days. " * 20


@pytest.fixture()
def api(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(deps, "_initialized", True)
    app = FastAPI()
    app.include_router(documents_api.router)
    app.include_router(collections_api.router)
    app.include_router(search_api.router)
    return TestClient(app, raise_server_exceptions=False)


def _new_collection(name="Handbooks"):
    return collection_service.create_collection(name=name, embedding_model="fake-embed")["id"]


def _upload(api, cid, name, data):
    return api.post("/documents/upload", params={"collection_id": cid},
                    files=[("files", (name, data, "text/plain"))])


def _files(cid):
    return sorted(p.name for p in collection_service.get_documents_path(cid).iterdir() if p.is_file())


def _listed(cid):
    return sorted(d["filename"] for d in indexer_manager.get_indexer(cid).vector_store.metadata_store.list_documents())


def _rewrite_bundle(src_zip, dst_zip, tmp, *, database=None, manifest=None):
    """Copy a bundle, letting the caller edit its metadata.db or its manifest."""
    work = tmp / "rewrite"
    work.mkdir()
    with zipfile.ZipFile(src_zip) as zf:
        zf.extractall(work)
    if database:
        conn = sqlite3.connect(work / "indexes" / "metadata.db")
        database(conn)
        conn.commit()
        conn.close()
    if manifest:
        data = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
        manifest(data)
        (work / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    with zipfile.ZipFile(dst_zip, "w") as out:
        for p in sorted(work.rglob("*")):
            if p.is_file():
                out.write(p, p.relative_to(work).as_posix())
    shutil.rmtree(work)
    return dst_zip


# ── A stored name is never a way out of the collection's folder ──────────────


def test_an_imported_bundle_cannot_name_a_file_outside_the_collection(env, api):  # noqa: F811
    """The download route served it and the delete route removed it."""
    secret = env / "server-secret.txt"
    secret.write_text("AUTH_PASSWORD=hunter2", encoding="utf-8")
    cid, (doc_a, _) = _source_collection(env)
    path, _ = cb.export_collection(cid, include_sources=False)
    crafted = _rewrite_bundle(path, env / "crafted.clio.zip", env, database=lambda conn: conn.execute(
        "UPDATE documents SET filename = ? WHERE document_id = ?", (str(secret), doc_a)))

    result = cb.import_collection(crafted, owner_id="default", actor="mallory")
    _wait(result["job_id"])
    new_cid = result["id"]

    stored = indexer_manager.get_indexer(new_cid).vector_store.metadata_store.get_document_info(doc_a)
    assert stored["filename"] == "server-secret.txt"
    served = api.get(f"/documents/{doc_a}/pdf", params={"collection_id": new_cid})
    assert b"hunter2" not in served.content
    api.delete(f"/documents/{doc_a}", params={"collection_id": new_cid})
    assert secret.read_text(encoding="utf-8") == "AUTH_PASSWORD=hunter2"


@pytest.mark.parametrize("name", ["/etc/passwd", "C:\\Windows\\win.ini", "../../app.db", "sub/dir/a.txt"])
def test_a_stored_name_always_resolves_inside_the_folder(tmp_path, name):
    assert stored_path(tmp_path, name).parent == tmp_path


@pytest.mark.parametrize("name", ["", ".", "..", "dir/"])
def test_a_stored_name_with_no_file_in_it_is_refused(tmp_path, name):
    if name == "dir/":
        assert stored_path(tmp_path, name) == tmp_path / "dir"
        return
    with pytest.raises(ValueError):
        stored_path(tmp_path, name)


def test_upload_names_on_a_windows_server():
    assert safe_upload_name("Q:notes.txt", windows=True) == "Q_notes.txt"
    assert safe_upload_name("CON.txt", windows=True) == "_CON.txt"
    assert safe_upload_name("what<is>this?.md", windows=True) == "what_is_this_.md"
    assert safe_upload_name("a.txt:stream.txt", windows=True) == "a.txt_stream.txt"


def test_upload_names_elsewhere_are_kept_as_they_are():
    assert safe_upload_name("Chapter 1: Scope?.md", windows=False) == "Chapter 1: Scope?.md"
    assert safe_upload_name("src/utils/helper.py", windows=False) == "src_utils_helper.py"
    assert safe_upload_name("..\\..\\secret.txt", windows=False) == "____secret.txt"
    assert safe_upload_name("tab\there.txt", windows=False) == "tab_here.txt"


def test_an_over_long_name_is_shortened_and_two_such_names_stay_apart():
    first = safe_upload_name("a" * 300 + "-draft-one.txt", windows=False)
    second = safe_upload_name("a" * 300 + "-draft-two.txt", windows=False)

    assert first.endswith(".txt") and len(first.encode("utf-8")) <= MAX_NAME_BYTES
    assert first != second


def test_a_file_with_a_300_character_name_is_added(api):
    """It answered 500 with the server's path in the message."""
    cid = _new_collection()

    added = _upload(api, cid, "b" * 300 + ".txt", TEXT_A)

    if added.status_code == 422:
        # Windows limits the whole path, and this test's folder is deep: the
        # shortened name can still be too long there. It must say so plainly.
        assert os.name == "nt" and "too long" in added.json()["detail"]
        assert str(collection_service.base_dir) not in added.text
        return
    assert added.status_code == 201, added.text
    [name] = _files(cid)
    assert name.endswith(".txt") and len(name.encode("utf-8")) <= MAX_NAME_BYTES


# ── A bundle's manifest ──────────────────────────────────────────────────────


def test_a_manifest_with_the_wrong_kinds_of_value_is_refused_as_a_bad_bundle(env):  # noqa: F811
    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)
    for n, edit in enumerate([
        lambda m: m.update(version="three"),
        lambda m: m.update(collection=["not", "a", "mapping"]),
        lambda m: m["collection"].update(name={"a": 1}),
        lambda m: m.update(contents={"chunks": "many"}),
        lambda m: m["collection"].update(chunk_size=10, chunk_overlap=50),
    ]):
        bad = _rewrite_bundle(path, env / f"bad-{n}.clio.zip", env, manifest=edit)
        with pytest.raises(cb.BundleError):
            cb.read_manifest(bad)


def test_an_import_that_cannot_queue_its_job_leaves_no_collection(env, monkeypatch):  # noqa: F811
    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)
    before = {c["id"] for c in collection_service.get_all_collections()}

    def full(*a, **k):
        raise RuntimeError("50 indexing jobs are already waiting to run.")

    monkeypatch.setattr(upload_service, "submit_job", full)
    with pytest.raises(RuntimeError):
        cb.import_collection(path, owner_id="default", actor="someone")

    assert {c["id"] for c in collection_service.get_all_collections()} == before


# ── A collection's own settings ──────────────────────────────────────────────


@pytest.mark.parametrize("body", [
    {"name": "x", "chunk_size": 100, "chunk_overlap": 500},
    {"name": "x", "chunk_size": 0},
    {"name": "x", "chunk_size": "big"},
    {"name": "x", "chunk_size": -5, "chunk_overlap": -10},
    {"name": {"a": 1}},
    {"name": "x", "color": ["red"]},
])
def test_a_collection_that_could_not_be_opened_is_not_created(api, body):
    before = len(collection_service.get_all_collections())

    refused = api.post("/api/collections", json=body)

    assert refused.status_code == 400, refused.text
    assert len(collection_service.get_all_collections()) == before


def test_a_collection_with_ordinary_settings_is_created(api):
    made = api.post("/api/collections", json={"name": "Fine", "chunk_size": "800", "chunk_overlap": 100})

    assert made.status_code == 201, made.text
    assert (made.json()["chunk_size"], made.json()["chunk_overlap"]) == (800, 100)


def test_an_overlap_larger_than_the_chunk_size_cannot_be_saved(api):
    cid = _new_collection("Editable")
    assert _upload(api, cid, "a.txt", TEXT_A).status_code == 201

    refused = api.put(f"/api/collections/{cid}", json={"chunk_overlap": 5000})

    assert refused.status_code == 400 and "chunk_overlap" in refused.json()["detail"]
    indexer_manager._indexers.pop(cid, None)  # a restart
    assert api.get("/documents", params={"collection_id": cid}).status_code == 200


def test_the_settings_check_reads_both_sizes_together():
    assert checked_collection_settings(chunk_size=500, chunk_overlap=50) == {"chunk_size": 500, "chunk_overlap": 50}
    with pytest.raises(ValueError):
        checked_collection_settings(chunk_size=500, chunk_overlap=500)


# ── The same bytes twice ─────────────────────────────────────────────────────


def test_the_same_file_under_a_second_name_keeps_the_first_and_says_so(api):
    """It renamed the source without a word and left the first file on disk for good."""
    cid = _new_collection()
    assert _upload(api, cid, "report.txt", TEXT_A).status_code == 201

    again = _upload(api, cid, "report (1).txt", TEXT_A)

    assert again.status_code == 422
    assert "identical to 'report.txt'" in again.json()["detail"]
    assert _listed(cid) == ["report.txt"] and _files(cid) == ["report.txt"]
    [doc] = indexer_manager.get_indexer(cid).vector_store.metadata_store.list_documents()
    assert api.delete(f"/documents/{doc['document_id']}", params={"collection_id": cid}).status_code == 200
    assert _files(cid) == []


def test_the_same_file_under_the_same_name_is_still_a_plain_re_upload(api):
    cid = _new_collection()
    assert _upload(api, cid, "report.txt", TEXT_A).status_code == 201

    assert _upload(api, cid, "report.txt", TEXT_A).status_code == 201
    assert _listed(cid) == ["report.txt"] and _files(cid) == ["report.txt"]


def test_a_source_whose_file_was_lost_takes_it_back_under_any_name(api):
    cid = _new_collection()
    assert _upload(api, cid, "report.txt", TEXT_A).status_code == 201
    (collection_service.get_documents_path(cid) / "report.txt").unlink()

    assert _upload(api, cid, "report-restored.txt", TEXT_A).status_code == 201
    assert _listed(cid) == ["report-restored.txt"] and _files(cid) == ["report-restored.txt"]


def test_two_identical_files_added_together_from_a_browser_make_one_source(api):
    cid = _new_collection()
    staged = api.post("/documents/upload-staged", params={"collection_id": cid}, files=[
        ("files", ("turbine.txt", TEXT_A, "text/plain")), ("files", ("turbine-copy.txt", TEXT_A, "text/plain"))])
    paths = [s["path"] for s in staged.json()["staged"]]

    job = api.post("/documents/index-local-async", json={"file_paths": paths, "collection_id": cid})
    done = _wait(job.json()["job_id"])

    summary = json.loads(done["result_summary"]) if isinstance(done["result_summary"], str) else done["result_summary"]
    assert summary["documents_processed"] == 1
    [duplicate] = summary["failed_files"]
    assert "identical to" in duplicate["reason"] and "retry" not in duplicate
    assert len(_listed(cid)) == 1 and _files(cid) == _listed(cid)
    assert not list(collection_service.get_staging_path(cid).glob("*"))


# ── Half-done work leaves nothing behind ─────────────────────────────────────


def test_an_upload_that_fails_after_indexing_leaves_no_source_without_a_file(api, monkeypatch):
    cid = _new_collection()
    assert _upload(api, cid, "ok.txt", TEXT_B).status_code == 201
    real_replace = os.replace

    def locked(src, dst, *a, **k):
        if str(dst).endswith("handbook.txt"):
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(documents_api.os, "replace", locked)
    failed = _upload(api, cid, "handbook.txt", TEXT_A)
    monkeypatch.setattr(documents_api.os, "replace", real_replace)

    assert failed.status_code >= 400
    assert _listed(cid) == _files(cid) == ["ok.txt"]
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    rs.ReindexService()._get_documents_to_reindex(store, collection_service.get_documents_path(cid), strict=True)


def test_a_copy_job_removes_the_copy_of_a_file_it_could_not_index(env):  # noqa: F811
    cid = _new_collection("Clone")
    outside = env / "outside"
    outside.mkdir()
    (outside / "good.txt").write_bytes(TEXT_A)
    (outside / "empty.txt").write_bytes(b"")

    job_id = upload_service.start_local_index(
        [str(outside / "good.txt"), str(outside / "empty.txt")], collection_id=cid, copy_to_library=True)
    _wait(job_id)

    assert _files(cid) == _listed(cid) == ["good.txt"]


def test_an_empty_file_is_the_callers_problem_and_says_why(api):
    """It answered 500, "Could not create any chunks", and suggested a retry."""
    cid = _new_collection()

    refused = _upload(api, cid, "empty.txt", b"")

    assert refused.status_code == 422
    assert "No text was found in it" in refused.json()["detail"]
    assert _files(cid) == []


def test_a_stored_file_that_cannot_be_deleted_does_not_fail_the_delete(api, monkeypatch):
    """A file open in a viewer on Windows: the delete answered 500, and the retry 404."""
    from pathlib import Path

    cid = _new_collection()
    assert _upload(api, cid, "open.txt", TEXT_A).status_code == 201
    [doc] = indexer_manager.get_indexer(cid).vector_store.metadata_store.list_documents()
    real_unlink = Path.unlink

    def locked(self, *a, **k):
        if self.name == "open.txt":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", locked)
    deleted = api.delete(f"/documents/{doc['document_id']}", params={"collection_id": cid})
    monkeypatch.setattr(Path, "unlink", real_unlink)

    assert deleted.status_code == 200, deleted.text
    assert _listed(cid) == []


# ── Deleting a collection ────────────────────────────────────────────────────


def test_deleting_a_collection_takes_its_shares_document_list_and_folders_with_it(api, env):  # noqa: F811
    cid = _new_collection("Doomed")
    assert _upload(api, cid, "a.txt", TEXT_A).status_code == 201
    app_db.create_share(cid, "default", "read")
    folder = env / "watched"
    folder.mkdir()
    (folder / "b.txt").write_bytes(TEXT_B)
    upload_service.sync_folder(str(folder), collection_id=cid)
    for thread in list(upload_service._active_threads.values()):
        thread.join(30)
    assert upload_service.list_sync_folders(cid)

    assert api.delete(f"/api/collections/{cid}").status_code == 200

    with sqlite3.connect(app_db.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM collection_documents WHERE collection_id=?", (cid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM collection_shares WHERE collection_id=?", (cid,)).fetchone()[0] == 0
    assert upload_service.list_sync_folders(cid) == []


def test_a_collection_with_a_job_at_work_is_not_deleted(api, monkeypatch):
    cid = _new_collection("Busy")
    monkeypatch.setattr(upload_service, "has_live_job", lambda collection_id: collection_id == cid)

    refused = api.delete(f"/api/collections/{cid}")

    assert refused.status_code == 409 and "job" in refused.json()["detail"]
    assert collection_service.get_collection(cid)


# ── A damaged vector file ────────────────────────────────────────────────────


def test_a_damaged_vector_file_costs_the_vectors_not_the_collection(api, monkeypatch):
    cid = _new_collection("Damaged")
    assert _upload(api, cid, "a.txt", TEXT_A).status_code == 201
    indexes = collection_service.get_indexes_path(cid)
    (indexes / "faiss.index").write_bytes(b"\x00" * 100)
    indexer_manager._indexers.pop(cid, None)  # a restart

    listing = api.get("/documents", params={"collection_id": cid})
    search = api.post("/search", params={"collection_id": cid}, json={"query": "holiday", "mode": "keyword"})

    assert listing.status_code == 200 and len(listing.json()["documents"]) == 1
    assert search.status_code == 200 and search.json()["results"]
    assert list(indexes.glob("faiss.index.damaged-*")), "the unreadable file is kept, not thrown away"
    assert indexer_manager.get_indexer(cid).vector_store.vectors_pending is True

    monkeypatch.setattr(rs, "create_embedding_service", lambda **kw: SignedEmbedder())
    assert _full_reindex(cid, monkeypatch)["status"] == "completed"


# ── A full re-index ──────────────────────────────────────────────────────────


def _policies(n=4):
    cid = _new_collection("Policies")
    indexer = indexer_manager.get_indexer(cid)
    docs_dir = collection_service.get_documents_path(cid)
    ids = []
    for i in range(n):
        p = docs_dir / f"policy-{i}.txt"
        p.write_text(f"Policy {i}: staff accrue {20 + i} days of holiday a year. " * 20, encoding="utf-8")
        ids.append(indexer.index_document(p, p.name, collection_id=cid, uploaded_by="alice@example.org").document_id)
    indexer.save_index()
    return cid, ids


def _full_reindex(cid, monkeypatch):
    monkeypatch.setattr(rs, "create_embedding_service", lambda **kw: SignedEmbedder())
    service = rs.ReindexService()
    service.reload_callback = indexer_manager.rebuild_indexer
    col = collection_service.get_collection(cid)
    job_id = app_db.create_reindex_job({"collection_id": cid})
    service._run_collection_reindex(
        job_id=job_id, collection_id=cid,
        documents_dir=collection_service.get_documents_path(cid),
        indexes_dir=collection_service.get_indexes_path(cid),
        embedding_model=col["embedding_model"], chunk_size=col["chunk_size"],
        chunk_overlap=col["chunk_overlap"], embedding_dim=8,
    )
    return app_db.get_reindex_job(job_id)


def _rows(cid):
    with sqlite3.connect(collection_service.get_indexes_path(cid) / "metadata.db") as conn:
        conn.row_factory = sqlite3.Row
        return {r["document_id"]: dict(r) for r in conn.execute("SELECT * FROM documents")}


def test_a_full_reindex_keeps_what_people_decided_about_each_source(env, monkeypatch):  # noqa: F811
    """An owner pressing Re-index released an administrator's hold."""
    cid, ids = _policies(3)
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    store.set_document_governance(ids[0], policy_status="quarantined", policy_flags={"reason": "admin hold"})
    store.set_document_governance(ids[1], sensitivity="restricted")
    store.set_document_governance(ids[2], classification="cui")
    before = _rows(cid)

    assert _full_reindex(cid, monkeypatch)["status"] == "completed"

    after = _rows(cid)
    for doc_id, field in ((ids[0], "policy_status"), (ids[0], "policy_flags"), (ids[1], "sensitivity"),
                          (ids[2], "classification"), (ids[0], "uploaded_by"), (ids[1], "upload_timestamp")):
        assert after[doc_id][field] == before[doc_id][field], field


def test_a_full_reindex_keeps_a_local_only_collection_local_throughout(env, monkeypatch):  # noqa: F811
    """With an outside embedding provider this decides whether the text leaves the network."""
    cid, ids = _policies(2)
    indexer_manager.get_indexer(cid).vector_store.metadata_store.set_document_governance(ids[0], classification="cui")
    assert data_controls.holds_local_only(cid) is True
    asked = []
    real = SignedEmbedder.embed_texts

    def spy(self, texts, progress_callback=None):
        asked.append(data_controls.holds_local_only(cid))
        return real(self, texts, progress_callback=progress_callback)

    monkeypatch.setattr(SignedEmbedder, "embed_texts", spy)
    assert _full_reindex(cid, monkeypatch)["status"] == "completed"

    assert asked and all(asked)
    assert data_controls.holds_local_only(cid) is True


def test_a_reindex_stopped_half_way_is_finished_by_running_it_again(env, monkeypatch):  # noqa: F811
    """The server stops (a deploy, the memory limit, the power) on file 2 of 4."""
    from services.indexing.indexer import DocumentIndexer

    cid, ids = _policies(4)
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    store.set_document_governance(ids[3], policy_status="quarantined", policy_flags={"reason": "admin hold"})
    store.set_document_governance(ids[2], classification="cui")
    real = DocumentIndexer.index_document_with_progress
    seen = []

    class Killed(BaseException):
        """The process ending: nothing in the job can catch it."""

    def dies_on_second(self, path, filename, **kw):
        seen.append(filename)
        if len(seen) == 2:
            raise Killed()
        return real(self, path, filename, **kw)

    monkeypatch.setattr(DocumentIndexer, "index_document_with_progress", dies_on_second)
    with pytest.raises(Killed):
        _full_reindex(cid, monkeypatch)
    monkeypatch.setattr(DocumentIndexer, "index_document_with_progress", real)
    indexer_manager._indexers.pop(cid, None)  # the restart
    assert len(_listed(cid)) < 4
    # Its marking was on a source not yet put back; the collection is still held local.
    assert data_controls.holds_local_only(cid) is True

    assert _full_reindex(cid, monkeypatch)["status"] == "completed"

    assert _listed(cid) == _files(cid) and len(_listed(cid)) == 4
    after = _rows(cid)
    assert after[ids[3]]["policy_status"] == "quarantined" and after[ids[2]]["classification"] == "cui"
    indexes = collection_service.get_indexes_path(cid)
    assert not (indexes / rs.REINDEX_PENDING).exists() and not (indexes / rs.REINDEX_LOCAL_ONLY).exists()


def test_a_reindex_does_not_start_beside_a_job_that_is_adding_sources(env, monkeypatch):  # noqa: F811
    cid, _ = _policies(1)
    monkeypatch.setattr(upload_service, "has_live_job", lambda collection_id: collection_id == cid)
    col = collection_service.get_collection(cid)

    with pytest.raises(RuntimeError, match="still being added"):
        asyncio.run(rs.ReindexService().start_collection_reindex(
            collection_id=cid, documents_dir=collection_service.get_documents_path(cid),
            indexes_dir=collection_service.get_indexes_path(cid), embedding_model=col["embedding_model"],
            chunk_size=col["chunk_size"], chunk_overlap=col["chunk_overlap"]))


def test_sources_are_not_added_or_removed_while_their_collection_is_reindexed(api, monkeypatch):
    """An upload that answered 201 during a re-index was gone when it finished."""
    cid = _new_collection()
    assert _upload(api, cid, "a.txt", TEXT_A).status_code == 201
    [doc] = indexer_manager.get_indexer(cid).vector_store.metadata_store.list_documents()
    monkeypatch.setattr(rs, "is_reindexing", lambda collection_id: collection_id == cid)

    for refused in (
        _upload(api, cid, "b.txt", TEXT_B),
        api.post("/documents/upload-staged", params={"collection_id": cid}, files=[("files", ("b.txt", TEXT_B))]),
        api.delete(f"/documents/{doc['document_id']}", params={"collection_id": cid}),
    ):
        assert refused.status_code == 409 and "re-indexed" in refused.json()["detail"]
    assert _listed(cid) == ["a.txt"]


def test_the_deployment_wide_reindex_says_it_is_gone(api):
    """It answered "started" and its job failed on the first line."""
    gone = api.post("/api/reindex")

    assert gone.status_code == 410 and "each collection" in gone.json()["detail"]
