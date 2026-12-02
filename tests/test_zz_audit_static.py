"""Inherited static export regressions and exploratory performance probes."""

import hashlib
import io
import json
import sqlite3
import time
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from services import static_export as se
from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from tests.test_collection_bundle import SignedEmbedder, _source_collection, env  # noqa: F401
from tests.test_static_export import _audit, _public, kit, site  # noqa: F401
from tests.test_static_reader import _add, check_page


def _listed(manifest):
    from services.static_export.additions import listed_files

    return listed_files(manifest)


def _entries(manifest):
    out = list(manifest["passages"]["files"])
    if manifest.get("vectors"):
        out.append(manifest["vectors"])
    for entry in (manifest.get("additions") or {}).values():
        out += entry.get("files", [])
    return out


def _check_integrity(folder, manifest):
    problems = []
    seen = {}
    for f in _entries(manifest):
        path = folder / f["file"]
        if not path.is_file():
            problems.append(f"{f['file']}: listed, not written")
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != f["sha256"]:
            problems.append(f"{f['file']}: checksum differs")
        if f["file"] in seen:
            problems.append(f"{f['file']}: listed twice")
        seen[f["file"]] = True
    return problems


def test_probe_reserved_names(site, tmp_path):
    cid, ids = _public(site)
    for name in ("changes.txt", "terms.txt", "all.txt", "references.txt"):
        _add(cid, name, f"The {name} source says the Regional Analysis Unit meets on Mondays. " * 12)
    out = tmp_path / "out"
    manifest, _ = se.write_export(cid, out, confirm_public=True, include="reader,terms,changes,book")
    names = se.reader.page_names(manifest["documents"]) if hasattr(se, "reader") else None
    print(json.dumps({d["name"]: d.get("reader") for d in manifest["documents"]}, indent=1))
    problems = _check_integrity(out, manifest)
    print(problems)
    assert not problems


def test_probe_changes_history_lost(site, tmp_path):
    cid, ids = _public(site)
    se.write_export(cid, tmp_path / "a", confirm_public=True, include="changes")
    added = _add(cid, "travel.txt", "Travel is booked through the desk. " * 20)
    m2, _ = se.write_export(cid, tmp_path / "b", confirm_public=True, include="changes")
    assert [e["kind"] for e in m2["additions"]["changes"]["history"]] == ["added"]
    # A plain download in between (no additions).
    se.write_export(cid, tmp_path / "c", confirm_public=True)
    m4, _ = se.write_export(cid, tmp_path / "d", confirm_public=True, include="changes")
    print(m4["additions"]["changes"])
    assert [e["kind"] for e in m4["additions"]["changes"]["history"]] == ["added"]


def test_probe_deterministic_all(kit, site, tmp_path):
    cid, ids = _public(site)
    _add(cid, "travel.txt", "Travel is booked through the Regional Travel Desk. " * 20)
    se.save_addresses(cid, site_url="https://example.org/handbook/", files_base_url="/files/")
    a, da = se.write_export(cid, tmp_path / "a", confirm_public=True, include="all", site=True)
    time.sleep(1.1)
    b, db_ = se.write_export(cid, tmp_path / "b", confirm_public=True, include="all", site=True)
    print("included", da["include"])
    diffs = []
    for p in sorted((tmp_path / "a").rglob("*")):
        if p.is_file():
            q = tmp_path / "b" / p.relative_to(tmp_path / "a")
            if not q.is_file():
                diffs.append(f"missing {p}")
            elif p.read_bytes() != q.read_bytes():
                diffs.append(p.relative_to(tmp_path / "a").as_posix())
    print("differ:", diffs)
    print("changes:", {k: v for k, v in b["additions"]["changes"].items() if k != "files"})
    assert _check_integrity(tmp_path / "a" / "search", a) == []
    assert set(diffs) <= {"search/manifest.json"}


def test_probe_link_source_credentials(site, tmp_path):
    cid, ids = _public(site)
    indexer_manager.get_indexer(cid)
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE documents SET source_type='url', source_path='https://reader:s3cret@intranet.example/expenses' "
                     "WHERE document_id=?", (ids[1],))
    manifest, _ = se.write_export(cid, tmp_path / "out", confirm_public=True)
    raw = (tmp_path / "out" / "manifest.json").read_text(encoding="utf-8")
    assert "s3cret" not in raw


