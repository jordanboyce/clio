"""Stopping part-way and starting again (FIXTURE evidence).

Each test stops a run at a chosen point, the way a killed process would, and
checks that the next run finishes the work without sending anything twice.
"""

from __future__ import annotations

import hashlib

import pytest

from conftest import KEY, write_config
from test_ra_repeat import EDITED, OTHER, _by_source, _record, _resubmit
from test_ra_run import DOC, _put, _run, _summary


class Killed(BaseException):
    """Stands in for the process dying: nothing catches it, so nothing tidies up."""


def _run_killed_when(tmp_path, clio, monkeypatch, *, after_upload_answer: bool):
    """Run until the chosen point, then die. Returns the config."""
    from clio_research import stages
    from clio_research.client import ClioClient
    from clio_research.config import load_config

    config = load_config(write_config(tmp_path, clio.base_url))
    if after_upload_answer:
        # Dies while waiting for the job: the job id is already saved.
        def sleep(_seconds):
            raise Killed()

        with pytest.raises(Killed):
            stages.run(config, KEY, sleep=sleep)
    else:
        # Dies after Clio accepted the upload and before the answer was saved.
        real = ClioClient.upload

        def upload_then_die(self, *args, **kwargs):
            real(self, *args, **kwargs)
            raise Killed()

        monkeypatch.setattr(ClioClient, "upload", upload_then_die)
        with pytest.raises(Killed):
            stages.run(config, KEY)
        monkeypatch.setattr(ClioClient, "upload", real)
    return config


def test_a_run_killed_while_waiting_is_picked_up_by_its_job_id(tmp_path, clio, monkeypatch):
    _put(tmp_path)
    clio.pending_polls = 3
    _run_killed_when(tmp_path, clio, monkeypatch, after_upload_answer=True)
    assert clio.count("POST", "/documents") == 1

    _, second = _run(tmp_path, clio)

    assert second.status == "succeeded"
    assert clio.count("POST", "/documents") == 1          # resumed, not uploaded again
    source = _summary(second)["sources"][0]
    assert source["state"] == "verified" and source["job_id"] == 1
    assert "resumed_from_run" in source["detail"]


def test_the_run_that_was_killed_is_closed_as_interrupted(tmp_path, clio, monkeypatch):
    from clio_research.ledger import Ledger

    _put(tmp_path)
    clio.pending_polls = 3
    config = _run_killed_when(tmp_path, clio, monkeypatch, after_upload_answer=True)
    _, second = _run(tmp_path, clio)

    ledger = Ledger(config.ledger_path)
    try:
        statuses = {run["run_id"]: run["status"] for run in ledger.recent_runs()}
    finally:
        ledger.close()
    assert statuses[second.run_id] == "succeeded"
    assert sorted(statuses.values()) == ["interrupted", "succeeded"]


def test_an_upload_accepted_but_never_recorded_is_found_by_reading_not_by_resending(tmp_path, clio, monkeypatch):
    _put(tmp_path)
    _run_killed_when(tmp_path, clio, monkeypatch, after_upload_answer=False)
    assert clio.count("POST", "/documents") == 1
    clio.finish_all_jobs()                                # Clio indexes it meanwhile

    _, second = _run(tmp_path, clio)

    assert second.status == "succeeded"
    assert clio.count("POST", "/documents") == 1
    source = _summary(second)["sources"][0]
    assert source["state"] == "verified"
    assert source["job_id"] is None                       # the job id was lost for good
    assert source["detail"]["reconciled"] == "found_in_listing"


def test_when_reading_cannot_settle_it_the_run_stops_and_nothing_is_resent(tmp_path, clio, monkeypatch):
    _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    _run_killed_when(tmp_path, clio, monkeypatch, after_upload_answer=False)
    # The job never produces a document (or is still waiting): reading cannot tell.

    for _ in range(2):                                    # and it stays that way however often it is asked
        config, again = _run(tmp_path, clio)
        assert again.status == "needs_reconciliation" and again.exit_code == 4
        sources = _by_source(_summary(again))
        assert sources["local:a.md"]["state"] == "needs_reconciliation"
        # Other sources are not held up: verified the first time round, current after that.
        assert sources["local:b.md"]["state"] in ("verified", "current")
    assert [u["filename"][0] for u in clio.uploads] == ["a", "b"]

    # A person looks in Clio, sees no such job waiting, and says: send it again.
    clio.jobs.clear()
    _resubmit(config, "local:a.md")
    _, final = _run(tmp_path, clio)
    assert final.status == "succeeded"
    assert [u["filename"][0] for u in clio.uploads] == ["a", "b", "a"]


def test_a_job_that_timed_out_is_waited_for_again_next_time(tmp_path, clio):
    _put(tmp_path)
    clio.behaviour[""] = "never_finish"
    _, first = _run(tmp_path, clio, limits="job_deadline_seconds = 0.2")
    assert _summary(first)["sources"][0]["state"] == "ingest_timeout"

    clio.behaviour[""] = "index"
    _, second = _run(tmp_path, clio)

    assert second.status == "succeeded"
    assert clio.count("POST", "/documents") == 1
    assert _summary(second)["sources"][0]["job_id"] == 1


