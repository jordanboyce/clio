"""Collection settings refuse malformed input without side effects."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import collections as routes, deps
from services.app_database import app_db
from services.collection_service import collection_service
from tests.test_collection_bundle import env  # noqa: F401


@pytest.fixture()
def client(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(deps, "_initialized", True)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("body", [
    {"name": "   "}, {"name": "Model", "embedding_model": 5},
    {"name": "Visibility", "visibility": "bogus"},
])
def test_invalid_create_makes_no_collection(client, body):
    before = {c["id"] for c in app_db.get_all_collections()}
    assert client.post("/api/collections", json=body).status_code == 400
    assert {c["id"] for c in app_db.get_all_collections()} == before


@pytest.mark.parametrize("value", ["false", "true", 0, 1, [], {}])
def test_publication_requires_a_real_boolean(client, value):
    cid = client.post("/api/collections", json={"name": "Draft"}).json()["id"]
    response = client.put(f"/api/collections/{cid}", json={"published": value})
    assert response.status_code == 400
    assert not app_db.get_collection(cid)["published"]
    assert not app_db.list_audit_events(action="collection.published")


@pytest.mark.parametrize("value", [5, True, [], {}])
def test_nontext_collection_names_are_refused_before_mutation(client, value):
    cid = client.post("/api/collections", json={"name": "Draft"}).json()["id"]
    response = client.put(f"/api/collections/{cid}", json={"name": value, "sensitivity": "public"})
    assert response.status_code == 400
    row = app_db.get_collection(cid)
    assert row is not None and row["name"] == "Draft"
    assert not app_db.list_audit_events(action="collection.sensitivity")


def test_unknown_stats_does_not_create_folders(client):
    assert client.get("/api/collections/no-such-collection/stats").status_code == 404
    assert not (collection_service.base_dir / "no-such-collection").exists()


@pytest.mark.parametrize("helper", ["_get_document_count_from_metadata", "_get_storage_bytes_from_metadata"])
def test_metadata_readers_close_their_connections(env, monkeypatch, helper):  # noqa: F811
    import sqlite3
    from services import db_helpers
    from tests.test_collection_bundle import _source_collection

    cid, _ = _source_collection(env)
    connections = []
    real = db_helpers.sqlite_connect

    def tracked(*args, **kwargs):
        conn = real(*args, **kwargs)
        connections.append(conn)
        return conn

    monkeypatch.setattr(db_helpers, "sqlite_connect", tracked)
    getattr(db_helpers, helper)(cid, data_dir=env)
    assert connections
    for conn in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")


def test_invalid_edit_keeps_previous_values_and_audit(client):
    cid = client.post("/api/collections", json={"name": "Draft"}).json()["id"]
    response = client.put(f"/api/collections/{cid}", json={"name": " ", "sensitivity": "public"})
    assert response.status_code == 400
    assert app_db.get_collection(cid)["name"] == "Draft"
    assert app_db.get_collection(cid)["sensitivity"] == "internal"
    assert not app_db.list_audit_events(action="collection.sensitivity")
