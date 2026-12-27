"""Tests for air-gap-native Perplexity-inspired research workflows:

1. Answer styles (`concise`, `table`, `brief`, `compare`): validated on
   ChatRequest, folded into prompt instructions and the semantic cache
   fingerprint so styles never collide.
2. Early `sources` SSE event: retrieved passages stream to the UI before the
   model finishes generating, so local/enclave models show live source chips.
3. Thread-to-Report promotion (`POST /api/artifacts/from-thread`): zero model
   calls, offline-safe, unifies & remaps [Source N] numbering across turns,
   strips hidden/quarantined sources, and records live content hashes for
   change tracking and governance.
"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import config
from api import chat
from models.schemas import ChatMessage, ChatRequest
from services import artifact_store
from services.collection_service import collection_service
from tests.coverage_support import build_collection
from tests.test_answer_streaming import _Streaming
from tests.test_chat_followups import _client as _chat_client, _events, _wire


def test_answer_style_prompts_and_cache_fingerprint():
    base = ChatRequest(
        messages=[ChatMessage(role="user", content="Compare the thermal limits")],
        provider="ollama",
        depth="quick",
    )
    table = ChatRequest(
        messages=[ChatMessage(role="user", content="Compare the thermal limits")],
        provider="ollama",
        depth="quick",
        answer_style="table",
    )
    compare = ChatRequest(
        messages=[ChatMessage(role="user", content="Compare the thermal limits")],
        provider="ollama",
        depth="deep",
        answer_style="compare",
    )

    assert "Markdown table" in chat._depth_instructions(table)
    assert "side by side" in chat._depth_instructions(compare)
    assert "Presentation style" not in chat._depth_instructions(base)

    fp_default = chat._request_fingerprint(base, ["default"], "llama3.2@")
    fp_explicit_default = chat._request_fingerprint(
        base.model_copy(update={"answer_style": "default"}), ["default"], "llama3.2@",
    )
    fp_table = chat._request_fingerprint(table, ["default"], "llama3.2@")
    fp_compare = chat._request_fingerprint(compare, ["default"], "llama3.2@")

    assert fp_default == fp_explicit_default
    assert fp_table != fp_default
    assert fp_compare != fp_table


def test_stream_emits_sources_before_first_text_delta(monkeypatch):
    """Retrieved passages arrive as an early `sources` SSE event before synthesis."""
    provider = _Streaming(["Peak pressure is 450 psi [Source 1]."])
    _wire(monkeypatch, provider)
    response = _chat_client().post(
        "/api/chat/stream?collection_id=default",
        json={
            "messages": [{"role": "user", "content": "What is the peak pressure?"}],
            "provider": "ollama",
            "use_cache": False,
            "depth": "quick",
            "related": False,
            "answer_style": "concise",
        },
    )
    assert response.status_code == 200
    events = _events(response)
    types = [e["type"] for e in events]
    assert "sources" in types
    assert "text_delta" in types
    first_sources = types.index("sources")
    first_delta = types.index("text_delta")
    assert first_sources < first_delta
    assert len(events[first_sources]["sources"]) >= 1
    assert events[-1]["type"] == "done"


@pytest.fixture()
def report_client(tmp_path, monkeypatch):
    from api import artifacts as api

    monkeypatch.setattr(config.settings, "enable_reranker", False, raising=False)
    indexer = build_collection(
        tmp_path,
        {
            "nureg-0800.pdf": ["Section 15.1 sets the peak cladding limit at 2200 F."],
            "inl-ext-24.pdf": ["Test loop operated at 1950 F under steady-state flow."],
            "held-memo.pdf": ["Quarantined draft note."],
        },
    )
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    docs = {d["filename"]: d for d in indexer.list_documents()}
    # Quarantine held-memo.pdf so promotion must strip it cleanly.
    indexer.vector_store.metadata_store.set_document_governance(
        docs["held-memo.pdf"]["document_id"], policy_status="quarantined",
    )
    state = {"write": True, "reviewer": False}

    def access(collection_id, user_id, write=False, owner=False):
        if collection_id != "lab":
            raise HTTPException(404, "not found")
        if (write or owner) and not state["write"]:
            raise HTTPException(403, "read only")
        return "owner" if state["write"] else "read"

    def reviewer(action=""):
        if not state["reviewer"]:
            raise HTTPException(403, "not an admin")

    monkeypatch.setattr(api, "get_indexer", lambda cid: (access(cid, None), indexer)[1])
    monkeypatch.setattr(api, "require_collection_access", access)
    monkeypatch.setattr(api, "require_admin", reviewer)
    monkeypatch.setattr(artifact_store, "load_blocked_hashes", lambda: set())
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    client.docs = docs
    client.state = state
    client.indexer = indexer
    return client


def test_promote_thread_to_report_unifies_citations_and_strips_held_sources(report_client, monkeypatch):
    """Thread promotion works with OFFLINE_MODE=1, zero model calls, unified
    [Source N] numbering across turns, and strips hidden/quarantined sources."""
    monkeypatch.setattr(config.settings, "offline_mode", True, raising=False)
    d1 = report_client.docs["nureg-0800.pdf"]
    d2 = report_client.docs["inl-ext-24.pdf"]
    d_held = report_client.docs["held-memo.pdf"]

    res = report_client.post(
        "/api/artifacts/from-thread?collection_id=lab",
        json={
            "title": "Cladding thermal margin investigation",
            "artifact_type": "briefing",
            "provider": "ollama",
            "model": "llama3.2",
            "turns": [
                {
                    "question": "What is the regulatory limit?",
                    "answer": "The peak cladding limit is 2200 F [Source 1].",
                    "sources": [
                        {
                            "document_id": d1["document_id"],
                            "filename": d1["filename"],
                            "page_number": 1,
                            "text_snippet": "Section 15.1 sets the peak cladding limit at 2200 F.",
                            "similarity_score": 0.92,
                        },
                    ],
                },
                {
                    "question": "How did the test loop compare?",
                    "answer": "The loop ran at 1950 F [Source 1], below the 2200 F limit [Source 2].",
                    "sources": [
                        {
                            "document_id": d2["document_id"],
                            "filename": d2["filename"],
                            "page_number": 1,
                            "text_snippet": "Test loop operated at 1950 F under steady-state flow.",
                            "similarity_score": 0.88,
                        },
                        {
                            "document_id": d1["document_id"],
                            "filename": d1["filename"],
                            "page_number": 1,
                            "text_snippet": "Section 15.1 sets the peak cladding limit at 2200 F.",
                            "similarity_score": 0.92,
                        },
                        {
                            "document_id": d_held["document_id"],
                            "filename": d_held["filename"],
                            "page_number": 1,
                            "text_snippet": "Quarantined draft note.",
                            "similarity_score": 0.7,
                        },
                    ],
                },
            ],
        },
    )
    assert res.status_code == 201
    summary = res.json()
    assert summary["status"] == "done"
    assert summary["artifact_type"] == "briefing"
    assert summary["title"] == "Cladding thermal margin investigation"
    assert summary["held"] is False

    detail = report_client.get(f"/api/artifacts/{summary['id']}?collection_id=lab").json()
    # Turn 2's [Source 1] (inl-ext-24) becomes [Source 2]; [Source 2] (duplicate nureg) maps back to [Source 1].
    assert "## What is the regulatory limit?" in detail["content"]
    assert "The loop ran at 1950 F [Source 2], below the 2200 F limit [Source 1]." in detail["content"]
    # Held/quarantined source was stripped and never saved into the report.
    saved_ids = [s["document_id"] for s in detail["sources"]]
    assert saved_ids == [d1["document_id"], d2["document_id"]]
    assert d_held["document_id"] not in saved_ids


def test_promote_thread_requires_write_access(report_client):
    report_client.state["write"] = False
    res = report_client.post(
        "/api/artifacts/from-thread?collection_id=lab",
        json={
            "title": "Blocked report",
            "turns": [{"question": "Q", "answer": "A", "sources": []}],
        },
    )
    assert res.status_code == 403
