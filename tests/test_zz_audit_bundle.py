"""Audit, December 2026: the collection bundle (export, import preview, import) and clone.

Inherited audit reproductions, retained as regression tests for the repaired
transfer and collection lifecycle paths.
"""

import hashlib
import json
import os
import sqlite3
import zipfile

import pytest

import config
from services import collection_bundle as cb
from services import data_controls, governance
from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from services.safe_names import safe_upload_name
from tests.test_collection_bundle import SignedEmbedder, _rewrite_bundle, _source_collection, _wait, env  # noqa: F401
from tests.test_private_collections import fresh_db, private_client  # noqa: F401

HOLIDAYS = "Staff accrue 25 days of holiday a year. " * 20
EXPENSES = "Expenses are reimbursed within thirty days. " * 20


def _rows(cid):
    with sqlite3.connect(collection_service.get_indexes_path(cid) / "metadata.db") as conn:
        conn.row_factory = sqlite3.Row
        return {r["document_id"]: dict(r) for r in conn.execute("SELECT * FROM documents")}


def _by_name(cid):
    return {row["filename"]: row for row in _rows(cid).values()}


def _store(cid):
    return indexer_manager.get_indexer(cid).vector_store.metadata_store


def _first_chunk(cid, document_id):
    with sqlite3.connect(collection_service.get_indexes_path(cid) / "metadata.db") as conn:
        return conn.execute("SELECT chunk_id FROM chunks WHERE document_id = ? ORDER BY id",
                            (document_id,)).fetchone()[0]


def _clone(cid, owner="bob@example.com"):
    clone = collection_service.clone_collection(cid, owner_id=owner)
    job = _wait(clone["job_id"], timeout=60)
    assert job["status"] == "completed", job
    return clone["id"]


# ── Clone ────────────────────────────────────────────────────────────────────


def test_clone_keeps_a_source_marked_local_only_local(env, monkeypatch):  # noqa: F811
    """docs/CLASSIFICATION.md: "A clone copies the marking the same way."""
    cid, (holidays, _) = _source_collection(env)
    _store(cid).set_document_governance(holidays, classification="cui")
    assert data_controls.holds_local_only(cid) is True

    asked = []
    real = SignedEmbedder.embed_texts

    def spy(self, texts, progress_callback=None):
        newest = app_db.get_all_collections()[-1]["id"]
        asked.append(data_controls.holds_local_only(newest))
        return real(self, texts, progress_callback=progress_callback)

    monkeypatch.setattr(SignedEmbedder, "embed_texts", spy)
    new = _clone(cid)

    assert asked and all(asked), "the copy was embedded while nothing marked it local only"
    assert _by_name(new)["holidays.txt"]["classification"] == "cui"
    assert data_controls.holds_local_only(new) is True


def test_a_reader_does_not_get_a_held_source_by_cloning(env, private_client, monkeypatch):  # noqa: F811
    """A source held for review answers 404 to a reader, and a bundle leaves it out.
    Clone needs only read access and copied every source's file, the held one too:
    it was indexed afresh as clear, in a collection the reader owns."""
    from api import deps
    from services.sharing_service import sharing_service

    monkeypatch.setattr(deps, "_initialized", True)
    bob = {"x-test-user": "bob@example.com"}
    col = collection_service.create_collection(name="Handbooks", embedding_model="fake-embed",
                                               owner_id="alice@example.com")
    cid = col["id"]
    indexer = indexer_manager.get_indexer(cid)
    ids = {}
    for name, text in (("holidays.txt", HOLIDAYS), ("expenses.txt", EXPENSES)):
        path = collection_service.get_documents_path(cid) / name
        path.write_text(text, encoding="utf-8")
        ids[name] = indexer.index_document(path, name, collection_id=cid).document_id
    indexer.save_index()
    _store(cid).set_document_governance(ids["expenses.txt"], policy_status="quarantined",
                                        policy_flags={"reason": "admin hold"})
    share = sharing_service.create_share(cid, "alice@example.com", permission="read")
    sharing_service.accept_share(share["share_id"], "bob@example.com")

    held = f"/documents/{ids['expenses.txt']}/pdf"
    assert private_client.get(f"/documents/{ids['holidays.txt']}/pdf", params={"collection_id": cid},
                              headers=bob).status_code == 200
    assert private_client.get(held, params={"collection_id": cid}, headers=bob).status_code == 404

    made = private_client.post(f"/api/collections/{cid}/clone", json={}, headers=bob)
    assert made.status_code == 201, made.text
    assert _wait(made.json()["job_id"], timeout=60)["status"] == "completed"
    copy = made.json()["id"]

    served = private_client.get(held, params={"collection_id": copy}, headers=bob)
    assert served.status_code == 404, "the reader opened the held source in their copy"
    assert b"Expenses are reimbursed" not in served.content
    row = _by_name(copy).get("expenses.txt")
    assert row is None or row["policy_status"] == "quarantined"


