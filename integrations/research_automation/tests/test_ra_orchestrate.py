"""What an orchestrator leans on: a run bound to its trigger, and a plain verdict for each stage (FIXTURE evidence).

Nothing here imports Airflow. The DAG is a thin wrapper over ``clio_research.orchestrate``,
and these tests are about what that wrapper is told: carry on, skip, try again later, or fail.
The DAG itself is tested inside the pinned Airflow image (airflow/tests).
"""

from __future__ import annotations

import json
import logging

import pytest

from conftest import KEY, SOURCE_MARKER, write_config
from test_ra_briefing import _more
from test_ra_repeat import EDITED, OTHER
from test_ra_run import DOC, _put

TRIGGER = "clio_research/manual__2026-12-01T10:00:00+00:00"
ENV = {"CLIO_RESEARCH_APP_KEY": KEY}


def _config(tmp_path, clio, **options):
    from clio_research.config import load_config

    return load_config(write_config(tmp_path, clio.base_url, **options))


def _all_stages(path, trigger=TRIGGER, env=ENV):
    from clio_research import orchestrate, stages

    return [orchestrate.run_stage(path, trigger, name, env=env) for name in stages.STAGE_NAMES]


# ── a run bound to its trigger ───────────────────────────────────────────────


def test_a_run_started_twice_for_the_same_trigger_is_one_run(tmp_path, clio):
    from clio_research import stages

    _put(tmp_path)
    config = _config(tmp_path, clio)
    first = stages.start_run(config, external_id=TRIGGER)
    assert stages.start_run(config, external_id=TRIGGER) == first       # a cleared first task starts nothing new
    assert stages.find_run(config, TRIGGER) == first
    assert stages.find_run(config, "some/other-trigger") is None
    with pytest.raises(stages.RunInProgress):                           # another trigger still has to wait its turn
        stages.start_run(config, external_id="clio_research/manual__later")


def test_stages_run_again_for_a_trigger_keep_the_inputs_it_was_given(tmp_path, clio):
    """Clearing tasks of a finished run must not pick up a file edited since: the
    run is about the snapshot it bound, and nothing is uploaded for the edit."""
    from clio_research import orchestrate, stages

    source = _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    first = _all_stages(path)
    done = orchestrate.summarise(path, TRIGGER, env=ENV)
    assert done.verdict == "proceed" and done.status == "succeeded"
    uploads = len(clio.uploads)

    source.write_bytes(EDITED)
    again = _all_stages(path)

    assert {o.run_id for o in first + again} == {done.run_id}
    assert len(clio.uploads) == uploads
    summary = json.loads(open(orchestrate.summarise(path, TRIGGER, env=ENV).artifacts["summary"], encoding="utf-8").read())
    assert summary["run_id"] == done.run_id and summary["snapshot_id"]
    assert summary["sources"][0]["document_id"] == clio.documents[summary["sources"][0]["upload_name"]]["document_id"]
    assert stages.status(_config(tmp_path, clio))["runs"][0]["status"] == "succeeded"


def test_a_stage_is_refused_for_a_run_a_later_run_has_overtaken(tmp_path, clio):
    """An old trigger cleared after newer runs must not send its old snapshot over newer documents."""
    from clio_research import orchestrate, stages

    source = _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    _all_stages(path)
    orchestrate.summarise(path, TRIGGER, env=ENV)
    source.write_bytes(EDITED)
    assert stages.run(_config(tmp_path, clio), KEY).status == "succeeded"   # a later run, by hand
    before = len(clio.requests)

    old = orchestrate.run_stage(path, TRIGGER, "ingest_and_wait", env=ENV)

    assert old.verdict == "fail" and "has started since" in old.message
    assert len(clio.requests) == before                                 # refused before anything was asked of Clio
    with pytest.raises(stages.RunClosed):
        stages.run_stage(_config(tmp_path, clio), KEY, old.run_id, "ingest_and_wait")
    # Its summary is still there to read, and reading it changes nothing.
    told = orchestrate.summarise(path, TRIGGER, env=ENV)
    assert told.status == "succeeded" and told.verdict == "proceed"


