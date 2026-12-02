"""Real browser regression for classify, portable transfer and website publication.

Search embeddings are the real local model. No external model is called.
"""

import hashlib
import io
import json
import time
import zipfile

from playwright.sync_api import expect


def _collection(clio, name):
    collection = clio.create_collection(name)
    response = clio.http.post('/documents/upload', params={'collection_id': collection.id}, files=[
        ('files', ('drawing.txt', b'The turbine blade tolerance is 12 microns at the root fillet. ' * 20)),
        ('files', ('handbook.txt', b'Staff accrue 25 days of holiday each year. ' * 20)),
    ])
    response.raise_for_status()
    assert not response.json().get('failed')
    clio.refresh(collection)
    return collection


def _download(page, dialog):
    with page.expect_download(timeout=120_000) as downloading:
        dialog.get_by_role('link', name='Download', exact=True).click()
    item = downloading.value
    assert item.failure() is None
    return item.path().read_bytes()


def _wait_import(clio, cid):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        result = clio.http.post('/search', params={'collection_id': cid},
                                json={'query': 'turbine blade tolerance', 'mode': 'keyword', 'top_k': 5})
        result.raise_for_status()
        if result.json()['results']:
            return result.json()['results']
        time.sleep(0.25)
    raise AssertionError('Imported collection never became searchable')


def test_classify_export_import_keeps_source_markings_and_unique_names(open_app, clio):
    collection = _collection(clio, 'E2E controlled transfer')
    page = open_app(collection)
    page.get_by_role('checkbox', name='Select drawing.txt', exact=True).check(force=True)
    page.get_by_role('combobox', name='Set classification marking for selected sources').select_option('cui')
    expect(page.get_by_role('combobox', name='Set classification marking for selected sources')).to_be_enabled()
    # Read the exact document after the UI mutation, not only a toast.
    expect(page.get_by_text('Marked 1 source CUI.', exact=False)).to_be_visible()
    row = next(d for d in clio.http.get('/documents', params={'collection_id': collection.id}).json()['documents']
               if d['filename'] == 'drawing.txt')
    assert row['classification'] == 'cui'

    page.goto(f'{clio.base}/?tab=collections')
    expect(page.get_by_test_id('collection-holds-local-only').first).to_be_visible()
    page.get_by_role('button', name=f'Export collection {collection.name}', exact=True).click()
    dialog = page.get_by_role('dialog', name=f'Export {collection.name}', exact=True)
    expect(dialog.get_by_test_id('export-markings')).to_contain_text('CUI')
    dialog.get_by_role('tab', name='For a website', exact=True).click()
    expect(dialog.get_by_role('alert').first).to_contain_text('cannot be exported for a website')
    expect(dialog.get_by_role('link', name='Download', exact=True)).to_have_attribute('aria-disabled', 'true')
    dialog.get_by_role('tab', name='For another Clio', exact=True).click()
    raw = _download(page, dialog)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        manifest = json.loads(zf.read('manifest.json'))
        assert manifest['contents']['documents'] == 2
        assert any(d.get('classification') == 'cui' for d in manifest['documents'])

    for _ in range(2):
        page.get_by_role('button', name='Import', exact=True).click()
        page.locator('input[type=file][accept=".zip,application/zip"]').set_input_files(
            {'name': 'controlled.clio.zip', 'mimeType': 'application/zip', 'buffer': raw})
        importing = page.get_by_role('dialog', name='Import a collection', exact=True)
        expect(importing.get_by_test_id('import-markings')).to_contain_text('CUI')
        with page.expect_response(lambda r: r.url.endswith('/api/collections/import') and r.request.method == 'POST', timeout=120_000) as response:
            importing.get_by_role('button', name='Import', exact=True).click()
        assert response.value.status == 201
        result = response.value.json()
        hits = _wait_import(clio, result['id'])
        assert any(h['classification'] == 'cui' for h in hits)
        assert next(c for c in clio.http.get('/api/collections').json()['collections'] if c['id'] == result['id'])['local_only']
        page.goto(f'{clio.base}/?tab=collections')
    names = [c['name'] for c in clio.http.get('/api/collections').json()['collections']]
    assert len(names) == len(set(names))


def test_a_marked_collection_copy_uses_one_job_and_keeps_its_sources(open_app, clio):
    collection = _collection(clio, 'E2E marked copy')
    marked = collection.documents['drawing.txt']
    clio.http.patch(f'/documents/{marked}/governance', params={'collection_id': collection.id},
                    json={'classification': 'cui', 'sensitivity': 'restricted'}).raise_for_status()
    page = open_app(collection, 'collections')
    with page.expect_response(lambda r: r.url.endswith(f'/api/collections/{collection.id}/clone') and r.request.method == 'POST') as response:
        page.get_by_role('button', name=f'Make my own copy of {collection.name}', exact=True).click()
    assert response.value.status == 201
    copy = response.value.json()
    job = {}
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        job = clio.http.get(f"/documents/upload/{copy['job_id']}/status").json()
        if job['status'] in ('completed', 'failed', 'cancelled'):
            break
        time.sleep(0.25)
    assert job['status'] == 'completed', job
    jobs = clio.http.get('/documents/jobs', params={'collection_id': copy['id']}).json()
    rows = jobs.get('jobs', []) if isinstance(jobs, dict) else jobs
    assert len([j for j in rows if j['collection_id'] == copy['id']]) == 1
    copied = clio.http.get('/documents', params={'collection_id': copy['id']}).json()['documents']
    assert len(copied) == 2
    drawing = next(d for d in copied if d['document_id'] == marked)
    assert drawing['classification'] == 'cui' and drawing['sensitivity'] == 'restricted'
    assert any(h['classification'] == 'cui' for h in _wait_import(clio, copy['id']))


def test_public_website_export_has_matching_passages_vectors_and_checksums(open_app, clio):
    collection = _collection(clio, 'E2E public export')
    clio.http.put(f'/api/collections/{collection.id}', json={'sensitivity': 'public'}).raise_for_status()
    page = open_app(collection, 'collections')
    page.get_by_role('button', name=f'Export collection {collection.name}', exact=True).click()
    dialog = page.get_by_role('dialog', name=f'Export {collection.name}', exact=True)
    dialog.get_by_role('tab', name='For a website', exact=True).click()
    confirm = dialog.locator('input[name="confirm-public"]')
    expect(confirm).to_be_visible()
    model = dialog.locator('input[name="include-model"]')
    if model.count():
        model.uncheck()
    confirm.check()
    raw = _download(page, dialog)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        manifest = json.loads(zf.read('manifest.json'))
        passages = []
        for entry in manifest['passages']['files']:
            data = zf.read(entry['file'])
            assert hashlib.sha256(data).hexdigest() == entry['sha256']
            passages.extend(json.loads(data))
        assert len(passages) == manifest['passages']['count'] > 0
        assert {p['document_id'] for p in passages} == set(collection.documents.values())
        vectors = manifest['vectors']
        assert vectors['count'] == len(passages)
        data = zf.read(vectors['file'])
        assert len(data) == vectors['count'] * vectors['dimension']
        assert hashlib.sha256(data).hexdigest() == vectors['sha256']
