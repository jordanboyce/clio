"""Cloning must not bypass holds or hide failure behind a metadata job."""

import sqlite3

import pytest

from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from services.static_export import answers
from tests.test_collection_bundle import _source_collection, _wait, env  # noqa: F401


def test_clone_does_not_copy_answers_derived_from_held_sources(env):  # noqa: F811
    cid, (_, held) = _source_collection(env)
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    with sqlite3.connect(collection_service.get_indexes_path(cid) / 'metadata.db') as conn:
        chunk_id = conn.execute('SELECT chunk_id FROM chunks WHERE document_id=? LIMIT 1', (held,)).fetchone()[0]
    conn.close()
    answers.add_answer(cid, 'When are expenses paid?', 'Within thirty days [Source 1].', [chunk_id], actor='owner')
    store.set_document_governance(held, policy_status='quarantined')
    clone = collection_service.clone_collection(cid, owner_id='reader')
    _wait(clone['job_id'])
    assert answers._load(clone['id']) == []


def test_clone_fails_closed_when_source_decisions_cannot_be_read(env, monkeypatch):  # noqa: F811
    cid, (marked, _) = _source_collection(env)
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    store.set_document_governance(marked, classification='cui')
    real_list = store.list_documents
    called = 0

    def flaky_list(*args, **kwargs):
        nonlocal called
        called += 1
        if called > 1:
            raise RuntimeError('source governance database is unavailable')
        return real_list(*args, **kwargs)

    monkeypatch.setattr(store, 'list_documents', flaky_list)
    before = {c['id'] for c in app_db.get_all_collections()}
    with pytest.raises(RuntimeError, match='governance database'):
        collection_service.clone_collection(cid, owner_id='reader')
    assert {c['id'] for c in app_db.get_all_collections()} == before


def test_clone_job_reports_extraction_failures_and_leaves_no_placeholder_documents(env, monkeypatch):  # noqa: F811
    from services.indexing.indexer import DocumentIndexer

    cid, (marked, _) = _source_collection(env)
    indexer_manager.get_indexer(cid).vector_store.metadata_store.set_document_governance(marked, classification='cui')

    def refuse(*args, **kwargs):
        raise ValueError('fixture extraction failure')

    monkeypatch.setattr(DocumentIndexer, 'prepare_document', refuse)
    clone = collection_service.clone_collection(cid, owner_id='reader')
    job = _wait(clone['job_id'])
    summary = job.get('result_summary') or {}
    if isinstance(summary, str):
        import json
        summary = json.loads(summary)
    assert job['status'] == 'failed' or summary.get('failed_files'), job
    store = indexer_manager.get_indexer(clone['id']).vector_store.metadata_store
    assert not store.list_documents()
