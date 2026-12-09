"""Hardening tests for the indexer, vector store, remote embedder, and background jobs."""

import asyncio
import email.message
import json
import threading
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

import config
from models.schemas import ChunkMetadata, DocumentMetadata
from services.app_database import SQLiteBackend, app_db
from services.embedder import _call_with_retry
from services.reindex_service import REINDEX_PENDING, ReindexService
from services.upload_service import (
    INTERRUPTED_REASON,
    UploadService,
    _BulkFileWork,
    _QueuedJob,
)
from services.vector_store import VectorStore, _normalize_query, _normalize_vectors


@pytest.fixture
def isolated_jobs_db(tmp_path):
    old = app_db.db_path
    app_db.db_path = tmp_path / "app.db"
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    yield app_db
    app_db.db_path = old


def test_vector_normalization_guards_zero_norm_and_rejects_non_finite(tmp_path):
    vecs = np.array([[0.0, 0.0, 0.0, 0.0], [3.0, 4.0, 0.0, 0.0]], dtype=np.float32)
    normed = _normalize_vectors(vecs)
    assert np.all(np.isfinite(normed))
    assert np.allclose(normed[0], 0.0)
    assert np.allclose(normed[1], [0.6, 0.8, 0.0, 0.0])

    q = _normalize_query(np.zeros(4, dtype=np.float32))
    assert np.all(np.isfinite(q))

    with pytest.raises(ValueError, match="non-finite"):
        _normalize_vectors(np.array([[1.0, float("nan"), 0.0, 0.0]], dtype=np.float32))

    with pytest.raises(ValueError, match="non-finite"):
        _normalize_query(np.array([1.0, float("inf"), 0.0, 0.0], dtype=np.float32))

    store = VectorStore(index_dir=tmp_path / "idx", embedding_dim=4)
    chunks = [
        ChunkMetadata(
            chunk_id="d1_p1_c0", document_id="d1", filename="a.txt",
            page_number=1, chunk_index=0, text="alpha zero vector",
        ),
        ChunkMetadata(
            chunk_id="d1_p1_c1", document_id="d1", filename="a.txt",
            page_number=1, chunk_index=1, text="beta normal vector",
        ),
    ]
    store.add_chunks(chunks, vecs)
    hits = store.search(np.array([3.0, 4.0, 0.0, 0.0], dtype=np.float32), top_k=2)
    assert hits and all(np.isfinite(h.similarity_score) for h in hits)
    store.close()
    assert store._closed is True


def test_remote_embedder_retries_transient_http_and_fails_fast_on_auth(monkeypatch):
    monkeypatch.setattr("services.embedder.time.sleep", lambda _s: None)

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            hdrs = email.message.Message()
            hdrs["Retry-After"] = "0.1"
            raise urllib.error.HTTPError("http://example/embed", 429, "Too Many Requests", hdrs, None)
        return {"ok": True}

    assert _call_with_retry(flaky, "TestProvider") == {"ok": True}
    assert calls["n"] == 3

    auth_calls = {"n": 0}

    def bad_key():
        auth_calls["n"] += 1
        raise urllib.error.HTTPError("http://example/embed", 401, "Unauthorized", email.message.Message(), None)

    with pytest.raises(urllib.error.HTTPError) as exc:
        _call_with_retry(bad_key, "TestProvider")
    assert exc.value.code == 401
    assert auth_calls["n"] == 1


