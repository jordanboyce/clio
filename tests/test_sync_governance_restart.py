"""A queued folder update cannot erase the decisions on its previous version."""

from services import data_controls, governance
from tests.test_zz_audit_marking import catalog, sync_world  # noqa: F401


def test_cancelled_or_interrupted_sync_keeps_the_marked_previous_source(sync_world, catalog, monkeypatch):  # noqa: F811
    from services.upload_service import UploadService

    indexer, service, root = sync_world['indexer'], sync_world['service'], sync_world['root']
    service.sync_folder(str(root), 'default')
    path = str((root / 'drawing.txt').resolve())
    old = next(d for d in indexer.list_documents() if d['source_path'] == path)
    governance.set_document_classification('default', old['document_id'], 'cui')
    governance.set_document_sensitivity('default', old['document_id'], 'restricted')
    (root / 'drawing.txt').write_text('The turbine blade tolerance is now 9 microns. ' * 20, encoding='utf-8')

    # The replacement waits behind other work rather than starting inline.
    monkeypatch.setattr(service, '_submit', UploadService._submit.__get__(service))
    monkeypatch.setattr(service, '_dispatch', lambda: None)
    result = service.sync_folder(str(root), 'default')
    store = indexer.vector_store.metadata_store
    previous = store.get_document_info(old['document_id'])
    assert previous is not None, 'Queued sync removed the only persisted copy of its source marking'
    assert previous['classification'] == 'cui'
    assert previous['sensitivity'] == 'restricted'
    # Losing process memory must not lose the restriction.
    with data_controls._kept_local_lock:
        data_controls._kept_local.clear()
    assert data_controls.holds_local_only('default')
    assert service.cancel_job(result['job_id']) == 'cancelled'
    assert store.get_document_info(old['document_id'])['classification'] == 'cui'
