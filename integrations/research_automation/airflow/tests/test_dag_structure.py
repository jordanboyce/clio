"""The DAG as Airflow parses it: its shape, its limits, and what parsing it touches."""

from __future__ import annotations

import socket
from datetime import timedelta

import pytest

from dag_testing import DAG_FILE, load_dag_module

STAGES = ["preflight", "snapshot_inputs", "ingest_and_wait", "verify_retrieval", "draft_briefing"]


def test_parsing_touches_no_network_no_config_and_no_key(monkeypatch, tmp_path):
    """Parsing happens constantly and in a process that holds no key. It must need neither."""
    def refuse(*args, **kwargs):
        raise AssertionError("the DAG file reached for the network while being parsed")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setenv("CLIO_RESEARCH_CONFIG", str(tmp_path / "there-is-no-such-file.toml"))
    monkeypatch.delenv("CLIO_RESEARCH_APP_KEY", raising=False)

    module = load_dag_module("parsed_in_isolation")

    assert module.dag.dag_id == "clio_research"


def test_airflow_imports_the_dags_folder_without_error():
    from airflow.dag_processing.dagbag import DagBag

    bag = DagBag(dag_folder=str(DAG_FILE.parent))
    assert bag.import_errors == {}
    assert list(bag.dags) == ["clio_research"]


def test_six_tasks_one_for_each_stage_and_the_summary(dag_module):
    assert [t.task_id for t in dag_module.dag.tasks] == STAGES + ["run_summary"]
    from clio_research.stages import STAGE_NAMES

    assert list(STAGE_NAMES) == STAGES                      # the DAG's stages are the package's, in its order


def test_the_stages_run_one_after_another(dag_module):
    tasks = {t.task_id: t for t in dag_module.dag.tasks}
    assert tasks["preflight"].upstream_task_ids == set()
    for earlier, later in zip(STAGES, STAGES[1:]):
        assert tasks[later].upstream_task_ids == {earlier}
        assert tasks[later].trigger_rule.value == "all_success"   # a failed stage stops the ones after it


def test_the_summary_follows_every_stage_and_runs_whatever_became_of_them(dag_module):
    summary = dag_module.dag.get_task("run_summary")
    assert summary.upstream_task_ids == set(STAGES)
    assert summary.trigger_rule.value == "all_done"
    assert summary.downstream_task_ids == set()              # the only leaf: it alone decides the run's colour


def test_it_runs_only_when_triggered_one_run_at_a_time(dag_module):
    dag = dag_module.dag
    assert dag.schedule is None
    assert type(dag.timetable).__name__ == "NullTimetable"   # no schedule of any kind
    assert dag.catchup is False
    assert dag.max_active_runs == 1


def test_every_task_has_one_retry_and_a_time_limit(dag_module):
    for t in dag_module.dag.tasks:
        assert t.retries == 1, t.task_id                     # one later try, and only when the stage asks for it
        assert t.retry_delay == timedelta(minutes=2), t.task_id
        assert t.retry_exponential_backoff in (False, 0, 0.0, None), t.task_id
        assert timedelta(minutes=1) <= t.execution_timeout <= timedelta(hours=4), t.task_id


def test_the_tasks_that_call_clio_share_a_pool_of_their_own(dag_module):
    pools = {t.task_id: t.pool for t in dag_module.dag.tasks}
    assert {name for name, pool in pools.items() if pool == "clio_api"} == {
        "preflight", "ingest_and_wait", "verify_retrieval", "draft_briefing"}
    assert all(t.pool_slots == 1 for t in dag_module.dag.tasks)


def test_the_only_thing_a_trigger_can_set_is_whether_to_draft_afresh(dag_module):
    params = dag_module.dag.params
    assert list(params) == ["regenerate"]
    assert params["regenerate"] is False


@pytest.mark.parametrize("name, minutes", [
    ("CLIO_RESEARCH_INGEST_TIMEOUT_MINUTES", "7"),
    ("CLIO_RESEARCH_RETRY_DELAY_MINUTES", "0.5"),
])
def test_an_operator_can_change_a_bound_through_the_environment(monkeypatch, name, minutes):
    monkeypatch.setenv(name, minutes)
    dag = load_dag_module("with_changed_bounds").dag
    if "INGEST" in name:
        assert dag.get_task("ingest_and_wait").execution_timeout == timedelta(minutes=7)
    else:
        assert all(t.retry_delay == timedelta(seconds=30) for t in dag.tasks)


def test_each_verdict_becomes_the_one_airflow_outcome_it_stands_for(dag_module):
    """carry on: the task succeeds. skip: skipped. retry: an ordinary error, which Airflow's
    one retry is for. fail: failed for good, with no retry. Whatever the verdict, the
    reference is left first."""
    from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException
    from clio_research.orchestrate import Outcome

    class Instance:
        def __init__(self):
            self.pushed = {}

        def xcom_push(self, key, value):
            self.pushed[key] = value

    def act(verdict):
        context = {"ti": Instance()}
        outcome = Outcome(verdict, "preflight", "failed", "why", "run-1", {"summary": "/somewhere/summary.json"})
        try:
            dag_module._act_on(context, outcome)
            raised = None
        except BaseException as error:  # noqa: BLE001 - which kind is the point
            raised = error
        assert context["ti"].pushed == {"reference": outcome.reference()}
        return raised

    assert act("proceed") is None
    assert isinstance(act("skip"), AirflowSkipException)
    assert isinstance(act("fail"), AirflowFailException)
    again = act("retry")
    assert isinstance(again, dag_module.TryAgainLater)
    assert not isinstance(again, (AirflowFailException, AirflowSkipException))   # so that Airflow does retry it


def test_a_bound_that_is_not_a_number_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("CLIO_RESEARCH_INGEST_TIMEOUT_MINUTES", "soon")
    dag = load_dag_module("with_a_bad_bound").dag
    assert dag.get_task("ingest_and_wait").execution_timeout == timedelta(hours=4)
