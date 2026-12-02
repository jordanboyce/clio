"""Browser tests against a real Clio: the server, its built frontend, a real browser.

The session starts Clio from this checkout on a free port with a throwaway
data folder and no .env, pointed at a stand-in model (stub_model.py) so Ask
answers are scripted, and with the small local search model so search is the
real thing. Two test collections are loaded through the ordinary upload path:

  sample    the four files the welcome screen offers (frontend/public/samples)
  quality   the fictional supplier-quality records (tests/fixtures/quality_bench)

Run from the repository root, after building the frontend:

    cd frontend && npm run build && cd ..
    python -m pytest e2e -q

Needs `pip install -r requirements-e2e.txt`. The browser is the installed Edge
on Windows, else Playwright's Chromium (`python -m playwright install chromium`);
CLIO_E2E_BROWSER_CHANNEL picks another channel ("chrome", "msedge", or
"chromium" for the bundled one). The search model is copied from
CLIO_E2E_MODEL_CACHE or data/models when there, else downloaded once, and a
download is copied back to CLIO_E2E_MODEL_CACHE for the next run.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

import httpx
import pytest

from e2e.stub_model import MODEL, StubModel

REPO = Path(__file__).resolve().parents[1]
DIST = REPO / "frontend" / "dist" / "index.html"
SAMPLES = REPO / "frontend" / "public" / "samples"
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
ARTIFACTS = Path(os.environ.get("CLIO_E2E_ARTIFACTS") or REPO / "e2e" / "artifacts")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Collection:
    id: str
    name: str
    documents: Dict[str, str] = field(default_factory=dict)  # filename -> document_id


class Clio:
    """The running server, and the few API calls the tests set up with."""

    def __init__(self, base: str, log: Path):
        self.base = base
        self.log = log
        self.http = httpx.Client(base_url=base, timeout=300)

    def create_collection(self, name: str, description: str = "") -> Collection:
        r = self.http.post("/api/collections", json={"name": name, "description": description})
        r.raise_for_status()
        return Collection(id=r.json()["id"], name=name)

    def upload(self, collection: Collection, paths: List[Path]) -> None:
        files = [("files", (p.name, p.read_bytes())) for p in paths]
        r = self.http.post("/documents/upload", params={"collection_id": collection.id}, files=files)
        r.raise_for_status()
        body = r.json()
        assert not body.get("failed"), body
        self.refresh(collection)

    def refresh(self, collection: Collection) -> None:
        r = self.http.get("/documents", params={"collection_id": collection.id})
        r.raise_for_status()
        docs = r.json()
        docs = docs.get("documents", docs) if isinstance(docs, dict) else docs
        collection.documents = {d["filename"]: d["document_id"] for d in docs}

    def tail(self, lines: int = 60) -> str:
        try:
            return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        except OSError:
            return ""


# ── the model and the server ──────────────────────────────────────────────


@pytest.fixture(scope="session")
def stub():
    model = StubModel()
    model.url = model.start()
    yield model
    model.stop()


def _model_cache() -> Path | None:
    """Where to copy the search model from: CLIO_E2E_MODEL_CACHE when set
    (and nowhere else, so an empty one reproduces a first run), else the
    checkout's data/models."""
    chosen = os.environ.get("CLIO_E2E_MODEL_CACHE")
    candidate = Path(chosen) if chosen else REPO / "data" / "models"
    folder = candidate / "fastembed"
    return candidate if folder.is_dir() and any(folder.iterdir()) else None