def test_a_job_clio_no_longer_knows_is_settled_from_the_listing(tmp_path, clio, monkeypatch):
    _put(tmp_path)
    clio.pending_polls = 3
    _run_killed_when(tmp_path, clio, monkeypatch, after_upload_answer=True)
    clio.finish_all_jobs()
    clio.jobs.clear()                                     # the job row is gone; the document is there

    _, second = _run(tmp_path, clio)

    assert second.status == "succeeded" and clio.count("POST", "/documents") == 1
    assert _summary(second)["sources"][0]["detail"]["reconciled"] == "found_in_listing"


def test_a_file_edited_while_its_earlier_upload_is_unsettled_waits_for_that_first(tmp_path, clio, monkeypatch):
    path = _put(tmp_path)
    _run_killed_when(tmp_path, clio, monkeypatch, after_upload_answer=False)
    path.write_bytes(EDITED)

    config, second = _run(tmp_path, clio)

    # The first version's fate is unknown, so the second is not sent on top of it.
    assert second.status == "needs_reconciliation"
    assert clio.count("POST", "/documents") == 1
    source = _summary(second)["sources"][0]
    assert source["state"] == "needs_reconciliation"
    assert source["content_sha256"] == hashlib.sha256(EDITED).hexdigest()
    assert source["detail"]["waiting_on_sha256"] == hashlib.sha256(DOC).hexdigest()

    # Once the first version is seen to have landed, the edit goes up as usual.
    clio.finish_all_jobs()
    _, third = _run(tmp_path, clio)
    assert third.status == "succeeded"
    assert [u["data"] for u in clio.uploads] == [DOC, EDITED]
    assert _record(config, "local:a.md" if False else "local:policy.md")["current_sha256"] == hashlib.sha256(EDITED).hexdigest()


def test_stopping_a_run_by_hand_leaves_it_resumable(tmp_path, clio):
    from clio_research import stages
    from clio_research.config import load_config

    _put(tmp_path)
    clio.pending_polls = 3
    config = load_config(write_config(tmp_path, clio.base_url))

    def interrupted(_seconds):
        raise KeyboardInterrupt()

    result = stages.run(config, KEY, sleep=interrupted)

    assert result.exit_code == 130
    summary = _summary(result)
    assert summary["status"] == "incomplete"
    assert summary["sources"][0]["state"] == "submitted" and summary["sources"][0]["job_id"] == 1
    assert {s["stage"]: s["status"] for s in summary["stages"]}["ingest_and_wait"] == "cancelled"

    _, second = _run(tmp_path, clio)
    assert second.status == "succeeded" and clio.count("POST", "/documents") == 1


def test_running_the_ingest_stage_twice_for_one_run_sends_nothing_twice(tmp_path, clio):
    """What an orchestrator does when it retries a task: same run, same stage, again."""
    from clio_research import ingest, stages
    from clio_research.config import load_config
    from clio_research.context import Context
    from clio_research.ledger import Ledger

    _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    _, first = _run(tmp_path, clio)
    assert first.status == "succeeded"
    posts = clio.count("POST")

    config = load_config(write_config(tmp_path, clio.base_url))
    ledger = Ledger(config.ledger_path)
    try:
        import time

        ctx = Context(config, stages.make_client(config, KEY), ledger, first.run_id, time.sleep, time.monotonic)
        status, detail = ingest.ingest_and_wait(ctx)
    finally:
        ledger.close()

    assert status == "ok" and detail["uploaded"] == 0
    assert clio.count("POST") == posts


def test_the_stages_can_be_run_one_at_a_time_with_only_a_run_id_between_them(tmp_path, clio):
    """What an orchestrator needs: each call opens the ledger afresh, and nothing
    but the run id is carried from one call to the next."""
    from clio_research import stages
    from clio_research.config import load_config

    _put(tmp_path, "a.md")
    _put(tmp_path, "b.md", OTHER)
    config = load_config(write_config(tmp_path, clio.base_url))

    run_id = stages.start_run(config)
    outcomes = [stages.run_stage(config, KEY, run_id, name)[0] for name in stages.STAGE_NAMES]
    result = stages.finish_run(config, run_id)

    assert outcomes == ["ok", "ok", "ok", "ok", "skipped"]        # no briefing is configured here
    assert result.status == "succeeded" and result.run_id == run_id
    assert len(clio.uploads) == 2

    # A stage asked for again does its work once: same snapshot, no second upload.
    assert stages.run_stage(config, KEY, run_id, "snapshot_inputs")[0] == "ok"
    assert stages.run_stage(config, KEY, run_id, "ingest_and_wait")[0] == "ok"
    assert len(clio.uploads) == 2
    assert stages.finish_run(config, run_id).status == "succeeded"

    with pytest.raises(KeyError):
        stages.run_stage(config, KEY, "no-such-run", "preflight")


def test_a_staged_run_blocks_a_new_run_until_it_is_finished_or_abandoned(tmp_path, clio):
    """Between two stages no process holds the lock, so the ledger itself has to say a run is under way."""
    from clio_research import stages
    from clio_research.config import load_config

    _put(tmp_path)
    config = load_config(write_config(tmp_path, clio.base_url))
    run_id = stages.start_run(config)
    stages.run_stage(config, KEY, run_id, "preflight")

    with pytest.raises(stages.RunInProgress):
        stages.run(config, KEY)
    with pytest.raises(stages.RunInProgress):
        stages.start_run(config)

    assert stages.abandon_run(config, run_id)["status"] == "abandoned"
    _, result = _run(tmp_path, clio)
    assert result.status == "succeeded"