def test_clone_keeps_what_was_decided_about_each_source(env):  # noqa: F811
    """A source's own sensitivity label and its public address are decisions about the source."""
    cid, (holidays, _) = _source_collection(env)
    _store(cid).set_document_governance(holidays, sensitivity="restricted")
    _store(cid).set_document_public_url(holidays, "https://example.org/holidays.txt")

    copy = _by_name(_clone(cid))["holidays.txt"]

    assert copy["sensitivity"] == "restricted"
    assert copy["public_url"] == "https://example.org/holidays.txt"


def test_clone_keeps_a_pasted_note_a_note_and_a_link_a_link(env):  # noqa: F811
    cid, (holidays, expenses) = _source_collection(env)
    _store(cid).update_document_source(holidays, None, "text")
    _store(cid).update_document_source(expenses, "https://example.org/expenses", "url")

    copies = _by_name(_clone(cid))

    assert copies["holidays.txt"]["source_type"] == "text"
    assert (copies["expenses.txt"]["source_type"], copies["expenses.txt"]["source_path"]) == (
        "url", "https://example.org/expenses")


def test_clone_keeps_the_static_export_settings_answers_and_coverage_questions(env):  # noqa: F811
    """An import of the same collection keeps all three; a clone starts with none."""
    from services.static_export import address_settings, answers, save_addresses

    cid, (holidays, _) = _source_collection(env)
    save_addresses(cid, files_base_url="https://files.example.org/", site_url="https://site.example.org/")
    answers.add_answer(cid, "How many days?", "Staff accrue 25 days [Source 1].",
                       [_first_chunk(cid, holidays)], actor="alice")
    _store(cid).add_coverage_question("Holiday question", [{"document_id": holidays, "filename": "holidays.txt"}])

    new = _clone(cid)

    assert address_settings(new) == address_settings(cid)
    assert [a["question"] for a in answers._load(new)] == ["How many days?"]
    assert [q["question"] for q in _store(new).list_coverage_questions()] == ["Holiday question"]


# ── What leaves in a bundle ──────────────────────────────────────────────────


def test_export_leaves_out_an_answer_written_from_a_held_source(env):  # noqa: F811
    """"Quarantined documents never leave ... and so is what was derived from them."""
    from services.static_export import answers

    cid, (holidays, expenses) = _source_collection(env)
    answers.add_answer(cid, "When are expenses paid?", "Withheld-answer-text: within thirty days [Source 1].",
                       [_first_chunk(cid, expenses)], actor="alice")
    answers.add_answer(cid, "How many days?", "Staff accrue 25 days [Source 1].",
                       [_first_chunk(cid, holidays)], actor="alice")
    _store(cid).set_document_governance(expenses, policy_status="quarantined")

    path, _ = cb.export_collection(cid)
    with zipfile.ZipFile(path) as zf:
        raw = zf.read("manifest.json").decode("utf-8")
        manifest = json.loads(raw)

    assert manifest["contents"]["quarantined_excluded"] == 1
    assert "Withheld-answer-text" not in raw
    assert [a["question"] for a in manifest["collection"]["static_answers"]] == ["How many days?"]


def test_export_and_import_keep_the_names_agents_see(env):  # noqa: F811
    cid, _ = _source_collection(env)
    app_db.update_collection(cid, mcp_display_name="Staff handbook", mcp_display_description="HR policies")

    path, _ = cb.export_collection(cid)
    result = cb.import_collection(path, owner_id="default")
    _wait(result["job_id"])

    row = app_db.get_collection(result["id"])
    assert (row["mcp_display_name"], row["mcp_display_description"]) == ("Staff handbook", "HR policies")


