"""What the phase 6 review found in repeat runs and recovery (FIXTURE evidence).

Each test is a sequence an independent reviewer showed going wrong, written
here before the fix. One of them (the proof search) was then seen to go wrong
against real Clio code as well; the evidence report says which.
"""

from __future__ import annotations

import os

import pytest

from conftest import KEY, write_config
from test_ra_repeat import EDITED, OTHER, _by_source
from test_ra_run import DOC, _put, _run, _summary


def _state(result, source_id="local:policy.md"):
    return _by_source(_summary(result))[source_id]


def _uploads(clio):
    return [(u["filename"], u["data"]) for u in clio.uploads]


# ── a changed file after an unproven version ─────────────────────────────────


def test_an_edited_file_is_sent_although_its_last_version_could_not_be_read_back(tmp_path, clio):
    path = _put(tmp_path, "policy.md", DOC)
    clio.behaviour[""] = "no_text"                       # indexed, and no text comes back for it
    _, first = _run(tmp_path, clio)
    assert _state(first)["state"] == "not_retrievable"

    clio.behaviour[""] = "index"
    path.write_bytes(EDITED)
    _, second = _run(tmp_path, clio)

    assert [data for _, data in _uploads(clio)] == [DOC, EDITED]
    assert second.status == "succeeded" and _state(second)["state"] == "verified"


def test_a_document_that_opens_with_common_words_is_still_proven_by_its_rarer_ones():
    from clio_research.verify import pick_probe

    probe = pick_probe([{"text": "What was the most that you can have?\n\nVisitors may bring two guests "
                                 "to the canteen on Fridays."}])

    assert probe.split() == ["Visitors", "guests", "canteen", "Fridays"]
    assert pick_probe([{"text": "a b c"}]) is None and pick_probe([]) is None


# ── a job whose end could not be read ────────────────────────────────────────


@pytest.mark.parametrize("ending, behaviour, settled", [
    ("/jobs/1", "job_failed", "job_failed"),             # the poll itself is refused in passing
    ("/documents", "absent", "absent_after_index"),    # the listing read after the job ended is
])
def test_a_passing_refusal_while_a_job_is_followed_does_not_lose_the_job(tmp_path, clio, ending, behaviour, settled):
    _put(tmp_path, "policy.md", DOC)
    clio.behaviour[""] = behaviour
    clio.fail_next("GET", ending, 503, "unavailable", times=4)
    limits = "job_deadline_seconds = 0.05\nread_attempts = 2"

    _, first = _run(tmp_path, clio, limits=limits)

    held = _state(first)
    assert held["job_id"] == 1 and held["state"] in ("submitted", "ingest_timeout"), held
    assert first.status == "incomplete"                  # not "a person has to look": the job can still be asked
    clio.injected.clear()
    _, second = _run(tmp_path, clio, limits=limits)
    assert _state(second)["state"] == settled            # what the job itself says, once it can be read
    assert len(clio.uploads) == 1


def test_a_job_that_no_longer_exists_is_still_left_for_a_person(tmp_path, clio):
    _put(tmp_path, "policy.md", DOC)
    clio.behaviour[""] = "absent"
    clio.fail_next("GET", "/jobs/1", 404, "not_found", times=50)

    _, first = _run(tmp_path, clio, limits="reconcile_window_seconds = 0.05")
    _, second = _run(tmp_path, clio, limits="reconcile_window_seconds = 0.05")

    assert first.status == "needs_reconciliation" and _state(first)["state"] == "unknown"
    assert second.status == "needs_reconciliation" and _state(second)["state"] == "needs_reconciliation"
    assert _state(second)["detail"]["why"] == "job_no_longer_answers" and len(clio.uploads) == 1


# ── the same bytes at two paths ──────────────────────────────────────────────


def test_a_copy_is_not_uploaded_when_the_file_it_copies_is_carried_from_an_earlier_run(tmp_path, clio):
    _put(tmp_path, "a.md", DOC)
    _put(tmp_path, "b.md", DOC)
    clio.fail_next("GET", "/text", 503, "unavailable", times=50)   # a's proof cannot be read in run 1
    _, first = _run(tmp_path, clio, limits="read_attempts = 2")
    assert _state(first, "local:b.md")["state"] == "duplicate_of"

    clio.injected.clear()
    _, second = _run(tmp_path, clio)

    assert [name for name, _ in _uploads(clio)] == [_state(second, "local:a.md")["upload_name"]]
    assert _state(second, "local:a.md")["state"] == "verified"
    assert _state(second, "local:b.md")["state"] == "duplicate_of" and second.status == "succeeded"


# ── things an operator did ───────────────────────────────────────────────────


def test_a_request_to_send_again_survives_an_upload_clio_did_not_take(tmp_path, clio):
    from clio_research import stages

    _put(tmp_path, "policy.md", DOC)
    config, _ = _run(tmp_path, clio)
    clio.documents.clear()
    clio.corpus += 1                                     # someone removed the document in Clio
    assert _state(_run(tmp_path, clio)[1])["state"] == "drifted"
    stages.resubmit(config, "local:policy.md")
    clio.fail_next("POST", "/documents", 409, "conflict")          # the queue is full just then

    _, refused = _run(tmp_path, clio)
    _, after = _run(tmp_path, clio)

    assert _state(refused)["state"] == "not_submitted"
    assert _state(after)["state"] == "verified" and len(clio.uploads) == 2