def test_bulk_job_checkpoints_faiss_periodically(isolated_jobs_db, monkeypatch, tmp_path):
    import services.upload_service as us

    monkeypatch.setattr(us, "CHECKPOINT_CHUNKS", 2)
    monkeypatch.setattr(us, "CHECKPOINT_SECONDS", 9999.0)
    monkeypatch.setattr(config.settings, "bulk_flush_chunks", 2)
    monkeypatch.setattr(config.settings, "bulk_extract_workers", 1)

    save_calls = []

    class FakeIndexer:
        embedding_service = SimpleNamespace(model_name="fake", embedding_dim=4)
        vector_store = SimpleNamespace(
            metadata_store=SimpleNamespace(get_document_info=lambda _d: None)
        )

        def prepare_document(self, path, filename, **_kw):
            doc_id = f"id-{filename}"
            return SimpleNamespace(
                document_id=doc_id,
                filename=filename,
                chunks=[SimpleNamespace(chunk_id=f"{doc_id}-0"), SimpleNamespace(chunk_id=f"{doc_id}-1")],
                total_pages=1,
            )

        def index_prepared_documents(self, prepared, progress_callback=None):
            return [
                DocumentMetadata(
                    document_id=p.document_id, filename=p.filename,
                    total_pages=1, total_chunks=len(p.chunks), indexed_at="2026-01-01T00:00:00",
                )
                for p in prepared
            ]

        def save_index(self):
            save_calls.append(time.monotonic())

    fake_indexer = FakeIndexer()
    monkeypatch.setattr(us.indexer_manager, "get_indexer", lambda _cid: fake_indexer)
    monkeypatch.setattr(us.indexer_manager, "get_documents_path", lambda _cid: tmp_path)
    monkeypatch.setattr(us, "ensure_embedding_ready", lambda _svc: None)
    monkeypatch.setattr(us.collection_service, "add_document", lambda _cid, _did: None)
    monkeypatch.setattr("services.governance.retire_older_versions", lambda *a, **k: None)
    monkeypatch.setattr("services.research.auto.analyze_after_index", lambda *a, **k: None)

    svc = UploadService()
    job_id = app_db.create_upload_job("c1", 3, job_type="index")
    works = []
    for i in range(3):
        p = tmp_path / f"f{i}.txt"
        p.write_text("hello", encoding="utf-8")
        works.append(_BulkFileWork(display_name=p.name, stage=lambda p=p: p, size_bytes=5))

    svc._process_bulk_job(job_id, works, "c1")

    # 3 files * 2 chunks each = 3 checkpoints (>= 2 chunks each) plus final save
    assert len(save_calls) >= 3
    row = app_db.get_upload_job(job_id)
    assert row["status"] == "completed"


def test_bulk_job_cancels_responsively_while_extraction_blocks(isolated_jobs_db, monkeypatch, tmp_path):
    import services.upload_service as us

    monkeypatch.setattr(us, "FUTURE_POLL_SECONDS", 0.05)
    monkeypatch.setattr(us, "CANCEL_DRAIN_SECONDS", 0.15)
    monkeypatch.setattr(config.settings, "bulk_extract_workers", 1)

    release_worker = threading.Event()
    started = threading.Event()
    cleaned_up = threading.Event()

    class BlockingIndexer:
        embedding_service = SimpleNamespace(model_name="fake", embedding_dim=4)
        vector_store = SimpleNamespace(metadata_store=SimpleNamespace())

        def prepare_document(self, path, filename, **_kw):
            started.set()
            release_worker.wait(5.0)
            return SimpleNamespace(document_id="d1", filename=filename, chunks=[], total_pages=1)

        def save_index(self):
            pass

    monkeypatch.setattr(us.indexer_manager, "get_indexer", lambda _cid: BlockingIndexer())
    monkeypatch.setattr(us.indexer_manager, "get_documents_path", lambda _cid: tmp_path)
    monkeypatch.setattr(us, "ensure_embedding_ready", lambda _svc: None)

    svc = UploadService()
    job_id = app_db.create_upload_job("c1", 1, job_type="index")
    p = tmp_path / "slow.pdf"
    p.write_text("x", encoding="utf-8")
    work = _BulkFileWork(
        display_name="slow.pdf",
        stage=lambda: p,
        cleanup=cleaned_up.set,
        size_bytes=1,
    )

    finished = threading.Event()

    def run():
        svc._process_bulk_job(job_id, [work], "c1")
        finished.set()

    svc._submit(_QueuedJob(job_id=job_id, collection_id="c1", target=run, args=()))
    assert started.wait(3.0)

    t0 = time.monotonic()
    outcome = svc.cancel_job(job_id)
    assert outcome == "cancelling"
    # Must cancel quickly without waiting 5s for release_worker!
    assert finished.wait(1.5)
    assert time.monotonic() - t0 < 1.5
    assert app_db.get_upload_job(job_id)["status"] == "cancelled"

    # When the blocked worker finally returns, late-completion cleanup still fires.
    release_worker.set()
    assert cleaned_up.wait(2.0)