def test_export_is_refused_or_whole_while_the_collection_is_re_indexed(env, monkeypatch):  # noqa: F811
    """A full re-index empties the index and puts sources back one by one; adding and
    removing sources is refused meanwhile, an export was not and came out with part of them."""
    from tests.test_data_lifecycle_hardening import _full_reindex, _policies

    cid, ids = _policies(4)
    seen = []
    real = SignedEmbedder.embed_texts

    def export_in_the_middle(self, texts, progress_callback=None):
        if not seen:
            seen.append("started")
            try:
                path, _ = cb.export_collection(cid)
            except cb.BundleError as e:
                seen.append(e)
            else:
                with zipfile.ZipFile(path) as zf:
                    seen.append(json.loads(zf.read("manifest.json"))["contents"]["documents"])
        return real(self, texts, progress_callback=progress_callback)

    monkeypatch.setattr(SignedEmbedder, "embed_texts", export_in_the_middle)
    assert _full_reindex(cid, monkeypatch)["status"] == "completed"

    outcome = seen[1]
    assert isinstance(outcome, cb.BundleError) or outcome == len(ids), (
        f"an export taken during the re-index holds {outcome} of {len(ids)} sources and says nothing")


# ── What a bundle looks like before and after it is imported ─────────────────


def test_the_import_preview_says_what_the_bundle_is_marked(env):  # noqa: F811
    """The person importing is told the model and the counts, but not that it is CUI."""
    cid, _ = _source_collection(env)
    app_db.update_collection(cid, classification="cui", sensitivity="confidential")
    path, _ = cb.export_collection(cid)

    summary = cb.inspect_bundle(path)

    assert summary.get("classification") == "cui"
    assert summary.get("sensitivity") == "confidential"


def test_a_source_named_with_a_colon_on_linux_does_not_make_the_bundle_unreadable(env):  # noqa: F811
    """On a Linux server "Minutes 10:30.txt" is an ordinary stored name (safe_names),
    export writes it into the zip as it is, and every importer then refuses the whole bundle."""
    name = "Minutes 10:30.txt"
    assert safe_upload_name(name, windows=False) == name
    cid, (holidays, _) = _source_collection(env)
    path, _ = cb.export_collection(cid, include_sources=True)

    # The bundle that export builds on Linux for a source of that name.
    out = env / "linux.clio.zip"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            target = info.filename
            if target == f"sources/{holidays}/holidays.txt":
                target = f"sources/{holidays}/{name}"
            dst.writestr(target, src.read(info))
    renamed = _rewrite_bundle(out, env / "linux-renamed.clio.zip", lambda conn: (
        conn.execute("UPDATE documents SET filename = ? WHERE document_id = ?", (name, holidays)),
        conn.execute("UPDATE chunks SET filename = ? WHERE document_id = ?", (name, holidays))))

    assert cb.inspect_bundle(renamed)["documents"] == 2


def _same_name_collection(env):
    """Two files called README.txt indexed where they are, in two folders."""
    col = collection_service.create_collection(name="Two folders", embedding_model="fake-embed")
    cid = col["id"]
    indexer = indexer_manager.get_indexer(cid)
    ids = {}
    for folder, text in (("alpha", HOLIDAYS), ("beta", EXPENSES)):
        path = env / "outside" / folder / "README.txt"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        ids[folder] = indexer.index_document(path, "README.txt", collection_id=cid).document_id
        _store(cid).update_document_source(ids[folder], str(path), "local_reference")
    indexer.save_index()
    return cid, ids


def test_two_sources_with_one_name_do_not_share_a_file_after_import(env):  # noqa: F811
    """Each arrives as an upload called README.txt, so both rows point at the one file
    that was unpacked: opening the second shows the first, deleting it deletes the first's."""
    cid, ids = _same_name_collection(env)
    path, _ = cb.export_collection(cid, include_sources=True)
    with zipfile.ZipFile(path) as zf:
        assert {f"sources/{ids['alpha']}/README.txt", f"sources/{ids['beta']}/README.txt"} <= set(zf.namelist())

    result = cb.import_collection(path, owner_id="default")
    _wait(result["job_id"])
    new = result["id"]
    documents_dir = collection_service.get_documents_path(new)
    rows = _rows(new)

    files = {}
    for folder, document_id in ids.items():
        file = governance.document_file(documents_dir, rows[document_id])
        files[folder] = file
        if file.is_file():
            assert hashlib.sha256(file.read_bytes()).hexdigest()[:16] == document_id, (
                f"the source from {folder}/ opens another source's file")
    assert files["alpha"] != files["beta"]


def test_deleting_one_imported_source_leaves_its_namesakes_file(env):  # noqa: F811
    cid, ids = _same_name_collection(env)
    path, _ = cb.export_collection(cid, include_sources=True)
    result = cb.import_collection(path, owner_id="default")
    _wait(result["job_id"])
    new = result["id"]
    documents_dir = collection_service.get_documents_path(new)
    kept = [p for p in documents_dir.iterdir() if p.is_file()]
    owner = next(i for i in ids.values() if hashlib.sha256(kept[0].read_bytes()).hexdigest()[:16] == i)
    other = next(i for i in ids.values() if i != owner)

    governance.remove_document(new, other, actor="ada")

    assert owner in _rows(new)
    assert kept[0].is_file(), "deleting one README.txt removed the file of the other"