def test_a_closed_run_whose_stage_is_run_again_counts_as_under_way_until_closed_again(tmp_path, clio):
    from clio_research import orchestrate, stages

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    config = _config(tmp_path, clio)
    _all_stages(path)
    orchestrate.summarise(path, TRIGGER, env=ENV)

    assert orchestrate.run_stage(path, TRIGGER, "verify_retrieval", env=ENV).verdict == "proceed"
    with pytest.raises(stages.RunInProgress):
        stages.run(config, KEY)
    assert orchestrate.summarise(path, TRIGGER, env=ENV).status in ("succeeded", "no_change")
    assert stages.run(config, KEY).status == "no_change"


def test_an_abandoned_run_takes_no_more_stages_and_is_reported_as_abandoned(tmp_path, clio):
    from clio_research import orchestrate, stages

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    started = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)
    stages.abandon_run(_config(tmp_path, clio), started.run_id)

    refused = orchestrate.run_stage(path, TRIGGER, "snapshot_inputs", env=ENV)
    assert refused.verdict == "fail" and "abandoned" in refused.message
    told = orchestrate.summarise(path, TRIGGER, env=ENV)
    assert told.verdict == "fail" and told.status == "abandoned"


# ── verdicts ─────────────────────────────────────────────────────────────────


def test_a_good_run_tells_the_orchestrator_to_carry_on_and_skips_a_briefing_that_is_off(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    outcomes = _all_stages(path)

    assert [o.verdict for o in outcomes] == ["proceed", "proceed", "proceed", "proceed", "skip"]
    assert [o.status for o in outcomes] == ["ok", "ok", "ok", "ok", "skipped"]
    done = orchestrate.summarise(path, TRIGGER, env=ENV)
    assert done.verdict == "proceed" and done.status == "succeeded"
    assert done.artifacts["summary"].endswith("summary.json")


def test_a_run_with_nothing_new_is_not_a_failure(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    _put(tmp_path, "expenses.md", OTHER)
    path = write_config(tmp_path, clio.base_url, more=_more())
    _all_stages(path)
    first = orchestrate.summarise(path, TRIGGER, env=ENV)
    asked = len(clio.ask_bodies)

    later = "clio_research/manual__2026-12-02T10:00:00+00:00"
    outcomes = _all_stages(path, trigger=later)
    done = orchestrate.summarise(path, later, env=ENV)

    assert first.status == "succeeded" and "briefing" in first.artifacts
    assert [o.verdict for o in outcomes] == ["proceed"] * 5            # the briefing is reused, not skipped as an error
    assert done.verdict == "proceed" and done.status == "no_change"
    assert len(clio.ask_bodies) == asked and done.artifacts["briefing"] == first.artifacts["briefing"]


def test_an_unfinished_job_lets_later_stages_do_their_part_and_fails_only_the_run(tmp_path, clio):
    """The job outlives the stage's own deadline: its id is kept, later stages
    still run, and it is the summary that says the run is not a success."""
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url, limits="job_deadline_seconds = 0.05")
    clio.pending_polls = 10**9
    outcomes = _all_stages(path)
    done = orchestrate.summarise(path, TRIGGER, env=ENV)

    assert [o.verdict for o in outcomes] == ["proceed", "proceed", "proceed", "proceed", "skip"]
    assert outcomes[2].status == "stopped"
    assert done.verdict == "fail" and done.status == "incomplete"
    assert "incomplete" in done.message and done.artifacts["summary"].endswith("summary.json")

    # The next trigger picks the same job up. Nothing is sent a second time.
    clio.pending_polls = 0
    later = "clio_research/manual__later"
    _all_stages(path, trigger=later)
    assert orchestrate.summarise(path, later, env=ENV).status == "succeeded"
    assert clio.count("POST", "/documents") == 1


def test_only_a_failure_in_passing_is_worth_trying_again(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url, limits="read_attempts = 2")

    clio.fail_next("GET", "/me", 503, "unavailable", times=2)           # outlasts the client's own two tries
    busy = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)
    assert busy.verdict == "retry" and busy.status == "failed"

    again = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)  # the orchestrator's one later try
    assert again.verdict == "proceed" and again.run_id == busy.run_id

    clio.can_write = False                                              # a definite no: trying again cannot help
    refused = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)
    assert refused.verdict == "fail" and "read-only" in refused.message


