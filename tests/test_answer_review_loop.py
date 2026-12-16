"""Tests for the closed answer review & publish loop (submit -> review/edit -> approve -> answers.json / verified-answers)."""

import json
import sqlite3
from pathlib import Path

import pytest

from services.static_export import answers as static_answers
from services.static_export.common import StaticExportError


def _fake_survey(tmp_path: Path):
    db_path = tmp_path / "metadata.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chunks (chunk_id TEXT PRIMARY KEY, document_id TEXT, filename TEXT, page_number INTEGER, text TEXT)"
    )
    conn.execute(
        "INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)",
        ("chk-1", "doc-1", "mcr_report.pdf", 4,
         "Limerick Generating Station reduced operator alarm workload by 42% in the Main Control Room."),
    )
    conn.commit()
    return {
        "conn": conn,
        "documents": [{"document_id": "doc-1", "filename": "mcr_report.pdf"}],
        "browser": {"clio_model": "all-MiniLM-L6-v2"},
    }


def test_edit_resets_approval_and_standalone_answers_json(tmp_path, monkeypatch):
    # Isolate app_db config store in memory
    config_store = {}

    class _FakeAppDB:
        def get_config(self, key, default=None):
            return config_store.get(key, default)

        def set_config(self, key, value):
            config_store[key] = value

    monkeypatch.setattr("services.app_database.app_db", _FakeAppDB())
    monkeypatch.setattr(
        "services.static_export._survey",
        lambda cid: _fake_survey(tmp_path),
    )

    # 1. Contributor submits a live answer (starts unapproved)
    row = static_answers.add_answer(
        "po-released",
        "How much did alarm workload drop at Limerick?",
        "Limerick Generating Station reduced operator alarm workload by 42% [Source 1].",
        ["chk-1"],
        actor="researcher@inl.gov",
        followups=["Which plant zone was tested?"],
        tags=["mcr", "limerick"],
    )
    assert row["approved_at"] is None

    # Review shows cited passages + waiting status
    rev = static_answers.review("po-released")
    assert rev["ready"] == 0
    assert rev["answers"][0]["status"] == "waiting"
    assert rev["answers"][0]["cited_passages"][0]["filename"] == "mcr_report.pdf"
    assert rev["answers"][0]["cited_passages"][0]["page"] == 4

    # 2. Pathway lead approves -> ready & published in standalone answers.json
    approved = static_answers.approve_answer(
        "po-released", row["id"], actor="lead@inl.gov", approved=True, review_note="Verified against report p.4"
    )
    assert approved["approved_by"] == "lead@inl.gov"
    assert approved["review_note"] == "Verified against report p.4"

    payload = static_answers.build_answers_json("po-released", embed=False)
    assert len(payload["answers"]) == 1
    assert payload["answers"][0]["question"] == "How much did alarm workload drop at Limerick?"
    assert payload["answers"][0]["sources"] == ["mcr_report.pdf"]
    assert payload["answers"][0]["citations"][0]["id"] == "chk-1"

    # Rendered answers.json parses cleanly
    rendered = static_answers.render_answers_json_text(payload)
    reparsed = json.loads(rendered)
    assert len(reparsed["answers"]) == 1

    # Filter by tag and query on live verified-answers helper
    assert len(static_answers.build_answers_json("po-released", embed=False, tag="mcr")["answers"]) == 1
    assert len(static_answers.build_answers_json("po-released", embed=False, tag="turbine")["answers"]) == 0
    assert len(static_answers.build_answers_json("po-released", embed=False, q="42%")["answers"]) == 1

    # 3. Editing resets approval so unreviewed edits cannot leak into answers.json
    edited = static_answers.update_answer(
        "po-released",
        row["id"],
        actor="lead@inl.gov",
        answer="Alarm workload in the Main Control Room dropped by 42% at Limerick Generating Station [Source 1].",
        tags=["mcr"],
    )
    assert edited["approved_at"] is None
    assert edited["updated_by"] == "lead@inl.gov"
    assert len(static_answers.build_answers_json("po-released", embed=False)["answers"]) == 0

    # Re-approving publishes the edited version
    static_answers.approve_answer("po-released", row["id"], actor="lead@inl.gov", approved=True)
    republished = static_answers.build_answers_json("po-released", embed=False)
    assert len(republished["answers"]) == 1
    assert "Main Control Room" in republished["answers"][0]["answer"]

    # Editing nonexistent answer raises not_found
    with pytest.raises(StaticExportError) as exc:
        static_answers.update_answer("po-released", "missing-id", actor="lead@inl.gov", question="Q?")
    assert exc.value.code == "not_found"