@pytest.mark.skipif(os.name != "nt", reason="needs a filesystem that ignores case, as a Windows server has")
def test_names_that_differ_only_in_case_do_not_overwrite_each_other(env):  # noqa: F811
    """A bundle from Linux, imported on Windows: Report.txt was replaced by report.txt's bytes."""
    cid, (holidays, expenses) = _source_collection(env)
    path, _ = cb.export_collection(cid, include_sources=True)
    out = env / "case.clio.zip"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            target = (info.filename.replace("holidays.txt", "Report.txt").replace("expenses.txt", "report.txt"))
            dst.writestr(target, src.read(info))

    def rename(conn):
        for document_id, name in ((holidays, "Report.txt"), (expenses, "report.txt")):
            conn.execute("UPDATE documents SET filename = ? WHERE document_id = ?", (name, document_id))
            conn.execute("UPDATE chunks SET filename = ? WHERE document_id = ?", (name, document_id))

    result = cb.import_collection(_rewrite_bundle(out, env / "case-renamed.clio.zip", rename), owner_id="default")
    _wait(result["job_id"])
    documents_dir = collection_service.get_documents_path(result["id"])

    for document_id, row in _rows(result["id"]).items():
        file = governance.document_file(documents_dir, row)
        if file.is_file():
            assert hashlib.sha256(file.read_bytes()).hexdigest()[:16] == document_id, (
                f"{row['filename']} holds another source's bytes")


# ── What is left behind ──────────────────────────────────────────────────────


def test_a_previewed_bundle_nobody_imports_is_removed_by_the_regular_sweep(env):  # noqa: F811
    """It was only removed when someone previewed another bundle; bundles run to gigabytes."""
    from services import retention

    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)
    upload_id, _ = cb.stage_bundle(path)
    staged = cb.staged_path(upload_id)
    os.utime(staged, (0, 0))  # a day old, and more

    retention._sweep()

    assert not staged.exists()


def test_deleting_a_collection_removes_its_answers_and_addresses(env):  # noqa: F811
    from services.static_export import address_settings, answers, save_addresses

    cid, (holidays, _) = _source_collection(env)
    save_addresses(cid, files_base_url="https://files.example.org/")
    answers.add_answer(cid, "How many days?", "Staff accrue 25 days [Source 1].",
                       [_first_chunk(cid, holidays)], actor="alice")

    indexer_manager.close_indexer(cid)
    assert collection_service.delete_collection(cid)

    assert answers._load(cid) == []
    assert address_settings(cid)["files_base_url"] is None


def test_an_import_that_fails_leaves_none_of_the_bundles_answers_behind(env, monkeypatch):  # noqa: F811
    from services.static_export import answers
    from services.upload_service import upload_service

    cid, (holidays, _) = _source_collection(env)
    answers.add_answer(cid, "How many days?", "Staff accrue 25 days [Source 1].",
                       [_first_chunk(cid, holidays)], actor="alice")
    path, _ = cb.export_collection(cid)

    def full(*a, **k):
        raise RuntimeError("the job queue is full")

    monkeypatch.setattr(upload_service, "submit_job", full)
    with pytest.raises(RuntimeError):
        cb.import_collection(path, owner_id="default")

    with sqlite3.connect(app_db.db_path) as conn:
        keys = [r[0] for r in conn.execute("SELECT key FROM config WHERE key LIKE 'static_export_answers:%'")]
    assert keys == [f"static_export_answers:{cid}"]


def test_a_crashed_export_or_import_leaves_nothing_in_the_work_folder_after_a_restart(env):  # noqa: F811
    """data/tmp holds the snapshot, the zip and the unpacked bundle while one is made
    or read. A server stopped in the middle left them there for good."""
    from services.upload_service import upload_service

    work = cb._work_dir()
    leftovers = [work / ("export-" + "a" * 32), work / ("import-" + "b" * 32)]
    for folder in leftovers:
        folder.mkdir()
        (folder / "metadata.db").write_bytes(b"x" * 1024)
    leftovers += [work / ("export-" + "c" * 32 + ".zip"), work / ("import-" + "d" * 32 + ".zip")]
    for file in leftovers[2:]:
        file.write_bytes(b"x" * 1024)
    for path in leftovers:
        os.utime(path, (0, 0))

    upload_service.recover_orphaned_jobs()  # what a start does

    assert [p.name for p in leftovers if p.exists()] == []