def test_probe_preview_matches(site, tmp_path):
    cid, ids = _public(site)
    for i in range(6):
        _add(cid, f"doc{i}.txt", f"Document {i} explains the Regional Analysis Unit and its {i} duties at length. " * 30)
    pre = se.preview(cid)
    out = tmp_path / "out"
    manifest, _ = se.write_export(cid, out, confirm_public=True, include="all")
    real_pass = sum((out / f["file"]).stat().st_size for f in manifest["passages"]["files"])
    print("passages", pre["passages"], manifest["passages"]["count"], "bytes est", pre["passages_bytes"], "real", real_pass)
    print("vectors", pre["vectors_bytes"], manifest["vectors"]["bytes"])
    for a in pre["additions"]:
        entry = (manifest.get("additions") or {}).get(a["id"])
        real = sum(f["bytes"] for f in entry["files"]) if entry else None
        print(a["id"], a["available"], a["bytes"], real, a.get("reason"))
    assert pre["passages"] == manifest["passages"]["count"]


# ───────────────────────── batch 2 ─────────────────────────

HOSTILE_NAMES = [
    '<img src=x onerror=alert(1)>.txt',
    '"quoted" & <b>bold</b>.txt',
    'Übersicht – 2024 ✓ 手册.txt',
    "x" * 230 + ".txt",
    "CON.txt",
    "it's a 100% #1 file?.txt",
    "]]> </loc><loc>https://evil.example/.txt",
]


def _rename(cid, doc_id, name):
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE documents SET filename=? WHERE document_id=?", (name, doc_id))
        conn.commit()


