"""A file added from a browser goes into the collection it was added to.

The browser sent the collection in the multipart form and the server read it
only from the address, so from v1.3.0 every browser upload to a collection
other than Default was staged under Default. Its index job then found a path
outside its own staging folder and recorded a reference to that temporary
copy, which the next start (or a day) deleted.
"""

import pytest

from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from tests.test_folder_sync import (  # noqa: F401 - fixtures
    COLLECTION,
    _wait_for_job,
    client,
    env,
)
from tests.test_governance import _make_indexer

TEAM = "team"
NOTES = b"The coolant pumps are inspected every four hundred hours. " * 12


@pytest.fixture
def team(env, tmp_path, monkeypatch):  # noqa: F811
    """A second collection beside Default, with its own index and library."""
    from api import documents

    # Where a real collection keeps its index, so the start-up check finds it.
    indexer = _make_indexer(collection_service.base_dir / TEAM)
    libraries = {COLLECTION: env["docs_dir"], TEAM: tmp_path / "team-library"}
    libraries[TEAM].mkdir()
    monkeypatch.setitem(indexer_manager._indexers, TEAM, indexer)
    monkeypatch.setattr(indexer_manager, "get_documents_path", lambda cid: libraries[cid])
    monkeypatch.setattr(documents, "_require_ingest", lambda collection_id: None)
    return {"indexer": indexer, "docs_dir": libraries[TEAM]}


def _stage(client, **where):  # noqa: F811
    staged = client.post("/documents/upload-staged", files=[("files", ("pumps.txt", NOTES, "text/plain"))], **where)
    assert staged.status_code == 202, staged.text
    return staged.json()


def _index(client, paths, collection_id):  # noqa: F811
    job = client.post("/documents/index-local-async", json={"file_paths": paths, "collection_id": collection_id})
    assert job.status_code == 202, job.text
    assert _wait_for_job(client, job.json()["job_id"])["status"] == "completed"


def test_the_collection_named_in_the_form_is_the_one_staged_into(client, team):  # noqa: F811
    staged = _stage(client, data={"collection_id": TEAM})

    assert staged["collection_id"] == TEAM
    path = staged["staged"][0]["path"]
    assert collection_service.get_staging_path(TEAM).resolve().as_posix() in path.replace("\\", "/")


def test_the_collection_named_in_the_address_still_works(client, team):  # noqa: F811
    assert _stage(client, params={"collection_id": TEAM})["collection_id"] == TEAM
    assert _stage(client)["collection_id"] == COLLECTION


def test_two_different_collections_in_one_upload_are_refused(client, team):  # noqa: F811
    refused = client.post("/documents/upload-staged", params={"collection_id": COLLECTION},
                          data={"collection_id": TEAM}, files=[("files", ("pumps.txt", NOTES, "text/plain"))])

    assert refused.status_code == 400
    assert "collection_id" in refused.json()["detail"]


def test_a_browser_upload_is_stored_in_its_collection(client, team):  # noqa: F811
    staged = _stage(client, data={"collection_id": TEAM})

    _index(client, [s["path"] for s in staged["staged"]], TEAM)

    [doc] = team["indexer"].list_documents()
    assert (doc["filename"], doc["source_type"], doc["source_path"]) == ("pumps.txt", "upload", None)
    assert (team["docs_dir"] / "pumps.txt").read_bytes() == NOTES
    assert not list(collection_service.base_dir.glob("*/.staged/*"))


def test_an_upload_staged_under_another_collection_is_still_stored_not_referred_to(client, team):  # noqa: F811
    """What a browser tab still running the old page sends: staged under Default, indexed into Team."""
    staged = _stage(client)  # no collection anywhere, so Default
    assert staged["collection_id"] == COLLECTION

    _index(client, [s["path"] for s in staged["staged"]], TEAM)

    [doc] = team["indexer"].list_documents()
    assert (doc["source_type"], doc["source_path"]) == ("upload", None)
    assert (team["docs_dir"] / "pumps.txt").read_bytes() == NOTES
    assert not list(collection_service.base_dir.glob("*/.staged/*"))


# ── sources already recorded the wrong way ────────────────────────────────


def _misfiled(client, team, monkeypatch):  # noqa: F811
    """Index an upload the way v1.3.0 to v1.8.0 did: as a reference to its staged copy."""
    import services.upload_service as us

    current = us._is_staged
    monkeypatch.setattr(us, "_is_staged", lambda collection_id, path: (
        path.resolve().parent.parent == collection_service.get_staging_path(collection_id).resolve()))
    staged = _stage(client)
    _index(client, [s["path"] for s in staged["staged"]], TEAM)
    monkeypatch.setattr(us, "_is_staged", current)
    [doc] = team["indexer"].list_documents()
    assert doc["source_type"] == "local_reference" and ".staged" in doc["source_path"]
    return doc


def test_a_source_left_pointing_at_its_staged_copy_is_stored_at_the_next_start(client, team, monkeypatch):  # noqa: F811
    import services.upload_service as us

    doc = _misfiled(client, team, monkeypatch)

    kept = us.UploadService().adopt_misfiled_uploads()

    assert kept == set()
    [after] = team["indexer"].list_documents()
    assert (after["document_id"], after["source_type"], after["source_path"]) == (doc["document_id"], "upload", None)
    assert (team["docs_dir"] / "pumps.txt").read_bytes() == NOTES
    assert not list(collection_service.base_dir.glob("*/.staged/*"))


def test_the_start_up_sweep_stores_such_a_file_instead_of_deleting_it(client, team, monkeypatch):  # noqa: F811
    import services.upload_service as us

    _misfiled(client, team, monkeypatch)

    us.UploadService().sweep_staged_uploads(max_age=0)

    assert (team["docs_dir"] / "pumps.txt").read_bytes() == NOTES


def test_a_name_already_taken_by_another_file_is_not_written_over(client, team, monkeypatch):  # noqa: F811
    import services.upload_service as us

    doc = _misfiled(client, team, monkeypatch)
    (team["docs_dir"] / "pumps.txt").write_bytes(b"Another source's file under the same name.")

    us.UploadService().adopt_misfiled_uploads()

    [after] = team["indexer"].list_documents()
    assert after["document_id"] == doc["document_id"] and after["filename"] != "pumps.txt"
    assert (team["docs_dir"] / after["filename"]).read_bytes() == NOTES
    assert (team["docs_dir"] / "pumps.txt").read_bytes() == b"Another source's file under the same name."


def test_a_source_whose_staged_copy_is_gone_stays_searchable_and_is_named_in_the_log(client, team, monkeypatch, caplog):  # noqa: F811
    import shutil

    import services.upload_service as us

    _misfiled(client, team, monkeypatch)
    for folder in collection_service.base_dir.glob("*/.staged/*"):
        shutil.rmtree(folder)

    with caplog.at_level("WARNING"):
        us.UploadService().adopt_misfiled_uploads()

    [after] = team["indexer"].list_documents()
    assert (after["source_type"], after["source_path"]) == ("upload", None)
    assert "pumps.txt" in caplog.text and "added again" in caplog.text
    assert team["indexer"].search("coolant pumps inspected", top_k=3)["results"]