def test_an_import_refused_because_the_queue_is_full_keeps_the_upload_for_another_try(env, monkeypatch):  # noqa: F811
    """"Wait for the queue to drain before adding more", it says, and then the
    previewed bundle is gone: the second try answers "That upload expired"."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import collections as collections_api
    from api import deps
    from services.upload_service import upload_service

    monkeypatch.setattr(deps, "_initialized", True)
    app = FastAPI()
    app.include_router(collections_api.router)
    client = TestClient(app, raise_server_exceptions=False)
    cid, _ = _source_collection(env)
    bundle = client.get(f"/api/collections/{cid}/export").content
    upload_id = client.post("/api/collections/import/preview",
                            files={"file": ("h.clio.zip", bundle, "application/zip")}).json()["upload_id"]

    def full(*a, **k):
        raise RuntimeError("100 indexing jobs are already waiting to run. Wait for the queue to drain "
                           "before adding more.")

    with monkeypatch.context() as busy:
        busy.setattr(upload_service, "submit_job", full)
        assert client.post("/api/collections/import", data={"upload_id": upload_id}).status_code == 409

    again = client.post("/api/collections/import", data={"upload_id": upload_id})
    assert again.status_code == 201, again.text
    _wait(again.json()["job_id"])


# ── An import whose job does not run ─────────────────────────────────────────
#
# import_collection creates the collection and its document rows at once; the
# job it queues is what builds keyword search and the vectors. While another
# collection is being indexed that job waits its turn.


def _import_that_waits_its_turn(env, monkeypatch):
    from services.upload_service import upload_service

    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)
    with monkeypatch.context() as busy:
        busy.setattr(upload_service, "_dispatch", lambda: None)  # every slot is taken
        result = cb.import_collection(path, owner_id="default")
    assert app_db.get_upload_job(result["job_id"])["status"] == "pending"
    return result


def _keyword_hits(collection_id):
    from models.schemas import SearchMode

    indexer = indexer_manager.get_indexer(collection_id)
    return indexer.search("holiday", top_k=3, mode=SearchMode.KEYWORD)["results"]


def test_cancelling_an_import_before_it_starts_leaves_no_collection_that_cannot_be_searched(env, monkeypatch):  # noqa: F811
    """"Cancelled before it started", and yet the collection is in the list with
    every source in it and a keyword index nothing will ever build."""
    from services.upload_service import upload_service

    result = _import_that_waits_its_turn(env, monkeypatch)

    assert upload_service.cancel_job(result["job_id"]) == "cancelled"

    assert app_db.get_collection(result["id"]) is None or _keyword_hits(result["id"]), (
        "the cancelled import left a collection that lists its sources and finds none of their words")


def test_an_import_interrupted_by_a_restart_is_finished_or_can_be_run_again(env, monkeypatch):  # noqa: F811
    """The job is marked "Interrupted ... run it again to do the rest", but an import
    keeps nothing to run again from, so keyword search stays empty for good."""
    from services.upload_service import upload_service

    result = _import_that_waits_its_turn(env, monkeypatch)
    with upload_service._lock:  # the restart: a new process has no queue and no open index
        upload_service._queue.clear()
    indexer_manager.close_indexer(result["id"])

    upload_service.recover_orphaned_jobs()

    job = app_db.get_upload_job(result["job_id"])
    if job["status"] in ("pending", "processing"):
        job = _wait(result["job_id"])
    assert job["status"] == "completed" or job.get("rerun_spec"), job["error"]
    assert _keyword_hits(result["id"])


def test_import_leaves_out_an_answer_written_from_a_blocklisted_source(env):  # noqa: F811
    from services.static_export import answers

    cid, (_, expenses) = _source_collection(env)
    answers.add_answer(cid, "When are expenses paid?", "Withheld-answer-text: within thirty days [Source 1].",
                       [_first_chunk(cid, expenses)], actor="alice")
    path, _ = cb.export_collection(cid)
    with zipfile.ZipFile(path) as zf:
        entries = json.loads(zf.read("manifest.json"))["documents"]
    app_db.add_blocked_hash(next(d["content_hash"] for d in entries if d["document_id"] == expenses),
                            "admin", "test", "expenses.txt")

    result = cb.import_collection(path, owner_id="default")
    _wait(result["job_id"])

    assert result["documents_blocked"] == 1
    assert answers._load(result["id"]) == []
