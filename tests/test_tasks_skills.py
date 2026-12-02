"""Tasks and skills: what a collection is for, kept with its material."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import tasks as routes
from services import collection_bundle as bundle
from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from services.metadata_store import MetadataStore
from tests.test_collection_bundle import _source_collection, _wait, env  # noqa: F401


@pytest.fixture()
def client(env, monkeypatch):  # noqa: F811
    from api import deps

    monkeypatch.setattr(deps, "_initialized", True)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture()
def collection(env):
    cid, doc_ids = _source_collection(env)
    return cid, doc_ids


def _skill(client, cid, **body):
    base = {"name": "Torque control", "description": "Bolt torque per the procedure."}
    return client.post(f"/api/collections/{cid}/skills", json={**base, **body})


def _task(client, cid, **body):
    base = {"name": "Replace pump seal", "description": "The outage evolution."}
    return client.post(f"/api/collections/{cid}/tasks", json={**base, **body})


def test_a_skill_cites_the_documents_that_teach_it(client, collection):
    cid, doc_ids = collection
    response = _skill(client, cid, documents=[{"document_id": doc_ids[0]}])
    assert response.status_code == 201, response.text
    listed = client.get(f"/api/collections/{cid}/skills").json()
    assert [s["name"] for s in listed] == ["Torque control"]
    assert listed[0]["documents"] == [{"document_id": doc_ids[0], "filename": "holidays.txt"}]
    assert app_db.list_audit_events(action="skill.create")


def test_citations_must_name_documents_the_collection_holds(client, collection):
    cid, _ = collection
    # An empty id is refused by the request's own shape (422); a well-formed
    # id the collection does not hold is refused with the reason (400).
    assert _skill(client, cid, documents=[{"document_id": ""}]).status_code == 422
    assert _skill(client, cid, documents=[{"document_id": "missing"}]).status_code == 400
    assert client.get(f"/api/collections/{cid}/skills").json() == []


def test_a_task_links_skills_and_shows_them_resolved(client, collection):
    cid, doc_ids = collection
    skill = _skill(client, cid, documents=[{"document_id": doc_ids[0]}]).json()
    response = _task(client, cid, documents=[{"document_id": doc_ids[1]}], skills=[skill["id"]])
    assert response.status_code == 201, response.text
    body = client.get(f"/api/collections/{cid}/tasks").json()
    assert [t["name"] for t in body["tasks"]] == ["Replace pump seal"]
    assert body["tasks"][0]["skills"] == [{"id": skill["id"], "name": "Torque control"}]


def test_a_task_refuses_skills_and_documents_it_does_not_hold(client, collection):
    cid, _ = collection
    assert _task(client, cid, skills=[999]).status_code == 400
    assert _task(client, cid, documents=[{"document_id": "missing"}]).status_code == 400
    assert _task(client, cid, name="   ").status_code == 400
    assert client.get(f"/api/collections/{cid}/tasks").json()["tasks"] == []


def test_updates_change_only_what_was_sent(client, collection):
    cid, doc_ids = collection
    skill = _skill(client, cid).json()
    task = _task(client, cid, skills=[skill["id"]]).json()
    changed = client.put(f"/api/collections/{cid}/tasks/{task['id']}",
                         json={"description": "The revised evolution."})
    assert changed.status_code == 200, changed.text
    listed = client.get(f"/api/collections/{cid}/tasks").json()["tasks"]
    assert listed[0]["description"] == "The revised evolution."
    assert listed[0]["skills"][0]["id"] == skill["id"]  # untouched field kept


def test_deleting_a_skill_leaves_no_task_pointing_at_nothing(client, collection):
    cid, _ = collection
    skill = _skill(client, cid).json()
    task = _task(client, cid, skills=[skill["id"]]).json()
    assert client.delete(f"/api/collections/{cid}/skills/{skill['id']}").status_code == 200
    listed = client.get(f"/api/collections/{cid}/tasks").json()["tasks"]
    assert listed[0]["skills"] == []
    assert client.delete(f"/api/collections/{cid}/skills/{skill['id']}").status_code == 404
    assert client.delete(f"/api/collections/{cid}/tasks/{task['id']}").status_code == 200
    assert client.get(f"/api/collections/{cid}/tasks").json()["tasks"] == []


def test_unknown_collection_is_not_revealed(client, collection):
    response = client.get("/api/collections/no-such-collection/skills")
    assert response.status_code == 404
    assert not (collection_service.base_dir / "no-such-collection").exists()


def test_a_bundle_leaves_behind_a_task_whose_documents_stay_behind(env, collection):
    """A held document carries its task out of the export; a task whose
    citations all travel keeps its skills."""
    import sqlite3

    cid, doc_ids = collection
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    store.set_document_governance(doc_ids[1], policy_status="quarantined")
    going = store.add_skill("Torque control", "", [])
    staying = store.add_task("Public task", "", [{"document_id": doc_ids[0], "filename": "holidays.txt"}], [going])
    store.add_task("Held task", "", [{"document_id": doc_ids[1], "filename": "expenses.txt"}], [])

    path, _ = bundle.export_collection(cid)
    out = env / "swept"
    import zipfile
    with zipfile.ZipFile(path) as zf:
        zf.extract("indexes/metadata.db", out)
    swept = MetadataStore(out / "indexes" / "metadata.db")
    tasks = {t["name"]: t for t in swept.list_tasks()}
    assert set(tasks) == {"Public task"}
    assert tasks["Public task"]["skill_ids"] == [going]  # the skill travelled: no document held it back
    path.unlink()


def test_a_copy_carries_its_tasks_and_skills_minus_the_held(env, collection):
    cid, doc_ids = collection
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    skill = store.add_skill("Torque control", "Per the procedure.",
                            [{"document_id": doc_ids[0], "filename": "holidays.txt"}])
    store.add_task("Replace pump seal", "The outage evolution.",
                   [{"document_id": doc_ids[0], "filename": "holidays.txt"}], [skill])
    store.add_task("Held only", "", [{"document_id": doc_ids[1], "filename": "expenses.txt"}], [])
    store.set_document_governance(doc_ids[1], policy_status="quarantined")

    clone = collection_service.clone_collection(cid, owner_id="reader")
    _wait(clone["job_id"])
    copied = indexer_manager.get_indexer(clone["id"]).vector_store.metadata_store
    names = {t["name"] for t in copied.list_tasks()}
    assert names == {"Replace pump seal"}
    assert copied.list_tasks()[0]["skill_ids"], "the skill link came across"
    assert [s["name"] for s in copied.list_skills()] == ["Torque control"]