def test_probe_hostile_names_everywhere(kit, site, tmp_path):
    col = collection_service.create_collection(
        name='</title><script>alert("n")</script> & Co', description='"><script>alert("d")</script> {{ x }}',
        embedding_model="fake-embed")
    cid = col["id"]
    app_db.update_collection(cid, sensitivity="public")
    for i, name in enumerate(HOSTILE_NAMES):
        doc = _add(cid, f"plain{i}.txt", f"Source number {i} talks about the Regional Analysis Unit and budget {i}. " * 15)
        _rename(cid, doc, name)
    se.save_addresses(cid, site_url="https://example.org/handbook", files_base_url="https://example.org/files")
    out = tmp_path / "out"
    manifest, detail = se.write_export(cid, out, confirm_public=True, include="all", site=True)
    print("included", detail["include"])
    data = out / "search"
    assert _check_integrity(data, manifest) == []
    for p in sorted(out.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(out).as_posix()
        assert rel.isascii(), rel
        raw = p.read_bytes()
        if rel.startswith("search/read/") and rel.endswith(".html"):
            check_page(raw.decode("utf-8"))
            assert b"<script>alert" not in raw and b"<img src=x" not in raw, rel
        if rel.endswith(".json") and not rel.startswith(("vendor/", "models/")):
            json.loads(raw)
        if rel.endswith(".xml"):
            ET.fromstring(raw)
            print(rel, raw.decode("utf-8")[:1500])
        if rel.endswith("webmanifest"):
            json.loads(raw)
    print((out / "llms.txt").read_text(encoding="utf-8"))
    print((data / "markdown/_index.md").read_text(encoding="utf-8"))
    for d in manifest["documents"]:
        print(d["name"][:40], "|", d.get("reader"), "|", (d.get("link") or {}).get("url", "")[:120])
    zip_path, fname, _ = se.export_zip(cid, confirm_public=True, include="all", site=True)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert zf.testzip() is None
    zip_path.unlink()
    print("zip name", fname.encode("unicode_escape"))
    assert all(n.isascii() for n in names)


def test_probe_local_only_after_cache(site, tmp_path):
    from services import governance

    cid, ids = _public(site)
    indexer_manager.get_indexer(cid)
    assert se.preview(cid)["ready"]
    se.write_export(cid, tmp_path / "a", confirm_public=True)
    print(governance.set_document_classification.__code__.co_varnames[:6])
    governance.set_document_classification(cid, ids[0], "cui", actor="owner@example.org")
    pre = se.preview(cid)
    print(pre["blockers"])
    assert pre["blockers"] and pre["blockers"][0]["code"] == "local_only"


def test_probe_include_parsing(site, tmp_path):
    cid, ids = _public(site)
    for n, inc in enumerate(["all,bogus", "Reader", " reader , terms ", "reader,reader", ",", "related", "offline",
                             "answers", "tables", "transcripts", "references", "llms", "terms", ["reader", "bogus"]]):
        try:
            m, d = se.write_export(cid, tmp_path / f"o{n}", confirm_public=True, include=inc)
            print(repr(inc), "->", d["include"])
        except se.StaticExportError as e:
            print(repr(inc), "REFUSED", e.code, str(e)[:100])


def test_probe_answer_citing_deleted_source(site, tmp_path):
    from services.static_export import answers

    cid, ids = _public(site)
    indexer = indexer_manager.get_indexer(cid)
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        chunk = conn.execute("SELECT chunk_id, text FROM chunks WHERE document_id=? LIMIT 1", (ids[0],)).fetchone()
        other = conn.execute("SELECT chunk_id, text FROM chunks WHERE document_id=? LIMIT 1", (ids[1],)).fetchone()
    a1 = answers.add_answer(cid, "How many days of holiday?", "Staff accrue 25 days of holiday a year [Source 1].",
                            [chunk[0]], actor="o")
    a2 = answers.add_answer(cid, "When are expenses paid?", "Expenses are reimbursed within thirty days [Source 1].",
                            [other[0]], actor="o")
    answers.approve_answer(cid, a1["id"], actor="o")
    answers.approve_answer(cid, a2["id"], actor="o")
    print(answers.review(cid)["ready"])
    indexer.delete_document(ids[0])
    indexer.save_index()
    rev = answers.review(cid)
    print([(a["question"], a["status"]) for a in rev["answers"]])
    m, d = se.write_export(cid, tmp_path / "o", confirm_public=True, include="answers")
    body = json.loads((tmp_path / "o" / "answers.json").read_text(encoding="utf-8"))
    print([a["question"] for a in body["answers"]], m["additions"]["answers"]["count"])
    assert ids[0] not in (tmp_path / "o" / "answers.json").read_text(encoding="utf-8")


def test_probe_preview_ready_but_export_refused(site, tmp_path):
    cid, ids = _public(site)
    indexer = indexer_manager.get_indexer(cid)
    row_ids = indexer.vector_store.metadata_store.get_document_chunk_rowids(ids[0])
    with indexer.vector_store._index_lock:
        indexer.vector_store.index.remove_ids(np.asarray(row_ids[:1], dtype=np.int64))
        indexer.vector_store._dirty = True
    indexer.save_index()
    pre = se.preview(cid)
    print("ready", pre["ready"], pre["blockers"], pre["search"])
    with pytest.raises(se.StaticExportError) as e:
        se.write_export(cid, tmp_path / "out", confirm_public=True)
    print(e.value.code)
    assert pre["ready"] is False


def test_probe_same_filename_twice(site, tmp_path):
    cid, ids = _public(site)
    _add(cid, "holidays.txt", "Completely different text about holidays in 2027 and the Regional Unit. " * 20)
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT document_id, filename FROM documents ORDER BY filename").fetchall()
    print(rows)


def test_probe_timing(site, tmp_path):
    import cProfile
    import pstats

    cid, ids = _public(site)
    docs_dir = collection_service.get_documents_path(cid)
    indexer = indexer_manager.get_indexer(cid)
    t = time.perf_counter()
    for i in range(300):
        name = f"policy-{i:03d}.txt"
        (docs_dir / name).write_text(
            f"Policy {i} of the Regional Analysis Unit covers topic {i * 7} and budget line {i * 13}. " * 12,
            encoding="utf-8")
        indexer.index_document(docs_dir / name, name, collection_id=cid)
    indexer.save_index()
    print("index 300 docs", round(time.perf_counter() - t, 2))
    t = time.perf_counter()
    pre = se.preview(cid)
    print("preview", round(time.perf_counter() - t, 3), pre["passages"])
    t = time.perf_counter()
    se.write_export(cid, tmp_path / "a", confirm_public=True)
    print("plain", round(time.perf_counter() - t, 3))
    pr = cProfile.Profile()
    pr.enable()
    t = time.perf_counter()
    m, d = se.write_export(cid, tmp_path / "b", confirm_public=True, include="all")
    print("all", round(time.perf_counter() - t, 3), d["include"])
    pr.disable()
    s = io.StringIO()
    pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(30)
    print(s.getvalue()[:7000])
    t = time.perf_counter()
    z, _, _ = se.export_zip(cid, confirm_public=True, include="all")
    print("zip all", round(time.perf_counter() - t, 3), z.stat().st_size)
    z.unlink()


# ───────────────────────── batch 3: collection management ─────────────────────────

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def api(env, monkeypatch):  # noqa: F811
    from api import collections as collections_api
    from api import deps, documents as documents_api

    monkeypatch.setattr(deps, "_initialized", True)
    app = FastAPI()
    app.include_router(documents_api.router)
    app.include_router(collections_api.router)
    return TestClient(app, raise_server_exceptions=False)


def _show(label, r):
    try:
        body = r.json()
    except Exception:  # noqa: BLE001
        body = r.text
    print(label, r.status_code, str(body)[:260].encode("ascii", "backslashreplace").decode())


def test_probe_create_validation(api):
    for body in [{"name": "   "}, {"name": "\t\n"}, {"name": "Dup"}, {"name": "Dup"}, {"name": "dup"},
                 {"name": "x" * 200}, {"name": "x" * 201}, {"name": "a\x00b‮<b>"}, {"name": ["a"]},
                 {"name": "M", "embedding_model": 5}, {"name": "N", "embedding_model": "no-such-model"},
                 {"name": "C", "color": "red;background:url(x)"}, {"name": "D", "description": 5},
                 {"name": "E", "visibility": "bogus", "sensitivity": "public", "classification": "cui"},
                 {}]:
        _show(repr(body)[:60], api.post("/api/collections", json=body))
    listed = api.get("/api/collections").json()["collections"]
    print([(c["id"], c["name"][:20], c.get("sensitivity"), c.get("classification"), c["embedding_model"]) for c in listed])


def test_probe_update_validation(api):
    cid = api.post("/api/collections", json={"name": "Orig", "description": "desc", "color": "#112233"}).json()["id"]
    api.put(f"/api/collections/{cid}", json={"guide": "Use plain words."})
    for body in [{"name": ""}, {"name": "   "}, {"nmae": "typo", "owner_id": "mallory", "id": "x"},
                 {"description": "only this"}, {"embedding_model": ""}, {"embedding_model": 5},
                 {"published": "false"}, {"color": "zzz"}, {"sensitivity": ""}, {"sensitivity": "PUBLIC "},
                 {"classification": "nope"}, {"chunk_size": 400}, {"guide": ""}, {"description": ""},
                 {"name": None, "description": None}]:
        r = api.put(f"/api/collections/{cid}", json=body)
        c = api.get(f"/api/collections/{cid}").json()
        _show(repr(body)[:50], r)
        print("    now:", {k: c.get(k) for k in ("name", "description", "color", "embedding_model", "published",
                                                "sensitivity", "classification", "chunk_size", "guide")})


def test_probe_update_audit_on_refusal(api):
    cid = api.post("/api/collections", json={"name": "Aud"}).json()["id"]
    r = api.put(f"/api/collections/{cid}", json={"sensitivity": "public", "classification": "cui", "chunk_size": -5})
    _show("refused", r)
    print("sens", [(a["action"], a["detail"]) for a in app_db.list_audit_events(action="collection.sensitivity")])
    print("class", [(a["action"], a["detail"]) for a in app_db.list_audit_events(action="collection.classification")])
    print("now", collection_service.get_collection(cid)["sensitivity"], collection_service.get_collection(cid).get("classification"))
    r = api.put("/api/collections/nope1234", json={"sensitivity": "public"})
    _show("nonexistent", r)
    print("sens", [(a["collection_id"], a["detail"]) for a in app_db.list_audit_events(action="collection.sensitivity")])
    _show("stats nope", api.get("/api/collections/nope5678/stats"))
    print("dir created:", (collection_service.base_dir / "nope5678").exists(), (collection_service.base_dir / "nope1234").exists())
    _show("delete nope", api.delete("/api/collections/nope9999"))
    _show("get nope", api.get("/api/collections/nope9999"))
    print("dirs:", sorted(p.name for p in collection_service.base_dir.iterdir()))


def test_probe_list_timing(api):
    from services.metadata_store import MetadataStore  # noqa: F401

    first = collection_service.create_collection(name="seed", embedding_model="fake-embed")["id"]
    _add(first, "a.txt", "Staff accrue 25 days of holiday a year. " * 20)
    indexer_manager.close_indexer(first)
    src = collection_service.get_indexes_path(first) / "metadata.db"
    import shutil
    for i in range(200):
        cid = collection_service.create_collection(name=f"c{i}", embedding_model="fake-embed")["id"]
        shutil.copyfile(src, collection_service.get_indexes_path(cid) / "metadata.db")
        if i % 2:
            app_db.update_collection(cid, guide="Answer in plain words. " * 20)
    for _ in range(2):
        t = time.perf_counter()
        r = api.get("/api/collections")
        dt = time.perf_counter() - t
        print("list", len(r.json()["collections"]), "collections in", round(dt, 3), "s")
    import cProfile
    import pstats
    pr = cProfile.Profile()
    pr.enable()
    collection_service.get_all_collections()
    pr.disable()
    s = io.StringIO()
    pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(18)
    print(s.getvalue()[:4500])


def test_probe_delete_leftovers(api, env):  # noqa: F811
    from services.static_export import answers

    cid = api.post("/api/collections", json={"name": "Doomed", "embedding_model": "fake-embed"}).json()["id"]
    doc = _add(cid, "a.txt", "Staff accrue 25 days of holiday a year. " * 20)
    app_db.update_collection(cid, sensitivity="public")
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        chunk = conn.execute("SELECT chunk_id FROM chunks LIMIT 1").fetchone()[0]
    conn.close()
    answers.add_answer(cid, "How many days?", "Staff accrue 25 days of holiday a year [Source 1].", [chunk], actor="o")
    se.save_addresses(cid, files_base_url="https://example.org/files/", site_url="https://example.org/")
    z, _, _ = se.export_zip(cid, confirm_public=True)
    z.unlink()
    share = app_db.create_share(cid, "default", "read")
    app_db.accept_share(share, "bob@example.org") if hasattr(app_db, "accept_share") else None
    with sqlite3.connect(app_db.db_path) as conn:
        print("config before:", [r[0] for r in conn.execute("SELECT key FROM config WHERE key LIKE ?", (f"%{cid}%",))])
    conn.close()
    _show("stats", api.get(f"/api/collections/{cid}/stats"))
    _show("delete", api.delete(f"/api/collections/{cid}"))
    with sqlite3.connect(app_db.db_path) as conn:
        left = [r[0] for r in conn.execute("SELECT key FROM config WHERE key LIKE ?", (f"%{cid}%",))]
        print("config after:", left)
        for table in ("collection_share_users", "collection_expertise", "upload_jobs", "collection_documents",
                      "collection_shares", "collection_group_grants"):
            try:
                if table == "collection_share_users":
                    n = conn.execute("SELECT COUNT(*) FROM collection_share_users WHERE share_id=?", (share,)).fetchone()[0]
                else:
                    n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE collection_id=?", (cid,)).fetchone()[0]
                print(table, n)
            except sqlite3.OperationalError as e:
                print(table, "ERR", e)
    conn.close()
    print("folder:", (collection_service.base_dir / cid).exists(), sorted(p.name for p in collection_service.base_dir.iterdir()))
    print("indexer cached:", cid in indexer_manager._indexers)
    assert left == []


@pytest.mark.parametrize("step", ["nothing", "preview", "export", "export_reader", "addresses_get", "save_addresses",
                                  "answers_review", "library_titles", "stats"])
def test_probe_delete_after(api, env, step):  # noqa: F811
    import gc

    cid = api.post("/api/collections", json={"name": "Doomed", "embedding_model": "fake-embed"}).json()["id"]
    _add(cid, "a.txt", "Staff accrue 25 days of holiday a year. " * 20)
    app_db.update_collection(cid, sensitivity="public")
    if step == "preview":
        se.preview(cid)
    elif step == "export":
        z, _, _ = se.export_zip(cid, confirm_public=True)
        z.unlink()
    elif step == "export_reader":
        z, _, _ = se.export_zip(cid, confirm_public=True, include="reader")
        z.unlink()
    elif step == "addresses_get":
        se.addresses(cid)
    elif step == "save_addresses":
        se.save_addresses(cid, files_base_url="/files/")
    elif step == "answers_review":
        from services.static_export import answers
        answers.review(cid)
    elif step == "library_titles":
        se._library_titles(cid, [])
    elif step == "stats":
        api.get(f"/api/collections/{cid}/stats")
    r = api.delete(f"/api/collections/{cid}")
    print(step, r.status_code, "folder left:", (collection_service.base_dir / cid).exists(),
          sorted(p.name for p in collection_service.base_dir.iterdir()))
    gc.collect()


@pytest.mark.parametrize("step", ["empty", "upload", "upload_stats", "upload_list", "upload_get"])
def test_probe_http_delete(api, env, step):  # noqa: F811
    cid = api.post("/api/collections", json={"name": "Doomed", "embedding_model": "fake-embed"}).json()["id"]
    if step != "empty":
        r = api.post("/documents/upload", params={"collection_id": cid},
                     files=[("files", ("a.txt", b"Staff accrue 25 days of holiday a year. " * 20, "text/plain"))])
        assert r.status_code == 201
    if step == "upload_stats":
        api.get(f"/api/collections/{cid}/stats")
    if step == "upload_list":
        api.get("/api/collections")
    if step == "upload_get":
        api.get(f"/api/collections/{cid}")
    r = api.delete(f"/api/collections/{cid}")
    print(step, r.status_code, "folder left:", (collection_service.base_dir / cid).exists(),
          sorted(p.name for p in collection_service.base_dir.iterdir()))


def test_probe_who_holds(api, env):  # noqa: F811
    import gc

    cid = api.post("/api/collections", json={"name": "Doomed", "embedding_model": "fake-embed"}).json()["id"]
    r = api.post("/documents/upload", params={"collection_id": cid},
                 files=[("files", ("a.txt", b"Staff accrue 25 days of holiday a year. " * 20, "text/plain"))])
    assert r.status_code == 201
    indexer_manager.close_indexer(cid)

    def count():
        return sum(1 for o in gc.get_objects() if isinstance(o, sqlite3.Connection))

    print("live connections before gc:", count(), "gc enabled", gc.isenabled(), gc.get_threshold(), gc.get_count())
    n = gc.collect()
    print("collected", n, "live connections after gc:", count())
    from services.db_helpers import _get_document_count_from_metadata
    print("count()", count())
    _get_document_count_from_metadata(cid)
    print("after one count helper call, live connections:", count())
    gc.collect()
    ok = collection_service.delete_collection(cid)
    print("direct delete after gc:", ok, "folder left:", (collection_service.base_dir / cid).exists(),
          sorted(p.name for p in collection_service.base_dir.iterdir()))


from tests.test_groups import client as private_groups_client, fresh_db, setting  # noqa: E402,F401


def test_probe_private(private_groups_client):
    from tests.identity_helpers import as_user

    c = private_groups_client
    ALICE, BOB, CAROL = "alice@example.com", "bob@example.com", "carol@example.com"
    cid = c.post("/api/collections", json={"name": "Alice notes"}, headers=as_user(ALICE)).json()["id"]
    c.put(f"/api/collections/{cid}/groups", json={"group": "research", "permission": "readwrite"}, headers=as_user(ALICE))
    member = as_user(BOB, ["research"])
    for label, call in [
        ("put", lambda h: c.put(f"/api/collections/{cid}", json={"description": "x"}, headers=h)),
        ("delete", lambda h: c.delete(f"/api/collections/{cid}", headers=h)),
        ("stats", lambda h: c.get(f"/api/collections/{cid}/stats", headers=h)),
        ("get", lambda h: c.get(f"/api/collections/{cid}", headers=h)),
        ("static preview", lambda h: c.get(f"/api/collections/{cid}/export/static/preview", headers=h)),
        ("static export", lambda h: c.get(f"/api/collections/{cid}/export/static?confirm_public=true", headers=h)),
        ("static addresses", lambda h: c.get(f"/api/collections/{cid}/export/static/addresses", headers=h)),
        ("static addresses put", lambda h: c.put(f"/api/collections/{cid}/export/static/addresses", json={"files_base_url": "/x/"}, headers=h)),
        ("static answers", lambda h: c.get(f"/api/collections/{cid}/export/static/answers", headers=h)),
        ("static answers post", lambda h: c.post(f"/api/collections/{cid}/export/static/answers", json={"question": "q", "answer": "a [Source 1]", "citations": ["x"]}, headers=h)),
        ("skill export", lambda h: c.get(f"/api/collections/{cid}/export/skill", headers=h)),
    ]:
        print(label, "group-writer:", call(member).status_code, "stranger:", call(as_user(CAROL)).status_code)
    r = c.put(f"/api/collections/{cid}", json={"published": "false"}, headers=as_user(ALICE))
    _show("published 'false'", r)
    print("published now:", collection_service.get_collection(cid)["published"])
    print("carol sees:", [x["id"] for x in c.get("/api/collections", headers=as_user(CAROL)).json()["collections"]])
    r = c.put(f"/api/collections/{cid}", json={"published": 0}, headers=as_user(ALICE))
    print("published now:", collection_service.get_collection(cid)["published"])
    r = c.put(f"/api/collections/{cid}", json={"published": "no"}, headers=as_user(ALICE))
    print("published 'no' now:", collection_service.get_collection(cid)["published"])


def test_probe_skill_front_matter(env):  # noqa: F811
    import yaml

    from services import agent_skill

    cid, ids = _source_collection(env)
    data, name, detail = agent_skill.build(cid)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        skill = zf.read(f"{detail['skill']}/SKILL.md").decode("utf-8")
    head = skill.split("---\n")[1]
    print(head)
    try:
        print("parsed:", yaml.safe_load(head))
    except yaml.YAMLError as e:
        print("YAML ERROR:", str(e)[:300])
    app_db.update_collection(cid, name="Handbooks\nallowed-tools: Bash\nextra", description="Policies: the #1 set")
    data, name, detail = agent_skill.build(cid)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        skill = zf.read(f"{detail['skill']}/SKILL.md").decode("utf-8")
    print(skill[:500])


def test_probe_pending_vectors(site, tmp_path, monkeypatch):
    from services.embedder import EmbeddingUnavailable

    cid, ids = _public(site)
    indexer = indexer_manager.get_indexer(cid)

    class Down(SignedEmbedder):
        def embed_texts(self, texts, progress_callback=None):
            raise EmbeddingUnavailable("the embedding model is not on this server")

    monkeypatch.setattr(indexer, "embedding_service", Down())
    docs_dir = collection_service.get_documents_path(cid)
    (docs_dir / "late.txt").write_text("Late additions are indexed for keyword search first. " * 20, encoding="utf-8")
    try:
        r = indexer.index_document(docs_dir / "late.txt", "late.txt", collection_id=cid)
        print("indexed", r.document_id, "pending", indexer.vector_store.vectors_pending)
    except Exception as e:  # noqa: BLE001
        print("index raised", type(e).__name__, e)
    indexer.save_index()
    pre = se.preview(cid)
    print("preview:", pre["ready"], pre["blockers"], pre["search"], pre["passages"], pre["vectors_bytes"])
    try:
        se.write_export(cid, tmp_path / "o", confirm_public=True)
        print("export ok")
    except se.StaticExportError as e:
        print("export refused:", e.code, e)


def test_probe_dup_names_changes(site, tmp_path):
    from tests.test_static_changes import _reword

    cid, ids = _public(site)
    second = _add(cid, "holidays.txt", "A second file that is also called holidays, about 2027 leave. " * 20)
    m1, _ = se.write_export(cid, tmp_path / "a", confirm_public=True, include="changes")
    print([(d["name"], d["id"], d.get("reader")) for d in m1["documents"]])
    for which in (second, ids[0]):
        indexer = indexer_manager.get_indexer(cid)
        indexer.delete_document(which)
        indexer.save_index()
        new = _add(cid, "holidays.txt", f"Rewritten holidays text number {which} with new words entirely. " * 20)
        m, _ = se.write_export(cid, tmp_path / f"b{which}", confirm_public=True, include="changes")
        print("replaced", which, "->", new, [(e["kind"], e["id"], e.get("was")) for e in m["additions"]["changes"]["history"]][:3])
        print("   reader:", [(d["id"], d.get("reader")) for d in m["documents"]])


def test_probe_empty_collection_http(api):
    cid = api.post("/api/collections", json={"name": "Empty", "embedding_model": "fake-embed"}).json()["id"]
    api.put(f"/api/collections/{cid}", json={"sensitivity": "public"})
    _show("preview (no db)", api.get(f"/api/collections/{cid}/export/static/preview"))
    _show("export (no db)", api.get(f"/api/collections/{cid}/export/static?confirm_public=true"))
    api.get(f"/api/collections/{cid}/stats")
    _show("preview (db)", api.get(f"/api/collections/{cid}/export/static/preview"))
    _show("export (db)", api.get(f"/api/collections/{cid}/export/static?confirm_public=true"))
    _show("ppf=0", api.get(f"/api/collections/{cid}/export/static?confirm_public=true&passages_per_file=0"))
    _show("ppf=x", api.get(f"/api/collections/{cid}/export/static?confirm_public=true&passages_per_file=x"))
    _show("addresses", api.get(f"/api/collections/{cid}/export/static/addresses"))
    _show("answers", api.get(f"/api/collections/{cid}/export/static/answers"))
    _show("skill", api.get(f"/api/collections/{cid}/export/skill"))
    _show("site_url ?", api.put(f"/api/collections/{cid}/export/static/addresses", json={"site_url": "https://example.org/docs?x=1#frag", "files_base_url": "https://example.org/files/#top"}))


def test_probe_cross_file_consistency(kit, site, tmp_path):
    import re

    from services.static_export import answers

    cid, ids = _public(site)
    for i in range(5):
        _add(cid, f"unit-{i}.txt", f"Unit {i} of the Regional Analysis Unit reports to the Budget Office on day {i}. " * 25)
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    conn = sqlite3.connect(db)
    chunk = conn.execute("SELECT chunk_id FROM chunks WHERE document_id=? LIMIT 1", (ids[0],)).fetchone()[0]
    conn.close()
    a = answers.add_answer(cid, "How many days of holiday?", "Staff accrue 25 days of holiday a year [Source 1].",
                           [chunk], actor="o")
    answers.approve_answer(cid, a["id"], actor="o")
    se.save_addresses(cid, site_url="https://example.org/h/", files_base_url="/files/")
    pre = se.preview(cid)
    out = tmp_path / "out"
    manifest, detail = se.write_export(cid, out, confirm_public=True, include="all", site=True, passages_per_file=7)
    data = out / "search"
    print("included", detail["include"])
    passages = []
    for f in manifest["passages"]["files"]:
        got = json.loads((data / f["file"]).read_text(encoding="utf-8"))
        assert len(got) == f["count"]
        passages += got
    real_bytes = sum((data / f["file"]).stat().st_size for f in manifest["passages"]["files"])
    print("passages", pre["passages"], len(passages), "est bytes", pre["passages_bytes"], "real", real_bytes,
          "files est", pre["passage_files"], "real", len(manifest["passages"]["files"]))
    pid = [p["id"] for p in passages]
    assert len(pid) == len(set(pid)) == manifest["passages"]["count"] == manifest["vectors"]["count"]
    doc_ids = {d["id"] for d in manifest["documents"]}
    assert {p["document_id"] for p in passages} <= doc_ids
    assert (data / "vectors.bin").stat().st_size == len(pid) * manifest["vectors"]["dimension"]
    rows = [json.loads(line) for line in (data / "data/passages.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in rows] == pid and [r["row"] for r in rows] == list(range(len(pid)))
    assert np.load(data / "data/vectors.npy").shape == (len(pid), manifest["vectors"]["dimension"])
    for d in manifest["documents"]:
        page = (data / d["reader"]).read_text(encoding="utf-8")
        mine = [p["id"] for p in passages if p["document_id"] == d["id"]]
        assert all(f'id="p-{i}"' in page for i in mine), d["name"]
        rel = json.loads((data / manifest["additions"]["related"]["sources"][d["id"]]).read_text(encoding="utf-8"))
        assert {r["id"] for r in rel["related"]} <= set(pid) and rel["source"] == d["id"]
        assert (data / manifest["additions"]["markdown"]["pages"][d["id"]]).is_file()
    ans = json.loads((data / "answers.json").read_text(encoding="utf-8"))
    assert all(c["id"] in pid and c["document_id"] in doc_ids for a_ in ans["answers"] for c in a_["citations"])
    print("answers", len(ans["answers"]), ans["threshold"], ans["model"])
    terms = (data / "read/terms.html").read_text(encoding="utf-8")
    for href in re.findall(r'href="([^"#]+)#(p-[^"]+)"', terms):
        assert f'id="{href[1]}"' in (data / "read" / href[0]).read_text(encoding="utf-8")
    site_map = ET.fromstring((data / "sitemap.xml").read_bytes())
    for loc in site_map.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc"):
        assert loc.text.startswith("https://example.org/h/")
        assert (out / loc.text[len("https://example.org/h/"):]).is_file(), loc.text
    llms = (out / "llms.txt").read_text(encoding="utf-8")
    for link in re.findall(r"\]\((https://example.org/h/[^)]+)\)", llms):
        assert (out / link[len("https://example.org/h/"):]).is_file(), link
    assert _check_integrity(data, manifest) == []
    # a second identical export
    m2, _ = se.write_export(cid, tmp_path / "out2", confirm_public=True, include="all", site=True, passages_per_file=7)
    strip = lambda m: json.dumps({k: v for k, v in m.items() if k != "exported_at"}, sort_keys=True)  # noqa: E731
    a_, b_ = json.loads(strip(manifest)), json.loads(strip(m2))
    diff = [k for k in a_ if a_[k] != b_[k]]
    print("manifest keys that differ:", diff)
    if "additions" in diff:
        print("  additions differ:", [k for k in a_["additions"] if a_["additions"][k] != b_["additions"][k]])


def test_probe_flagged(site, tmp_path):
    cid, ids = _public(site)
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store
    store.set_document_governance(ids[1], policy_status="flagged")
    pre = se.preview(cid)
    print({k: pre[k] for k in ("ready", "blockers", "documents", "held_excluded", "not_public_excluded")})
    m, d = se.write_export(cid, tmp_path / "o", confirm_public=True)
    print([x["name"] for x in m["documents"]], d)


def test_probe_counts(api):
    cid = api.post("/api/collections", json={"name": "Counts", "embedding_model": "fake-embed"}).json()["id"]

    def state(label):
        listed = {c["id"]: c for c in api.get("/api/collections").json()["collections"]}[cid]
        got = api.get(f"/api/collections/{cid}").json()
        stats = api.get(f"/api/collections/{cid}/stats").json()
        print(label, "list", listed["document_count"], listed["storage_bytes"], "| get", got["document_count"],
              got["storage_bytes"], "| stats", stats["total_documents"], stats["total_chunks"], stats["storage_bytes"])

    state("empty")
    r = api.post("/documents/upload", params={"collection_id": cid},
                 files=[("files", ("a.txt", b"Staff accrue 25 days of holiday a year. " * 20, "text/plain"))])
    _show("upload", r)
    state("one")
    r = api.post("/documents/upload", params={"collection_id": cid}, files=[("files", ("empty.txt", b"", "text/plain"))])
    _show("upload empty", r)
    state("after failed upload")
    r = api.post("/documents/upload", params={"collection_id": cid},
                 files=[("files", ("b.txt", b"Expenses are reimbursed within thirty days. " * 20, "text/plain"))])
    doc_b = r.json()
    state("two")
    docs = indexer_manager.get_indexer(cid).vector_store.metadata_store.list_documents()
    r = api.delete(f"/documents/{docs[0]['document_id']}", params={"collection_id": cid})
    _show("delete doc", r)
    state("after delete")