def test_stalled_zombie_does_not_overwrite_failed_status(isolated_jobs_db, monkeypatch):
    monkeypatch.setattr(config.settings, "job_stall_timeout_seconds", 60)
    svc = UploadService()
    release = threading.Event()
    started = threading.Event()
    job_id = app_db.create_upload_job("c1", 1, job_type="index")

    def hung_target():
        started.set()
        release.wait(5.0)
        raise RuntimeError("late crash after stall")

    svc._submit(_QueuedJob(job_id=job_id, collection_id="c1", target=hung_target, args=()))
    assert started.wait(3.0)

    stalled = svc.check_stalled_jobs(now=time.monotonic() + 61)
    assert stalled == [job_id]
    stall_error = app_db.get_upload_job(job_id)["error"]
    assert "no progress" in stall_error

    release.set()
    time.sleep(0.2)
    row = app_db.get_upload_job(job_id)
    assert row["status"] == "failed"
    assert row["error"] == stall_error


def test_upload_status_exposes_can_rerun_and_rerun_returns_counts(isolated_jobs_db, monkeypatch, tmp_path):
    import main
    from services.upload_service import upload_service

    ran = threading.Event()
    monkeypatch.setattr(upload_service, "_run_local_index", lambda *a: ran.set())
    monkeypatch.setattr(upload_service, "_split_unchanged", lambda items, cid: (list(items), [], {}))

    f1 = tmp_path / "one.txt"
    f2 = tmp_path / "two.txt"
    f1.write_text("alpha", encoding="utf-8")
    f2.write_text("beta", encoding="utf-8")

    job_id = app_db.create_upload_job("default", 2, job_type="index")
    upload_service._save_rerun_spec(job_id, "local", "default", [str(f1), str(f2)], None, copy_to_library=False)
    app_db.update_upload_job(job_id, status="failed", error=INTERRUPTED_REASON)

    client = TestClient(main.app)
    status_resp = client.get(f"/documents/upload/{job_id}/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["can_rerun"] is True

    rerun_resp = client.post(f"/documents/upload/{job_id}/rerun")
    assert rerun_resp.status_code == 202
    payload = rerun_resp.json()
    assert payload["rerun_of"] == job_id
    assert payload["total_files"] == 2
    assert payload["collection_id"] == "default"
    assert ran.wait(5.0)


def test_reindex_cooperative_cancel_keeps_pending_and_exposes_http_cancel(isolated_jobs_db, monkeypatch, tmp_path):
    docs_dir = tmp_path / "documents"
    idx_dir = tmp_path / "indexes"
    docs_dir.mkdir()
    idx_dir.mkdir()
    f1 = docs_dir / "a.txt"
    f2 = docs_dir / "b.txt"
    f1.write_text("first file content", encoding="utf-8")
    f2.write_text("second file content", encoding="utf-8")

    service = ReindexService()
    first_started = threading.Event()
    allow_first_done = threading.Event()
    reloaded = []
    service.reload_callback = lambda cid: reloaded.append(cid)

    class FakeEmbedding:
        model_name = "fake"
        embedding_dim = 4

        def embed_texts(self, texts, progress_callback=None):
            return np.ones((len(texts), 4), dtype=np.float32)

    class FakeStore:
        def __init__(self, **_kw):
            self.metadata_store = SimpleNamespace(
                list_documents=lambda: [
                    {"document_id": "d1", "filename": "a.txt", "source_type": "upload"},
                    {"document_id": "d2", "filename": "b.txt", "source_type": "upload"},
                ],
                get_document_info=lambda _id: {"document_id": _id},
                list_supersede_marks=lambda: [],
                restore_supersede_marks=lambda _m: 0,
                update_document_source=lambda *a, **k: None,
            )
            self.saved = 0
            self.closed = False

        def clear_index(self):
            pass

        def save(self):
            self.saved += 1

        def close(self):
            self.closed = True

    class FakeIndexer:
        def __init__(self, vector_store, **_kw):
            self.vector_store = vector_store
            self.collection_id = None

        def index_document_with_progress(self, doc_path, filename, progress_callback=None):
            if filename == "a.txt":
                first_started.set()
                allow_first_done.wait(5.0)
            return DocumentMetadata(
                document_id=f"id-{filename}", filename=filename,
                total_pages=1, total_chunks=1, indexed_at="2026-01-01T00:00:00",
            )

    stores = []

    def make_store(**kw):
        s = FakeStore(**kw)
        stores.append(s)
        return s

    monkeypatch.setattr("services.reindex_service.create_embedding_service", lambda **_k: FakeEmbedding())
    monkeypatch.setattr("services.reindex_service.VectorStore", make_store)
    monkeypatch.setattr("services.reindex_service.DocumentIndexer", FakeIndexer)
    monkeypatch.setattr("services.reindex_service._restore_decisions", lambda *a, **k: None)

    async def run_scenario():
        job_id = await service.start_collection_reindex(
            collection_id="c1",
            documents_dir=docs_dir,
            indexes_dir=idx_dir,
            embedding_model="fake",
            chunk_size=100,
            chunk_overlap=10,
        )
        assert await asyncio.to_thread(first_started.wait, 5.0)
        assert service.cancel_reindex(job_id) == "cancelling"
        assert service.cancel_requested(job_id) is True
        allow_first_done.set()
        await asyncio.gather(*service._tasks)
        return job_id

    job_id = asyncio.run(run_scenario())
    row = app_db.get_reindex_job(job_id)
    assert row["status"] == "cancelled"
    assert row["processed_documents"] == 1
    assert row["completed_at"] is not None
    # Pending manifest MUST remain so a subsequent reindex resumes file b.txt!
    assert (idx_dir / REINDEX_PENDING).exists()
    assert reloaded == ["c1"]
    assert stores and stores[0].closed is True


def test_request_shutdown_drains_and_allows_subsequent_jobs(isolated_jobs_db):
    svc = UploadService()
    ran_after = threading.Event()
    started = threading.Event()
    stopped = threading.Event()

    first_id = app_db.create_upload_job("c1", 1, job_type="index")
    queued_id = app_db.create_upload_job("c1", 1, job_type="index")

    def first_job():
        started.set()
        deadline = time.monotonic() + 2.0
        while not svc.is_cancelled(first_id) and time.monotonic() < deadline:
            time.sleep(0.02)
        stopped.set()

    queued_ran = threading.Event()
    svc._submit(_QueuedJob(job_id=first_id, collection_id="c1", target=first_job, args=()))
    assert started.wait(2.0)
    svc._submit(_QueuedJob(job_id=queued_id, collection_id="c1", target=queued_ran.set, args=()))

    svc.request_shutdown(timeout=2.0)
    assert stopped.is_set()
    # Queued job must NOT have started during shutdown
    assert not queued_ran.is_set()

    # Subsequent jobs submitted after shutdown (e.g. in-process restart / tests) must still run
    next_id = app_db.create_upload_job("c1", 1, job_type="index")
    svc._submit(_QueuedJob(job_id=next_id, collection_id="c1", target=ran_after.set, args=()))
    assert ran_after.wait(2.0)


def _seed_legacy_collection(tmp_path, filenames=("paper-a.md", "paper-b.md")):
    import sqlite3
    from services.chunker import TextChunker
    from services.document_extractor import DocumentExtractor
    from services.indexing.indexer import DocumentIndexer
    from services.vector_store import VectorStore

    class _Embedder:
        model_name = "fake-embed"
        embedding_dim = 8

        def __init__(self):
            self.seen = []

        def embed_texts(self, texts, progress_callback=None):
            self.seen.extend(texts)
            vecs = np.ones((len(texts), 8), dtype=np.float32)
            return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)

        def embed_query(self, text):
            v = np.ones(8, dtype=np.float32)
            return v / np.linalg.norm(v)

    docs = tmp_path / "documents"
    idx = tmp_path / "indexes"
    docs.mkdir()
    embedder = _Embedder()
    ix = DocumentIndexer(
        vector_store=VectorStore(idx, embedding_dim=8),
        embedding_service=embedder,
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(1000, 200),
    )
    for name in filenames:
        path = docs / name
        path.write_text(f"# Overview\n\nContent inside {name} about reactor safety.\n", encoding="utf-8")
        ix.index_document(path, name, collection_id="c1")
    ix.save_index()
    ix.vector_store.close()
    # Simulate a pre-recipe-2 collection (like the user's RAG papers collection)
    with sqlite3.connect(idx / "metadata.db") as conn:
        conn.execute("DELETE FROM index_info WHERE key = 'recipe'")
    return docs, idx, _Embedder