def test_a_wrong_key_is_never_tried_again(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    wrong = orchestrate.run_stage(path, TRIGGER, "preflight", env={"CLIO_RESEARCH_APP_KEY": "clio_app_wrong"})
    assert wrong.verdict == "fail" and "401" in wrong.message
    assert clio.count("GET", "/me") == 1
    assert "clio_app_wrong" not in wrong.message


def test_a_briefing_stage_that_fails_in_passing_is_retried_without_any_upload(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    _put(tmp_path, "expenses.md", OTHER)
    path = write_config(tmp_path, clio.base_url, more=_more(), limits="read_attempts = 2")
    for name in ("preflight", "snapshot_inputs", "ingest_and_wait", "verify_retrieval"):
        assert orchestrate.run_stage(path, TRIGGER, name, env=ENV).verdict == "proceed"
    uploads, asks = clio.count("POST", "/documents"), len(clio.ask_bodies)

    clio.fail_next("GET", "/documents", 503, "unavailable", times=2)    # the listing the briefing checks its scope against
    failed = orchestrate.run_stage(path, TRIGGER, "draft_briefing", env=ENV)
    assert failed.verdict == "retry" and len(clio.ask_bodies) == asks   # no question was put

    drafted = orchestrate.run_stage(path, TRIGGER, "draft_briefing", env=ENV)
    assert drafted.verdict == "proceed" and "briefing" in drafted.artifacts
    assert clio.count("POST", "/documents") == uploads                  # the model's stage never reaches for an upload
    assert orchestrate.summarise(path, TRIGGER, env=ENV).status == "succeeded"


def test_a_lock_held_by_another_process_is_worth_waiting_for(tmp_path, clio):
    from clio_research import orchestrate
    from clio_research.lock import RunLock

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    with RunLock(tmp_path / "state" / "run.lock"):
        held = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)
        told = orchestrate.summarise(path, TRIGGER, env=ENV)
    assert held.verdict == "retry" and "another run" in held.message
    assert told.verdict == "retry"
    assert clio.requests == []


def test_another_unfinished_run_fails_the_first_stage_and_says_what_to_do(tmp_path, clio):
    from clio_research import orchestrate, stages

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    orphan = stages.start_run(_config(tmp_path, clio), external_id="clio_research/a-trigger-that-was-deleted")

    blocked = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)

    assert blocked.verdict == "fail" and orphan in blocked.message and "abandon" in blocked.message
    assert clio.requests == []
    told = orchestrate.summarise(path, TRIGGER, env=ENV)
    assert told.verdict == "fail" and told.run_id is None and "no run was started" in told.message


