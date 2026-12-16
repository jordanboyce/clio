"""Tests for CLIO_PROFILE=public: defaults, startup validation, read-only middleware, admin disable, AI disclaimer, and retention."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config import PUBLIC_PROFILE_DEFAULTS, Settings, settings
from middleware.read_only import enforce_public_posture
from services import readiness
from services.app_database import AppDatabase


def test_public_profile_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("RATE_LIMIT_ENABLED", raising=False)
    cfg = Settings(clio_profile="public", data_dir=tmp_path / "data")
    assert cfg.read_only_mode is True
    assert cfg.admin_ui_enabled is False
    assert cfg.rate_limit_enabled is True
    assert cfg.rate_limit_chat_per_minute == PUBLIC_PROFILE_DEFAULTS["rate_limit_chat_per_minute"]
    assert cfg.chat_daily_token_budget == PUBLIC_PROFILE_DEFAULTS["chat_daily_token_budget"]
    assert cfg.require_ai_disclaimer is True
    assert cfg.ai_disclaimer_text == "AI-generated, check the citations"
    assert cfg.search_history_retention_days == 7
    assert cfg.audit_retention_days == 90
    assert cfg.answer_feedback_retention_days == 30
    assert cfg.mcp_audit_tool_calls is True
    assert cfg.link_indexing_enabled is False


def test_public_profile_explicit_override_respected(tmp_path):
    cfg = Settings(
        clio_profile="public",
        data_dir=tmp_path / "data",
        chat_daily_token_budget=250_000,
        ai_disclaimer_text="AI-generated summary — verify sources",
    )
    assert cfg.chat_daily_token_budget == 250_000
    assert cfg.ai_disclaimer_text == "AI-generated summary — verify sources"


def test_public_profile_readiness_pass_and_fail_closed(monkeypatch):
    # Clean public posture passes all startup checks
    monkeypatch.setattr(settings, "clio_profile", "public")
    for k, v in PUBLIC_PROFILE_DEFAULTS.items():
        monkeypatch.setattr(settings, k, v)
    monkeypatch.setattr(settings, "cors_allow_origins", "")
    assert readiness.public_profile_errors() == []

    # Weakening required public controls triggers fail-closed errors
    monkeypatch.setattr(settings, "admin_ui_enabled", True)
    monkeypatch.setattr(settings, "chat_daily_token_budget", 0)
    monkeypatch.setattr(settings, "require_ai_disclaimer", False)
    monkeypatch.setattr(settings, "audit_retention_days", 0)
    errors = readiness.public_profile_errors()
    assert len(errors) >= 4
    joined = "\n".join(errors)
    assert "ADMIN_UI_ENABLED" in joined
    assert "CHAT_DAILY_TOKEN_BUDGET" in joined
    assert "REQUIRE_AI_DISCLAIMER" in joined
    assert "AUDIT_RETENTION_DAYS" in joined


def test_read_only_and_admin_disable_middleware(monkeypatch):
    test_app = FastAPI()
    test_app.middleware("http")(enforce_public_posture)

    @test_app.get("/documents")
    def list_docs():
        return {"ok": True}

    @test_app.post("/search")
    def search():
        return {"ok": True}

    @test_app.post("/api/chat/stream")
    def chat_stream():
        return {"ok": True}

    @test_app.post("/api/v1/collections/po-released/ask")
    def v1_ask():
        return {"ok": True}

    @test_app.post("/documents/upload")
    def upload():
        return {"ok": True}

    @test_app.delete("/documents/doc1")
    def delete_doc():
        return {"ok": True}

    @test_app.get("/api/admin/stats")
    def admin_stats():
        return {"ok": True}

    client = TestClient(test_app)

    monkeypatch.setattr(settings, "read_only_mode", True)
    monkeypatch.setattr(settings, "admin_ui_enabled", False)

    # Read-only anonymous visitor surfaces stay open
    assert client.get("/documents").status_code == 200
    assert client.post("/search").status_code == 200
    assert client.post("/api/chat/stream").status_code == 200
    assert client.post("/api/v1/collections/po-released/ask").status_code == 200

    # Mutations and admin routes are refused with 403
    assert client.post("/documents/upload").status_code == 403
    assert client.delete("/documents/doc1").status_code == 403
    assert client.get("/api/admin/stats").status_code == 403


def test_require_admin_and_mcp_write_fail_closed(monkeypatch):
    from fastapi import HTTPException
    from api.deps import require_admin, require_collection_access
    from services import mcp_server

    monkeypatch.setattr(settings, "private_collections", False)
    monkeypatch.setattr(settings, "admin_ui_enabled", False)
    monkeypatch.setattr(settings, "read_only_mode", True)

    with pytest.raises(HTTPException) as exc:
        require_admin("view stats")
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        require_collection_access("default", None, write=True)
    assert exc2.value.status_code == 403

    with pytest.raises(ValueError, match="read-only mode"):
        mcp_server._require_mcp_write("default")


def test_answer_feedback_retention_sweep(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    old_row = db.add_answer_feedback({
        "collection_id": "default",
        "scope": "current",
        "verdict": "helpful",
        "question": "Old question",
    })
    recent_row = db.add_answer_feedback({
        "collection_id": "default",
        "scope": "current",
        "verdict": "helpful",
        "question": "Recent question",
    })
    # Backdate the first row to 60 days ago
    from services.app_database import utcnow
    from services.sqlite_utils import sqlite_connect

    old_ts = (utcnow() - timedelta(days=60)).isoformat()
    with sqlite_connect(db.db_path) as conn:
        conn.execute("UPDATE answer_feedback SET created_at = ? WHERE id = ?", (old_ts, old_row["id"]))
        conn.commit()

    removed = db.delete_old_answer_feedback(30)
    assert removed == 1
    remaining = db.list_answer_feedback()
    assert [r["id"] for r in remaining] == [recent_row["id"]]