def test_reindex_rebuilds_from_stored_text_when_originals_missing(isolated_jobs_db, tmp_path, monkeypatch):
    from services import reindex_service as rs
    from services.indexing import embedding_text
    from services.vector_store import VectorStore

    docs, idx, EmbedderCls = _seed_legacy_collection(tmp_path)
    # Remove every original file from disk — mirrors imported/relocated collections
    for f in list(docs.iterdir()):
        f.unlink()
    assert list(docs.iterdir()) == []

    embedder = EmbedderCls()
    monkeypatch.setattr(rs, "create_embedding_service", lambda collection_model=None, **k: embedder)
    service = rs.ReindexService()
    job_id = app_db.create_reindex_job("c1")
    service._run_collection_reindex(
        job_id=job_id,
        collection_id="c1",
        documents_dir=docs,
        indexes_dir=idx,
        embedding_model="fake-embed",
        chunk_size=1000,
        chunk_overlap=200,
        embedding_dim=8,
    )

    row = app_db.get_reindex_job(job_id)
    assert row["status"] == "completed", row.get("error")
    assert row["processed_documents"] == 2

    store = VectorStore(idx, embedding_dim=8)
    try:
        assert store.metadata_store.get_index_info()["recipe"] == embedding_text.CURRENT_RECIPE
        names = {d["filename"] for d in store.metadata_store.list_documents()}
        assert names == {"paper-a.md", "paper-b.md"}
        assert store.metadata_store.get_total_chunks() == 2
        assert any(t.startswith("paper a\n") for t in embedder.seen)
        assert any(t.startswith("paper b\n") for t in embedder.seen)
        hits = store.search(embedder.embed_query("reactor safety"), top_k=2)
        assert len(hits) == 2
    finally:
        store.close()


