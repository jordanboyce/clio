"""An interrupted import's recorded rerun spec must actually be executable."""

from services import collection_bundle as bundle
from services.app_database import app_db
from services.indexer_manager import indexer_manager
from services.upload_service import upload_service
from tests.test_collection_bundle import _source_collection, _wait, env  # noqa: F401


def test_cancelled_import_can_finish_embedding_without_the_original_bundle(env, monkeypatch):  # noqa: F811
    cid, _ = _source_collection(env)
    path, _ = bundle.export_collection(cid)
    with monkeypatch.context() as busy:
        busy.setattr(upload_service, '_dispatch', lambda: None)
        imported = bundle.import_collection(path, owner_id='default')
    assert upload_service.cancel_job(imported['job_id']) == 'cancelled'
    path.unlink()
    job = app_db.get_upload_job(imported['job_id'])
    assert upload_service.can_rerun(job), 'Recorded import spec is not accepted by the dispatcher'
    assert upload_service.server_paths_of(imported['job_id']) == []
    rerun = upload_service.rerun_job(imported['job_id'])
    result = _wait(rerun)
    assert result['status'] == 'completed', result
    indexer = indexer_manager.get_indexer(imported['id'])
    assert indexer.vector_store.index.ntotal == indexer.vector_store.metadata_store.get_total_chunks() > 0
