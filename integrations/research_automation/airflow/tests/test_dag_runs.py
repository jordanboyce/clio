"""Whole runs of the DAG under Airflow's ``dag.test()`` (FIXTURE evidence: the stand-in, not Clio).

What these show: the six tasks really run the package's stages through Airflow's
own task machinery, what state each task ends in, what is left in XCom, and that
a run that is not a success is not shown as one. What they do not show: the
scheduler, the pool and the retry timer. Those are exercised on the running stack.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from dag_testing import KEY, SOURCE_MARKER

STAGES = ["preflight", "snapshot_inputs", "ingest_and_wait", "verify_retrieval", "draft_briefing"]
_when = iter(datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=n) for n in range(1000))


def _run(dag_module, **conf):
    """Trigger the DAG once and wait for it. Returns (run state, {task: state}, {task: reference})."""
    from airflow.models.taskinstance import TaskInstance
    from airflow.models.xcom import XComModel
    from airflow.utils.session import create_session

    run = dag_module.dag.test(logical_date=next(_when), run_conf=conf or None)
    with create_session() as session:
        states = {ti.task_id: str(ti.state) for ti in session.query(TaskInstance).filter(
            TaskInstance.dag_id == run.dag_id, TaskInstance.run_id == run.run_id)}
        rows = session.query(XComModel).filter(XComModel.dag_id == run.dag_id, XComModel.run_id == run.run_id).all()
        xcoms = [(row.task_id, row.key, row.value) for row in rows]
    references = {}
    for task_id, key, value in xcoms:
        assert key == "reference", f"{task_id} left an XCom called {key}"
        references[task_id] = json.loads(value) if isinstance(value, str) else value
    return str(run.state), states, references


def _summary(references):
    return json.loads(open(references["run_summary"]["artifacts"]["summary"], encoding="utf-8").read())


def test_a_triggered_run_takes_the_sources_to_a_cited_draft(dag_module, pilot, clio):
    state, states, references = _run(dag_module)

    assert state == "success"
    assert states == {name: "success" for name in STAGES + ["run_summary"]}
    summary = _summary(references)
    assert summary["status"] == "succeeded" and summary["counts"] == {"verified": 2}
    assert summary["briefing"]["status"] == "complete"
    assert clio.count("POST", "/documents") == 2 and len(clio.ask_bodies) == 1
    assert all(body["document_ids"] for body in clio.ask_bodies)       # never the whole collection
    assert (pilot / "state").is_dir()


def test_only_ids_and_paths_are_left_in_xcom(dag_module, pilot, clio):
    _, _, references = _run(dag_module)

    assert set(references) == set(STAGES + ["run_summary"])
    run_ids = {reference["run_id"] for reference in references.values()}
    assert len(run_ids) == 1                                           # one run of the package for the whole DAG run
    for task_id, reference in references.items():
        assert set(reference) == {"run_id", "stage", "status", "artifacts"}
        assert reference["stage"] == task_id
        flat = json.dumps(reference)
        assert KEY not in flat and SOURCE_MARKER not in flat and "According to" not in flat
        assert len(flat) < 1500
        for name, where in reference["artifacts"].items():
            assert name in ("summary", "retrieval", "briefing") and where.startswith(str(pilot))
    # The draft itself is a file. What XCom holds is where it is.
    briefing = references["run_summary"]["artifacts"]["briefing"]
    assert "According to" in open(briefing, encoding="utf-8").read()


def test_a_second_run_with_nothing_new_succeeds_and_sends_nothing(dag_module, pilot, clio):
    _run(dag_module)
    uploads, asks = clio.count("POST", "/documents"), len(clio.ask_bodies)

    state, states, references = _run(dag_module)

    assert state == "success" and states["draft_briefing"] == "success"
    assert _summary(references)["status"] == "no_change"
    assert (clio.count("POST", "/documents"), len(clio.ask_bodies)) == (uploads, asks)


def test_a_briefing_that_is_switched_off_is_skipped_and_the_run_still_succeeds(dag_module, pilot, clio):
    config = pilot / "research.toml"
    config.write_text(config.read_text(encoding="utf-8").replace("enabled = true", "enabled = false"), encoding="utf-8")

    state, states, references = _run(dag_module)

    assert state == "success"
    assert states["draft_briefing"] == "skipped" and states["run_summary"] == "success"
    assert _summary(references)["status"] == "succeeded" and clio.ask_bodies == []


def test_a_failed_stage_stops_the_rest_and_the_summary_still_runs_and_fails_the_run(dag_module, pilot, clio):
    clio.can_write = False                                             # a definite no at the first stage

    state, states, references = _run(dag_module)

    assert state == "failed"
    assert states["preflight"] == "failed"
    assert all(states[name] == "upstream_failed" for name in STAGES[1:])
    assert states["run_summary"] == "failed"                           # it ran, and reported the failure
    summary = _summary(references)
    assert summary["status"] == "failed" and summary["stages"][0]["stage"] == "preflight"
    assert clio.count("POST") == 0


def test_a_failed_model_stage_fails_the_run_without_another_upload(dag_module, pilot, clio):
    clio.ask_rules["rail"] = "out_of_scope"                            # the answer cites a document outside the approved set
    (pilot / "state").mkdir(exist_ok=True)
    clio.seed("someone-elses.md", b"rail fares in another department")

    state, states, references = _run(dag_module)

    assert state == "failed"
    assert states["ingest_and_wait"] == "success" and states["draft_briefing"] == "success"
    assert states["run_summary"] == "failed"
    summary = _summary(references)
    assert summary["status"] == "incomplete" and summary["briefing"]["status"] == "rejected"
    assert "briefing" not in references["run_summary"]["artifacts"]    # nothing at a completed-briefing path
    uploads = clio.count("POST", "/documents")

    # Triggered again: the rejection is carried, nothing is uploaded and nothing more is asked.
    asks = len(clio.ask_bodies)
    state, _, _ = _run(dag_module)
    assert state == "failed"
    assert (clio.count("POST", "/documents"), len(clio.ask_bodies)) == (uploads, asks)


def test_a_job_still_running_at_the_stages_deadline_is_left_alone_and_resumed_by_the_next_run(dag_module, pilot, clio):
    config = pilot / "research.toml"
    config.write_text(config.read_text(encoding="utf-8").replace("job_deadline_seconds = 5", "job_deadline_seconds = 0.1"),
                      encoding="utf-8")
    clio.pending_polls = 10**9

    state, states, references = _run(dag_module)

    assert state == "failed" and states["ingest_and_wait"] == "success" and states["run_summary"] == "failed"
    summary = _summary(references)
    assert summary["status"] == "incomplete"
    waiting = [s for s in summary["sources"] if s["state"] == "ingest_timeout"]
    assert len(waiting) == 1 and waiting[0]["job_id"] == 1             # the job id is kept
    assert clio.count("POST", "/documents") == 1

    clio.pending_polls = 0
    state, _, references = _run(dag_module)

    assert state == "success" and _summary(references)["status"] == "succeeded"
    assert clio.count("POST", "/documents") == 2                       # the second source; the first was never resent
    assert sorted(u["filename"] for u in clio.uploads) == sorted({u["filename"] for u in clio.uploads})


def test_asking_for_a_fresh_draft_reaches_the_package(dag_module, pilot, clio):
    _run(dag_module)
    asks = len(clio.ask_bodies)

    state, _, references = _run(dag_module, regenerate=True)

    assert state == "success" and len(clio.ask_bodies) == asks + 1
    assert _summary(references)["briefing"]["status"] == "complete"


def test_a_task_that_failed_outside_its_stage_still_fails_the_run(dag_module, pilot, clio, monkeypatch):
    """The ledger can call a run a success while Airflow knows a stage's task failed
    (killed at its limit, or refused the lock twice, with the stage's earlier outcome
    still on record). The summary task asks Airflow, and such a run is failed.

    The task context is a stand-in here; the real thing is exercised on the running
    stack (standin/drive.py, step "outside")."""
    from airflow.sdk.exceptions import AirflowFailException

    run = dag_module.dag.test(logical_date=next(_when))
    assert str(run.state) == "success"
    summarise = dag_module.dag.get_task("run_summary").python_callable

    class Instance:
        def __init__(self, failed):
            self.failed, self.pushed = failed, {}

        def xcom_push(self, key, value):
            self.pushed[key] = value

        def get_task_states(self, dag_id, task_ids, run_ids):
            assert dag_id == "clio_research" and task_ids == STAGES and run_ids == [run.run_id]
            return {run.run_id: {name: ("failed" if name in self.failed else "success") for name in STAGES}}

    def context(failed):
        return {"dag": dag_module.dag, "run_id": run.run_id, "params": {}, "ti": Instance(failed)}

    fine = context(())
    monkeypatch.setattr(dag_module, "get_current_context", lambda: fine)
    summarise()                                                        # every task fine: nothing is raised
    assert fine["ti"].pushed["reference"]["status"] in ("succeeded", "no_change")

    broken = context(("draft_briefing",))
    monkeypatch.setattr(dag_module, "get_current_context", lambda: broken)
    with pytest.raises(AirflowFailException, match="draft_briefing"):
        summarise()
    assert broken["ti"].pushed["reference"]["status"] in ("succeeded", "no_change")   # the reference is still left


def test_the_key_and_the_sources_are_in_no_xcom_and_no_task_log(dag_module, pilot, clio, capfd):
    from airflow.models.xcom import XComModel
    from airflow.utils.session import create_session

    _run(dag_module)
    with create_session() as session:
        everything = json.dumps([[row.task_id, row.key, str(row.value)] for row in session.query(XComModel).all()])
    printed = capfd.readouterr()
    for text in (everything, printed.out, printed.err):
        assert KEY not in text and SOURCE_MARKER not in text
    assert "preflight" in everything