def test_a_resend_cannot_be_asked_for_between_the_stages_of_a_run_under_way(tmp_path, clio):
    from clio_research import orchestrate, stages
    from clio_research.config import load_config

    _put(tmp_path, "policy.md", DOC)
    path = write_config(tmp_path, clio.base_url)
    env = {"CLIO_RESEARCH_APP_KEY": KEY}
    for name in ("preflight", "snapshot_inputs", "ingest_and_wait"):
        orchestrate.run_stage(path, "t/1", name, env=env)

    with pytest.raises(stages.RunInProgress):
        stages.resubmit(load_config(path), "local:policy.md")

    assert orchestrate.run_stage(path, "t/1", "verify_retrieval", env=env).verdict == orchestrate.PROCEED
    orchestrate.run_stage(path, "t/1", "draft_briefing", env=env)
    assert orchestrate.summarise(path, "t/1").status == "succeeded" and len(clio.uploads) == 1
    # Once the run is closed, a person may ask.
    assert stages.resubmit(load_config(path), "local:policy.md")["resubmit"] is True


def test_a_run_stopped_by_hand_is_not_recorded_as_a_success(tmp_path, clio, monkeypatch):
    from clio_research import retrieval, stages
    from clio_research.config import load_config

    _put(tmp_path, "policy.md", DOC)

    def stopped_by_hand(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(retrieval, "write_report", stopped_by_hand)     # Ctrl-C after every source was proven
    config = load_config(write_config(tmp_path, clio.base_url))

    result = stages.run(config, KEY)

    assert _state(result)["state"] == "verified"
    assert result.status == "incomplete" and _summary(result)["status"] == "incomplete"
    assert stages.status(config)["runs"][0]["status"] == "incomplete"


# ── input that went missing ──────────────────────────────────────────────────


def test_a_folder_that_cannot_be_listed_fails_the_snapshot(tmp_path, clio, monkeypatch):
    _put(tmp_path, "a.md", DOC)
    _put(tmp_path, "team/b.md", OTHER)
    _run(tmp_path, clio)
    real = os.scandir

    def scandir(path="."):
        if str(path).replace("\\", "/").endswith("/sources/team"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    uploads = len(clio.uploads)

    _, result = _run(tmp_path, clio)

    snapshot = _summary(result)["stages"][1]
    assert result.status == "failed" and snapshot["stage"] == "snapshot_inputs" and snapshot["status"] == "failed"
    assert "could not be listed" in snapshot["detail"]["message"] and len(clio.uploads) == uploads


def test_a_file_taken_away_before_it_was_proven_is_still_reported(tmp_path, clio):
    path = _put(tmp_path, "policy.md", DOC)
    _put(tmp_path, "expenses.md", OTHER)
    clio.behaviour["policy"] = "never_finish"
    _, first = _run(tmp_path, clio, limits="job_deadline_seconds = 0.05")
    assert _state(first)["state"] == "ingest_timeout"
    job_id = _state(first)["job_id"]

    path.unlink()
    clio.finish_all_jobs()
    _, second = _run(tmp_path, clio)

    gone = _summary(second)["missing_from_input"]
    assert [(m["source_id"], m["unfinished"]["state"], m["unfinished"]["job_id"]) for m in gone] == [
        ("local:policy.md", "ingest_timeout", job_id)]


def test_two_names_that_are_one_name_once_normalised_are_refused_by_name(tmp_path, clio):
    _put(tmp_path, "café.md", DOC)
    try:
        _put(tmp_path, "café.md", OTHER)
    except OSError:
        pytest.skip("this file system cannot hold both names")
    if len(list((tmp_path / "sources").iterdir())) != 2:
        pytest.skip("this file system treats the two names as one")

    _, result = _run(tmp_path, clio)

    snapshot = _summary(result)["stages"][1]
    assert result.status == "failed" and "same name" in snapshot["detail"]["message"]
    assert clio.uploads == []


# ── a document that turns up later ───────────────────────────────────────────


def test_a_document_held_back_and_later_released_is_noticed(tmp_path, clio):
    _put(tmp_path, "policy.md", DOC)
    clio.behaviour[""] = "absent"                        # the job completes and nothing is listed
    _, first = _run(tmp_path, clio)
    assert _state(first)["state"] == "absent_after_index"

    clio.seed(_state(first)["upload_name"], DOC)         # released: listed now, under the id its bytes give
    clio.corpus += 1
    clio.behaviour[""] = "index"
    _, second = _run(tmp_path, clio)

    assert _state(second)["state"] == "verified" and second.status == "succeeded"
    assert len(clio.uploads) == 1


# ── a stage run a second time ────────────────────────────────────────────────


def test_a_stage_killed_on_its_second_pass_does_not_leave_its_first_pass_on_record(tmp_path, clio, monkeypatch):
    from clio_research import orchestrate, stages

    _put(tmp_path, "policy.md", DOC)
    path = write_config(tmp_path, clio.base_url)
    env = {"CLIO_RESEARCH_APP_KEY": KEY}
    for name in stages.STAGE_NAMES:
        orchestrate.run_stage(path, "t/1", name, env=env)
    assert orchestrate.summarise(path, "t/1").status == "succeeded"

    class Killed(BaseException):
        pass

    def killed(_ctx):
        raise Killed

    monkeypatch.setattr(stages, "STAGES", tuple((n, killed if n == "verify_retrieval" else f)
                                                for n, f in stages.STAGES))
    with pytest.raises(Killed):
        orchestrate.run_stage(path, "t/1", "verify_retrieval", env=env)

    outcome = orchestrate.summarise(path, "t/1")
    assert outcome.verdict == orchestrate.FAIL and outcome.status == "incomplete"