def test_a_later_stage_with_no_run_behind_it_fails_plainly(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    lost = orchestrate.run_stage(path, TRIGGER, "ingest_and_wait", env=ENV)
    assert lost.verdict == "fail" and "no run was started" in lost.message
    assert clio.requests == []


@pytest.mark.parametrize("break_it, said", [
    (lambda path: path.write_text("[clio]\nbase_url = 3\n", encoding="utf-8"), "config"),
    (lambda path: path.unlink(), "config"),
])
def test_a_bad_config_fails_the_stage_without_raising(tmp_path, clio, break_it, said):
    from clio_research import orchestrate

    path = write_config(tmp_path, clio.base_url)
    break_it(path)
    outcome = orchestrate.run_stage(path, TRIGGER, "preflight", env=ENV)
    assert outcome.verdict == "fail" and said in outcome.message
    assert orchestrate.summarise(path, TRIGGER, env=ENV).verdict == "fail"


def test_a_missing_key_fails_the_stage_and_starts_no_run(tmp_path, clio):
    from clio_research import orchestrate, stages

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    outcome = orchestrate.run_stage(path, TRIGGER, "preflight", env={})
    assert outcome.verdict == "fail" and "CLIO_RESEARCH_APP_KEY" in outcome.message
    assert stages.status(_config(tmp_path, clio))["runs"] == []


def test_the_request_to_draft_afresh_is_fixed_when_the_run_starts(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    _put(tmp_path, "expenses.md", OTHER)
    path = write_config(tmp_path, clio.base_url, more=_more())
    _all_stages(path)
    orchestrate.summarise(path, TRIGGER, env=ENV)
    asked = len(clio.ask_bodies)

    later = "clio_research/manual__afresh"
    outcomes = [orchestrate.run_stage(path, later, name, env=ENV, regenerate=True) for name in
                ("preflight", "snapshot_inputs", "ingest_and_wait", "verify_retrieval", "draft_briefing")]
    assert [o.verdict for o in outcomes] == ["proceed"] * 5
    assert len(clio.ask_bodies) == asked + 2


# ── what may be passed between tasks, and what may be logged ─────────────────


def test_what_is_handed_between_tasks_is_ids_and_paths_only(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path)
    _put(tmp_path, "expenses.md", OTHER)
    path = write_config(tmp_path, clio.base_url, more=_more())
    outcomes = _all_stages(path) + [orchestrate.summarise(path, TRIGGER, env=ENV)]

    for outcome in outcomes:
        reference = outcome.reference()
        assert set(reference) == {"run_id", "stage", "status", "artifacts"}
        flat = json.dumps(reference)
        assert KEY not in flat and SOURCE_MARKER not in flat and "According to" not in flat
        assert len(flat) < 1500
        for name, where in reference["artifacts"].items():
            assert name in ("summary", "retrieval", "briefing") and str(tmp_path) in where
        assert KEY not in outcome.message and SOURCE_MARKER not in outcome.message
    assert set(outcomes[-1].reference()["artifacts"]) == {"summary", "retrieval", "briefing"}


def test_the_key_is_scrubbed_from_anything_logged_under_an_orchestrator(tmp_path, clio, caplog):
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    with caplog.at_level(logging.DEBUG, logger="clio_research"):
        _all_stages(path)
        logging.getLogger("clio_research").warning("a careless line holding %s", KEY)
        orchestrate.summarise(path, TRIGGER, env=ENV)
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "a careless line holding [redacted]" in text
    assert KEY not in text and SOURCE_MARKER not in text
    assert "stage ingest_and_wait: ok" in text                          # and the ordinary lines are still there


def test_a_run_can_be_abandoned_from_the_command_line(tmp_path, clio, capsys):
    from clio_research import cli, stages

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    run_id = stages.start_run(_config(tmp_path, clio), external_id=TRIGGER)

    assert cli.main(["abandon", "--config", str(path), "--run", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "abandoned"
    assert cli.main(["abandon", "--config", str(path), "--run", "no-such-run"]) == 1
    assert stages.run(_config(tmp_path, clio), KEY).status == "succeeded"


def test_a_run_whose_stage_never_reported_is_not_called_a_success(tmp_path, clio):
    """A task killed from outside (at its time limit, say) leaves no outcome for its
    stage. Every source may be proven, and the run is still not a finished one."""
    from clio_research import orchestrate

    _put(tmp_path)
    path = write_config(tmp_path, clio.base_url)
    for name in ("preflight", "snapshot_inputs", "ingest_and_wait", "verify_retrieval"):
        assert orchestrate.run_stage(path, TRIGGER, name, env=ENV).verdict == "proceed"

    cut_short = orchestrate.summarise(path, TRIGGER, env=ENV)

    assert cut_short.verdict == "fail" and cut_short.status == "incomplete"
    summary = json.loads(open(cut_short.artifacts["summary"], encoding="utf-8").read())
    assert summary["status"] == "incomplete" and summary["counts"] == {"verified": 1}
    assert summary["stages_not_reported"] == ["draft_briefing"]
    # Running the missing stage and closing again is all it takes.
    assert orchestrate.run_stage(path, TRIGGER, "draft_briefing", env=ENV).verdict == "skip"
    assert orchestrate.summarise(path, TRIGGER, env=ENV).status == "succeeded"


def test_a_ledger_from_before_runs_were_bound_to_triggers_is_refused(tmp_path, clio):
    import sqlite3

    from clio_research import stages
    from clio_research.ledger import LedgerError

    _put(tmp_path)
    config = _config(tmp_path, clio)
    stages.run(config, KEY)
    db = sqlite3.connect(config.ledger_path)
    db.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with pytest.raises(LedgerError):
        stages.start_run(config, external_id=TRIGGER)
