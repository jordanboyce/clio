"""What a run says when a source does not make it (FIXTURE evidence).

The rule under test throughout: a source that is not verified is named with
the evidence there is, and the run is never called a success.
"""

from __future__ import annotations

import json

from conftest import KEY, write_config
from test_ra_run import DOC, _put, _run, _summary


def _by_source(summary):
    return {s["source_id"]: s for s in summary["sources"]}


def test_a_job_that_ends_failed_is_not_a_refresh(tmp_path, clio):
    _put(tmp_path)
    clio.behaviour[""] = "job_failed"
    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete" and result.exit_code == 3
    source = _summary(result)["sources"][0]
    assert source["state"] == "job_failed"
    assert source["job_id"] == 1
    assert source["detail"]["job_status"] == "failed"
    assert "Interrupted" in source["detail"]["job_error"]
    assert clio.count("POST", "/documents") == 1          # not uploaded again


def test_one_failed_file_does_not_hide_behind_the_ones_that_worked(tmp_path, clio):
    _put(tmp_path, "good.md")
    _put(tmp_path, "damaged.md", b"not really markdown, says the fixture")
    clio.behaviour["damaged"] = "fail_file"
    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete"
    summary = _summary(result)
    sources = _by_source(summary)
    assert sources["local:good.md"]["state"] == "verified"
    failed = sources["local:damaged.md"]
    assert failed["state"] == "failed"
    assert failed["detail"]["reason"].startswith("The file could not be read")
    assert failed["detail"]["fix"].startswith("Open it")
    assert summary["counts"] == {"verified": 1, "failed": 1}
    # The raw error can name a server path or a library's internals: it is not kept.
    assert "PdfReadError" not in json.dumps(summary)


def test_a_completed_job_with_no_document_is_reported_as_absent_not_as_success(tmp_path, clio):
    _put(tmp_path, "blank.txt", b"   \n\n   \n")
    clio.behaviour[""] = "absent"
    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete"
    source = _summary(result)["sources"][0]
    assert source["state"] == "absent_after_index"
    assert source["document_id"] is None
    assert clio.search_bodies == []                       # nothing to verify, so nothing searched


def test_an_empty_file_is_never_uploaded_and_still_counts_against_the_run(tmp_path, clio):
    _put(tmp_path, "empty.txt", b"")
    _put(tmp_path, "real.md")
    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete"
    sources = _by_source(_summary(result))
    assert sources["local:empty.txt"]["state"] == "empty_local"
    assert sources["local:real.md"]["state"] == "verified"
    assert [u["filename"] for u in clio.uploads] == [sources["local:real.md"]["upload_name"]]


def test_a_job_that_outlasts_the_deadline_keeps_its_id_and_is_not_resubmitted(tmp_path, clio):
    _put(tmp_path, "a-slow.md")
    _put(tmp_path, "b-later.md", b"a second source that must wait its turn")
    clio.behaviour["a-slow"] = "never_finish"
    _, result = _run(tmp_path, clio, limits="job_deadline_seconds = 0.2")

    assert result.status == "incomplete"
    summary = _summary(result)
    sources = _by_source(summary)
    slow = sources["local:a-slow.md"]
    assert slow["state"] == "ingest_timeout" and slow["job_id"] == 1
    # Clio runs one job a collection at a time: nothing is queued behind a job that may never end.
    assert sources["local:b-later.md"]["state"] == "snapshotted"
    assert clio.count("POST", "/documents") == 1
    stage = {s["stage"]: s for s in summary["stages"]}["ingest_and_wait"]
    assert stage["status"] == "stopped"


def test_a_file_clio_refuses_at_the_door_is_reported_and_the_rest_carry_on(tmp_path, clio):
    _put(tmp_path, "a-refused.md", b"the fixture refuses this one")
    _put(tmp_path, "b-fine.md")
    clio.behaviour["a-refused"] = "refuse"
    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete"
    sources = _by_source(_summary(result))
    refused = sources["local:a-refused.md"]
    assert refused["state"] == "refused"
    assert refused["detail"]["code"] == "no_acceptable_files" and refused["detail"]["status"] == 400
    assert refused["job_id"] is None
    assert sources["local:b-fine.md"]["state"] == "verified"


def test_a_listed_document_with_another_id_is_not_taken_for_the_new_version(tmp_path, clio):
    _put(tmp_path)
    clio.behaviour[""] = "wrong_id"
    _, result = _run(tmp_path, clio)

    # A person has to look: sending it again could not be shown to be harmless.
    assert result.status == "needs_reconciliation" and result.exit_code == 4
    source = _summary(result)["sources"][0]
    assert source["state"] == "version_unconfirmed"
    assert source["document_id"] == "0" * 16
    assert len(source["detail"]["expected_document_id"]) == 16


def test_text_that_cannot_be_found_by_search_is_not_verified(tmp_path, clio):
    _put(tmp_path)
    clio.behaviour[""] = "not_searchable"
    _, result = _run(tmp_path, clio)

    assert result.status == "incomplete"
    source = _summary(result)["sources"][0]
    assert source["state"] == "not_retrievable" and source["detail"]["why"] == "no_search_result"


def test_a_document_with_no_extracted_text_is_not_verified(tmp_path, clio):
    _put(tmp_path)
    clio.behaviour[""] = "no_text"
    _, result = _run(tmp_path, clio)

    source = _summary(result)["sources"][0]
    assert source["state"] == "not_retrievable" and source["detail"]["why"] == "no_text"
    assert clio.search_bodies == []                       # never searched with an empty probe


def test_the_summary_has_the_documented_shape(tmp_path, clio):
    _put(tmp_path, "good.md")
    _put(tmp_path, "damaged.md", b"fixture says no")
    clio.behaviour["damaged"] = "fail_file"
    _, result = _run(tmp_path, clio)
    summary = _summary(result)

    expected = {
        "schema_version": int, "run_id": str, "status": str, "collection_id": str, "clio_host": str,
        "snapshot_id": str, "started_at": str, "finished_at": str, "counts": dict, "stages": list,
        "sources": list, "missing_from_input": list, "limitations": list,
        "retrieval": dict, "briefing": dict, "stages_not_reported": list,
    }
    assert set(summary) == set(expected)
    for key, kind in expected.items():
        assert isinstance(summary[key], kind), key
    assert summary["schema_version"] == 4
    assert summary["status"] in {"succeeded", "no_change", "incomplete", "needs_reconciliation", "failed"}
    assert summary["retrieval"]["status"] == "none" and summary["retrieval"]["path"].endswith("retrieval.json")
    assert summary["briefing"] == {"status": "disabled"}
    for stage in summary["stages"]:
        assert set(stage) == {"stage", "status", "detail", "finished_at"}
        assert stage["status"] in {"ok", "skipped", "stopped", "failed", "cancelled"}
    for source in summary["sources"]:
        assert set(source) == {"source_id", "upload_name", "size", "content_sha256", "state",
                               "job_id", "document_id", "detail"}
        assert isinstance(source["detail"], dict)
    assert sum(summary["counts"].values()) == len(summary["sources"])