def test_reindex_skip_strategy_skips_unrecoverable_and_rebuilds_rest(isolated_jobs_db, tmp_path, monkeypatch):
    from services import reindex_service as rs
    from services.vector_store import VectorStore

    docs, idx, EmbedderCls = _seed_legacy_collection(tmp_path, filenames=("present.md", "saved-only.md"))
    # Delete saved-only.md from disk (still has saved chunks)
    (docs / "saved-only.md").unlink()
    # Add an unrecoverable ghost document row with zero saved chunks and no file on disk
    store = VectorStore(idx, embedding_dim=8)
    store.metadata_store.add_document(
        "ghost-doc",
        "empty-gone.pdf",
        0,
        0,
        "2026-01-01T00:00:00",
    )
    store.close()

    embedder = EmbedderCls()
    monkeypatch.setattr(rs, "create_embedding_service", lambda collection_model=None, **k: embedder)
    service = rs.ReindexService()

    # Default stored_text strategy refuses to silently drop empty-gone.pdf and omits raw disk paths
    j1 = app_db.create_reindex_job("c1")
    service._run_collection_reindex(
        job_id=j1, collection_id="c1", documents_dir=docs, indexes_dir=idx,
        embedding_model="fake-embed", chunk_size=1000, chunk_overlap=200, embedding_dim=8,
        missing_strategy="stored_text",
    )
    r1 = app_db.get_reindex_job(j1)
    assert r1["status"] == "failed"
    assert "empty-gone.pdf" in r1["error"]
    assert str(tmp_path) not in r1["error"]

    # Skip strategy skips empty-gone.pdf and rebuilds present.md + saved-only.md
    j2 = app_db.create_reindex_job("c1")
    service._run_collection_reindex(
        job_id=j2, collection_id="c1", documents_dir=docs, indexes_dir=idx,
        embedding_model="fake-embed", chunk_size=1000, chunk_overlap=200, embedding_dim=8,
        missing_strategy="skip",
    )
    r2 = app_db.get_reindex_job(j2)
    assert r2["status"] == "completed", r2.get("error")
    assert r2["processed_documents"] == 2
    rebuilt = VectorStore(idx, embedding_dim=8)
    try:
        assert {d["filename"] for d in rebuilt.metadata_store.list_documents()} == {"present.md", "saved-only.md"}
    finally:
        rebuilt.close()


