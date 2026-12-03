"""Loading the answer model while the person types (POST /api/chat/warm).

A local model unloaded after a few idle minutes costs 3 s (warm disk) to
40 s and more (cold disk) before the first word of the next answer. The page
asks for the load ahead of the question; these tests pin what that may do.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    from api import chat

    monkeypatch.setattr(chat, "_WARMED", {})

    # Run the background load inline, so the test sees it happen.
    class InlineThread:
        def __init__(self, target, args=(), **kwargs):
            self._run = lambda: target(*args)

        def start(self):
            self._run()

    monkeypatch.setattr(chat.threading, "Thread", InlineThread)
    app = FastAPI()
    app.include_router(chat.router)
    with TestClient(app) as c:
        yield c


def _local(model="llama3.2:3b"):
    return SimpleNamespace(base_url="http://localhost:11434", model=model, num_ctx=8192, load=Mock())


def test_a_local_model_is_loaded_once_a_minute_at_most(client, monkeypatch):
    from api import chat

    provider = _local()
    monkeypatch.setattr(chat, "_build_provider", lambda *a, **k: provider)

    first = client.post("/api/chat/warm", json={"provider": "ollama"}, headers={"X-Ollama-Model": "llama3.2:3b"})
    again = client.post("/api/chat/warm", json={"provider": "ollama"}, headers={"X-Ollama-Model": "llama3.2:3b"})

    assert first.status_code == 202 and first.json() == {"loading": True}
    assert again.json() == {"loading": False}
    provider.load.assert_called_once()


def test_another_model_is_loaded_on_its_own(client, monkeypatch):
    from api import chat

    providers = {"a": _local("a"), "b": _local("b")}
    monkeypatch.setattr(chat, "_build_provider", lambda name, key, model, *a: providers[model])

    for model in ("a", "b"):
        assert client.post("/api/chat/warm", json={"provider": "ollama"},
                           headers={"X-Ollama-Model": model}).json() == {"loading": True}
    providers["a"].load.assert_called_once()
    providers["b"].load.assert_called_once()


def test_a_hosted_model_has_nothing_to_load(client, monkeypatch):
    from api import chat

    monkeypatch.setattr(chat, "_build_provider", lambda *a, **k: SimpleNamespace(model="hosted"))
    response = client.post("/api/chat/warm", json={"provider": "anthropic"})
    assert response.status_code == 202
    assert response.json() == {"loading": False}


def test_a_failed_load_is_not_an_error(client, monkeypatch):
    from api import chat

    provider = _local()
    provider.load.side_effect = RuntimeError("connection refused")
    monkeypatch.setattr(chat, "_build_provider", lambda *a, **k: provider)
    assert client.post("/api/chat/warm", json={"provider": "ollama"}).status_code == 202


def test_ollama_loads_with_the_context_size_answers_use(monkeypatch):
    """Ollama loads a model again for a different num_ctx: a load without it
    would be undone by the first answer."""
    import httpx
    from services.ai_service import OllamaProvider

    sent = {}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, json):
            sent["url"], sent["json"] = url, json
            return SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr(httpx, "Client", FakeClient)
    provider = OllamaProvider(base_url="http://ollama:11434/", model="llama3.2:3b", num_ctx=12288)
    provider.load()

    assert sent["url"] == "http://ollama:11434/api/generate"
    assert sent["json"] == {"model": "llama3.2:3b", "options": {"num_ctx": 12288}}
    assert "prompt" not in sent["json"]  # loads, writes nothing
