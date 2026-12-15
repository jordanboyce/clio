"""Tests for unified document connections, supersede graph edges, and change impact.

Covers services/document_connections.py, supersede edges in
services/research/graph.py, HTTP endpoints (/documents/{id}/connections and
/documents/changes), and MCP enrichment (get_document_metadata and list_changes).
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from api.documents import router as documents_router
from services import document_connections, mcp_server as mcp, source_changes
from services.research import library, lookup
from services.research.graph import build_graph
from services.static_export import answers as static_answers
from tests.coverage_support import build_collection


POLICY_V1 = """---
title: Equipment Policy v1
---
# Equipment Policy v1

All checkouts are due within 14 days.
"""

POLICY_V2 = """---
title: Equipment Policy v2
---
# Equipment Policy v2

All checkouts are due within 21 days.
"""

SOP = """---
title: Checkout SOP
---
# Checkout SOP

Follow [Equipment Policy v1](policies_eq-17-v1.md) before approving a loan.
"""

PAPER_A = """# Audit Report

References

1. Equipment Policy v1. 2025.
"""


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(config.settings, "research_lookup_enabled", False, raising=False)
    monkeypatch.setattr(config.settings, "enable_reranker", False, raising=False)
    lookup.clear_cache()


@pytest.fixture()
def setup_collection(tmp_path, monkeypatch):
    from services.app_database import app_db
    from services.collection_service import collection_service
    from services.indexer_manager import indexer_manager

    collection_id = "conn_test"
    docs_dir = tmp_path / "documents"
    docs_dir.mkdir()
    monkeypatch.setattr(collection_service, "get_documents_path", lambda cid: docs_dir)

    files = {
        "policies_eq-17-v1.md": [POLICY_V1],
        "policies_eq-17-v2.md": [POLICY_V2],
        "checkout-sop.md": [SOP],
        "audit-report.md": [PAPER_A],
    }
    ix = build_collection(tmp_path, files)
    ix.document_extractor.extract_text.side_effect = OSError("no file in tests")
    with sqlite3.connect(ix.vector_store.metadata_store.db_path) as conn:
        conn.execute("UPDATE documents SET source_format = 'md' WHERE filename LIKE '%.md'")
    for name in files:
        (docs_dir / name).write_text("test", encoding="utf-8")

    # Isolate app_db config entries used by source_changes and static answers.
    mem_cfg = {}
    monkeypatch.setattr(app_db, "get_config", lambda k, default=None: mem_cfg.get(k, default))
    monkeypatch.setattr(app_db, "set_config", lambda k, v: mem_cfg.__setitem__(k, v))

    # Wire indexer_manager and collection_service for API & MCP calls.
    monkeypatch.setattr(indexer_manager, "get_indexer", lambda cid="default": ix)
    monkeypatch.setattr(
        collection_service,
        "get_collection",
        lambda cid: {"id": cid, "name": "Test Collection", "description": ""} if cid == collection_id else None,
    )

    store = library.research_store(ix)
    for doc in ix.list_documents():
        library.analyze_document(collection_id, ix, doc["document_id"], store=store)
    papers = [d for d in ix.list_documents() if library.is_paper(d)]
    library.match_library(store, papers, ix.list_documents())

    ids = {d["filename"]: d["document_id"] for d in ix.list_documents()}

    # Add a matched citation edge: audit-report.md cites policies_eq-17-v1.md.
    store.replace_references(ids["audit-report.md"], [{
        "kind": "reference",
        "position": 1,
        "raw_text": "Equipment Policy v1",
        "title": "Equipment Policy v1",
        "matched_document_id": ids["policies_eq-17-v1.md"],
        "match_reason": "title",
    }])

    # Mark v1 as replaced by v2.
    meta = ix.vector_store.metadata_store
    meta.set_document_superseded(ids["policies_eq-17-v1.md"], ids["policies_eq-17-v2.md"], note="21-day window")

    # Add a task, a skill, a coverage question, and a saved answer citing v1.
    meta.add_skill(
        "Equipment lending",
        "How loans are checked",
        [{"document_id": ids["policies_eq-17-v1.md"], "filename": "policies_eq-17-v1.md"}],
    )
    meta.add_task(
        "Equipment checkout audit",
        "Verify loans against policy",
        [{"document_id": ids["policies_eq-17-v1.md"], "filename": "policies_eq-17-v1.md"}],
        skill_ids=[],
    )
    meta.add_coverage_question(
        "What is the loan limit?",
        [{"document_id": ids["policies_eq-17-v1.md"], "filename": "policies_eq-17-v1.md"}],
    )
    v1_chunks = meta.get_chunks_by_document(ids["policies_eq-17-v1.md"])
    static_answers.add_answer(
        collection_id,
        "How long is a standard checkout?",
        "Checkouts are due within 14 days [Source 1].",
        [v1_chunks[0]["chunk_id"]],
        actor="owner",
    )

    return collection_id, ix, store, ids


def test_document_connections_unifies_all_dependents_and_replacements(setup_collection):
    cid, ix, _, ids = setup_collection

    v1 = document_connections.document_connections(cid, ix, ids["policies_eq-17-v1.md"])
    assert v1 is not None
    assert v1["replaced_by"]["document_id"] == ids["policies_eq-17-v2.md"]
    assert v1["replaced_by"]["note"] == "21-day window"
    assert v1["replaces"] == []
    assert [r["document_id"] for r in v1["linked_from"]] == [ids["checkout-sop.md"]]
    assert [r["document_id"] for r in v1["cited_by"]] == [ids["audit-report.md"]]
    assert [t["name"] for t in v1["tasks"]] == ["Equipment checkout audit"]
    assert [s["name"] for s in v1["skills"]] == ["Equipment lending"]
    assert len(v1["saved_answers"]) == 1
    assert len(v1["coverage_questions"]) == 1
    assert v1["summary"] == {
        "linked_from": 1,
        "cited_by": 1,
        "replaces": 0,
        "tasks": 1,
        "skills": 1,
        "saved_answers": 1,
        "coverage_questions": 1,
        "total_dependents": 6,
    }

    v2 = document_connections.document_connections(cid, ix, ids["policies_eq-17-v2.md"])
    assert v2["replaced_by"] is None
    assert [r["document_id"] for r in v2["replaces"]] == [ids["policies_eq-17-v1.md"]]
    assert v2["summary"]["total_dependents"] == 0


def test_document_connections_hides_quarantined_sources(setup_collection):
    cid, ix, _, ids = setup_collection
    with sqlite3.connect(ix.vector_store.metadata_store.db_path) as conn:
        conn.execute(
            "UPDATE documents SET policy_status = 'quarantined' WHERE document_id = ?",
            (ids["policies_eq-17-v2.md"],),
        )
        conn.execute(
            "UPDATE documents SET policy_status = 'quarantined' WHERE document_id = ?",
            (ids["checkout-sop.md"],),
        )
        conn.commit()

    # Hidden source itself is invisible.
    assert document_connections.document_connections(cid, ix, ids["policies_eq-17-v2.md"]) is None

    # Hidden targets never leak into v1's connections.
    v1 = document_connections.document_connections(cid, ix, ids["policies_eq-17-v1.md"])
    assert v1["replaced_by"] is None
    assert v1["linked_from"] == []


def test_build_graph_emits_supersede_edges_and_skips_hidden_targets(setup_collection):
    _, ix, store, ids = setup_collection
    docs = ix.list_documents()
    g = build_graph(store, docs, include_external=False)

    sup_edges = [e for e in g["edges"] if e.get("kind") == "supersede"]
    assert len(sup_edges) == 1
    assert sup_edges[0]["source"] == ids["policies_eq-17-v1.md"]
    assert sup_edges[0]["target"] == ids["policies_eq-17-v2.md"]
    assert sup_edges[0]["says"] == "replaced by"
    assert sup_edges[0]["reason"] == "21-day window"
    assert g["stats"]["supersede_edges"] == 1

    v1_node = next(n for n in g["nodes"] if n["id"] == ids["policies_eq-17-v1.md"])
    assert v1_node["superseded_by"] == ids["policies_eq-17-v2.md"]

    # If target is hidden, no supersede edge or leaked target pointer is emitted.
    g_hidden = build_graph(store, docs, include_external=False, hidden_ids=[ids["policies_eq-17-v2.md"]])
    assert [e for e in g_hidden["edges"] if e.get("kind") == "supersede"] == []
    v1_hidden = next(n for n in g_hidden["nodes"] if n["id"] == ids["policies_eq-17-v1.md"])
    assert v1_hidden["superseded_by"] is None


def test_change_impact_resolves_flattened_paths_and_dependents(setup_collection):
    cid, ix, _, ids = setup_collection

    # Unrelated added file has no affects block.
    ev_quiet = source_changes.record(
        cid, source="/repo", label="repo", added=["policies/eq-17-v2.md"], changed=[], removed=[]
    )
    # Changed v1 path (slash form matching flattened policies_eq-17-v1.md).
    ev_hit = source_changes.record(
        cid, source="/repo", label="repo", added=[], changed=["policies/eq-17-v1.md"], removed=[]
    )

    enriched = document_connections.attach_change_impact(cid, ix, [ev_quiet, ev_hit])
    assert "affects" not in enriched[0]
    assert enriched[0]["document_ids"] == [ids["policies_eq-17-v2.md"]]

    affects = enriched[1]["affects"]
    assert affects["linked_from_count"] == 1
    assert affects["cited_by_count"] == 1
    assert affects["tasks_count"] == 1
    assert affects["skills_count"] == 1
    assert affects["saved_answers_count"] == 1
    assert affects["coverage_questions_count"] == 1
    assert affects["total"] == 6
    assert enriched[1]["document_ids"] == [ids["policies_eq-17-v1.md"]]


def test_http_connections_and_changes_impact(setup_collection, monkeypatch):
    cid, ix, _, ids = setup_collection
    import api.documents as api_docs

    monkeypatch.setattr(api_docs, "get_indexer", lambda c="default": ix)

    app = FastAPI()
    app.include_router(documents_router)
    client = TestClient(app)

    res = client.get(f"/documents/{ids['policies_eq-17-v1.md']}/connections", params={"collection_id": cid})
    assert res.status_code == 200
    body = res.json()
    assert body["summary"]["total_dependents"] == 6
    assert body["replaced_by"]["document_id"] == ids["policies_eq-17-v2.md"]

    missing = client.get("/documents/nonexistent/connections", params={"collection_id": cid})
    assert missing.status_code == 404

    source_changes.record(cid, source="/repo", label="repo", added=[], changed=["policies/eq-17-v1.md"], removed=[])
    feed = client.get("/documents/changes", params={"collection_id": cid}).json()
    assert feed["events"][0]["affects"]["total"] == 6

    plain = client.get("/documents/changes", params={"collection_id": cid, "include_impact": "false"}).json()
    assert "affects" not in plain["events"][0]


def test_mcp_get_document_metadata_and_list_changes_expose_connections(setup_collection):
    cid, _, _, ids = setup_collection

    meta = mcp.get_document_metadata(ids["policies_eq-17-v1.md"], collection_id=cid)
    links = meta["links"]
    assert links["replaced_by"]["document_id"] == ids["policies_eq-17-v2.md"]
    assert [r["document_id"] for r in links["linked_from"]] == [ids["checkout-sop.md"]]
    assert [r["document_id"] for r in links["cited_by"]] == [ids["audit-report.md"]]
    assert [t["name"] for t in links["tasks"]] == ["Equipment checkout audit"]
    assert [s["name"] for s in links["skills"]] == ["Equipment lending"]
    assert len(links["saved_answers"]) == 1
    assert links["summary"]["total_dependents"] == 6

    source_changes.record(cid, source="/repo", label="repo", added=[], changed=["policies/eq-17-v1.md"], removed=[])
    changes = mcp.list_changes(collection_id=cid)
    assert changes["events"][0]["affects"]["tasks_count"] == 1
    assert changes["events"][0]["affects"]["linked_from_count"] == 1