def test_reindex_fail_strategy_aborts_before_clearing(isolated_jobs_db, tmp_path, monkeypatch):
    from services import reindex_service as rs
    from services.vector_store import VectorStore

    docs, idx, EmbedderCls = _seed_legacy_collection(tmp_path, filenames=("only.md",))
    (docs / "only.md").unlink()

    embedder = EmbedderCls()
    monkeypatch.setattr(rs, "create_embedding_service", lambda collection_model=None, **k: embedder)
    service = rs.ReindexService()

    job_id = app_db.create_reindex_job("c1")
    service._run_collection_reindex(
        job_id=job_id, collection_id="c1", documents_dir=docs, indexes_dir=idx,
        embedding_model="fake-embed", chunk_size=1000, chunk_overlap=200, embedding_dim=8,
        missing_strategy="fail",
    )
    row = app_db.get_reindex_job(job_id)
    assert row["status"] == "failed"
    assert "only.md" in row["error"]
    assert str(tmp_path) not in row["error"]
    # Original index must still be untouched
    store = VectorStore(idx, embedding_dim=8)
    try:
        assert store.metadata_store.get_total_chunks() == 1
    finally:
        store.close()


def test_reindex_preflight_and_embedding_health_report_missing_counts(tmp_path, monkeypatch):
    from api import collections as api
    import api.deps as deps
    from services.chunker import TextChunker
    from services.document_extractor import DocumentExtractor
    from services.indexing.indexer import DocumentIndexer
    from services.vector_store import VectorStore

    docs, idx, EmbedderCls = _seed_legacy_collection(tmp_path, filenames=("keep.md", "moved.md"))
    (docs / "moved.md").unlink()

    ix = DocumentIndexer(
        vector_store=VectorStore(idx, embedding_dim=8),
        embedding_service=EmbedderCls(),
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(1000, 200),
    )
    try:
        monkeypatch.setattr(api.indexer_manager, "get_indexer", lambda cid: ix)
        monkeypatch.setattr(api.indexer_manager, "get_documents_path", lambda cid: docs)
        monkeypatch.setattr(api.collection_service, "get_collection", lambda cid: {"id": cid, "embedding_model": "fake-embed"})
        monkeypatch.setattr(deps, "require_collection_access", lambda *a, **k: "owner")
        monkeypatch.setattr("services.embedder.ensure_embedding_ready", lambda service: None)

        preflight = api.get_collection_reindex_preflight("c1", user_id="u")
        assert preflight["total_sources"] == 2
        assert preflight["on_disk"] == 1
        assert preflight["missing_files"] == 1
        assert preflight["missing_with_text"] == 1
        assert preflight["missing_no_text"] == 0
        assert preflight["can_reindex_from_text"] is True
        assert preflight["missing_examples"] == ["moved.md"]

        health = asyncio.run(api.get_collection_embedding_health("c1", user_id="u"))
        assert health["recipe_upgrade"] is True
        assert health["missing_files"] == 1
        assert health["missing_with_text"] == 1
        assert health["missing_no_text"] == 0
    finally:
        ix.vector_store.close()