@pytest.fixture(scope="session")
def clio(tmp_path_factory, stub):
    if not DIST.exists():
        pytest.exit("frontend/dist is missing: run `npm run build` in frontend/ first", returncode=2)
    root = tmp_path_factory.mktemp("clio")
    data, run = root / "data", root / "run"
    run.mkdir()
    cache = _model_cache()
    if cache:
        shutil.copytree(cache / "fastembed", data / "models" / "fastembed")
    port = _free_port()
    # Nothing of this run's own settings, and nothing of pytest's: Clio skips
    # its startup warm-up of the search model when it sees PYTEST_CURRENT_TEST,
    # and these tests want the server a person runs.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("CLIO_", "AI_", "OLLAMA_", "PYTEST_"))}
    env.update({
        "PORT": str(port), "HOST": "127.0.0.1", "DATA_DIR": str(data),
        # No .env: the checkout's own settings and keys stay out of the test.
        "CLIO_ENV_FILE": str(run / "no.env"),
        "PYTHONPATH": str(REPO), "PYTHONUNBUFFERED": "1",
        "EMBEDDING_MODEL": EMBEDDING_MODEL, "ENABLE_RERANKER": "false",
        "RATE_LIMIT_ENABLED": "false", "OLLAMA_BASE_URL": stub.url,
    })
    if cache:
        env["HF_HUB_OFFLINE"] = "1"
    log = root / "server.log"
    with log.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen([sys.executable, str(REPO / "main.py")], cwd=run, env=env,
                                stdout=out, stderr=subprocess.STDOUT)
    server = Clio(f"http://127.0.0.1:{port}", log)
    deadline = time.time() + 180
    while True:
        if proc.poll() is not None:
            pytest.exit(f"Clio exited during startup:\n{server.tail()}", returncode=2)
        try:
            if server.http.get("/health", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if time.time() > deadline:
            proc.kill()
            pytest.exit(f"Clio did not start within 180 s:\n{server.tail()}", returncode=2)
        time.sleep(0.5)
    # Up is not ready: a first run downloads the search model in the
    # background, and until it lands search is keywords only and nothing is
    # cached. Every test expects the app as a person normally meets it.
    deadline = time.time() + 600
    while True:
        state = server.http.get("/api/embedding/status").json()
        if state.get("status") == "ready":
            break
        if state.get("status") == "error" or proc.poll() is not None or time.time() > deadline:
            proc.kill()
            pytest.exit(f"The search model never became ready ({state}):\n{server.tail()}", returncode=2)
        time.sleep(1)
    yield server
    server.http.close()
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    # Keep a downloaded model for the next run (CI caches this folder).
    target = os.environ.get("CLIO_E2E_MODEL_CACHE")
    if target and not cache and (data / "models" / "fastembed").is_dir():
        shutil.copytree(data / "models" / "fastembed", Path(target) / "fastembed", dirs_exist_ok=True)


# ── the test collections ──────────────────────────────────────────────────


@pytest.fixture(scope="session")
def sample(clio) -> Collection:
    collection = clio.create_collection("E2E sample", "The welcome screen's sample set")
    clio.upload(collection, sorted(SAMPLES.iterdir()))
    return collection


@pytest.fixture(scope="session")
def quality(clio, tmp_path_factory) -> Collection:
    sys.path.insert(0, str(REPO / "scripts"))
    from pilot_eval import export_demo

    folder = tmp_path_factory.mktemp("quality")
    files = [p for p in export_demo(folder) if p.suffix in (".md", ".csv")]
    collection = clio.create_collection("E2E quality records", "Fictional supplier quality records")
    clio.upload(collection, files)
    return collection


# ── the browser ───────────────────────────────────────────────────────────


def _channel() -> str | None:
    chosen = os.environ.get("CLIO_E2E_BROWSER_CHANNEL")
    if chosen:
        return None if chosen == "chromium" else chosen
    edge = Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    return "msedge" if sys.platform == "win32" and edge.exists() else None


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(channel=_channel(), headless=os.environ.get("CLIO_E2E_HEADED") != "1")
        yield b
        b.close()


def preset(collection_id: str, tab: str = "chat") -> str:
    """Local storage as a returning user has it: the stand-in model chosen,
    the welcome tour dismissed, this collection and tab open."""
    values = {
        "clio_storage_migrated": "1",
        "onboarding_dismissed": "true",
        "ai_providers_config": json.dumps([{"id": "ollama", "model": MODEL, "baseUrl": "", "available": True}]),
        "ai_settings": json.dumps({"provider": "ollama"}),
        "clio_current_collection": collection_id,
        "active_tab": tab,
    }
    return ("(() => { if (sessionStorage.getItem('e2e-preset')) return;"
            " sessionStorage.setItem('e2e-preset', '1');"
            f" const v = {json.dumps(values)};"
            " for (const [k, x] of Object.entries(v)) localStorage.setItem(k, x); })()")


@pytest.fixture
def open_app(browser, clio, request):
    """open_app(collection, tab) -> a page on that tab, with a fresh profile."""
    contexts = []

    def _open(collection: Collection, tab: str = "chat"):
        context = browser.new_context(viewport={"width": 1400, "height": 900})
        context.set_default_timeout(30_000)
        context.add_init_script(preset(collection.id, tab))
        contexts.append(context)
        page = context.new_page()
        page.goto(f"{clio.base}/?tab={tab}")
        return page

    yield _open
    failed = getattr(request.node, "rep_call", None)
    if failed is not None and failed.failed:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        for i, context in enumerate(contexts):
            for j, page in enumerate(context.pages):
                page.screenshot(path=str(ARTIFACTS / f"{request.node.name}-{i}-{j}.png"), full_page=True)
        (ARTIFACTS / f"{request.node.name}-server.log").write_text(clio.tail(400), encoding="utf-8")
    for context in contexts:
        context.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)
