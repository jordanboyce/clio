"""Clio research automation, one stage per task.

    preflight → snapshot_inputs → ingest_and_wait → verify_retrieval → draft_briefing
         └────────────┴───────────────┴─────────────────┴────────────────┴──→ run_summary

This file decides nothing about the work. Each task calls one function of the
``clio_research`` package (the same code the ``clio-research`` command runs),
is told one of four things (carry on, skip, try again later, fail), and does
that. What a stage did is in the package's ledger and the run's own files.

Rules this file keeps:

* No schedule. A run starts when a person triggers it. One run at a time.
* Parsing it reads a few environment variables and nothing else: no file, no
  network, no credential. The app key is looked up inside a task, when it runs.
* Between tasks only a reference travels (XCom key ``reference``): a run id, a
  stage name, a status word and file paths. Never text from a document, never
  the model's words, never a credential.
* ``run_summary`` runs whatever became of the stages, and fails unless the run
  succeeded, so a failed or incomplete run is never shown as a success.
* A task is tried again by Airflow, once and minutes later, only when the stage
  said the failure was in passing. An upload is never sent twice by that, and
  the questions put to the model stay within the run's own caps: both are
  enforced by the ledger, not here.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta

from airflow.sdk import DAG, Param, TriggerRule, get_current_context, task
from airflow.sdk.exceptions import AirflowFailException, AirflowSkipException

from clio_research import orchestrate
from clio_research.stages import STAGE_NAMES

DAG_ID = "clio_research"
POOL = "clio_api"                       # one slot: made by the stack's init step
CONFIG_ENV = "CLIO_RESEARCH_CONFIG"
DEFAULT_CONFIG = "/opt/clio-research/config/research.toml"
SUMMARY = "run_summary"
REFERENCE = "reference"                 # the one XCom key this DAG writes

log = logging.getLogger("clio_research.airflow")


def _minutes(name: str, default: float) -> timedelta:
    """A bound an operator may change through the environment of the Airflow services."""
    try:
        return timedelta(minutes=float(os.environ.get(name, default)))
    except ValueError:
        return timedelta(minutes=default)


# Airflow's own limit on each task. The package has deadlines of its own
# ([limits] and [briefing] in the config): one for each job it waits on and each
# question it asks, none for a whole folder, so a very large folder is ended
# here. A task killed here leaves in the ledger every job id it had saved, and
# the next run takes those up. An upload it was in the middle of sending has no
# job id yet: the next run looks for its document and does not send it again.
TIMEOUTS = {
    "preflight": _minutes("CLIO_RESEARCH_PREFLIGHT_TIMEOUT_MINUTES", 10),
    "snapshot_inputs": _minutes("CLIO_RESEARCH_SNAPSHOT_TIMEOUT_MINUTES", 30),
    "ingest_and_wait": _minutes("CLIO_RESEARCH_INGEST_TIMEOUT_MINUTES", 240),
    "verify_retrieval": _minutes("CLIO_RESEARCH_VERIFY_TIMEOUT_MINUTES", 60),
    "draft_briefing": _minutes("CLIO_RESEARCH_BRIEFING_TIMEOUT_MINUTES", 120),
    SUMMARY: _minutes("CLIO_RESEARCH_SUMMARY_TIMEOUT_MINUTES", 10),
}
RETRY_DELAY = _minutes("CLIO_RESEARCH_RETRY_DELAY_MINUTES", 2)
# Stages that talk to Clio share the pool, so nothing else on this Airflow can crowd it.
CALLS_CLIO = ("preflight", "ingest_and_wait", "verify_retrieval", "draft_briefing")


class TryAgainLater(Exception):
    """The stage could not be done just now. Airflow's one retry is for this."""


def _config_path() -> str:
    return os.environ.get(CONFIG_ENV, DEFAULT_CONFIG)


def _trigger(context) -> str:
    """This DAG run's name for the package: the same for every task and every retry of the run."""
    return f"{context['dag'].dag_id}/{context['run_id']}"


def _act_on(context, outcome: orchestrate.Outcome) -> None:
    context["ti"].xcom_push(key=REFERENCE, value=outcome.reference())
    log.info("%s: %s (%s)", outcome.stage, outcome.status, outcome.message)
    if outcome.verdict == orchestrate.SKIP:
        raise AirflowSkipException(outcome.message)
    if outcome.verdict == orchestrate.RETRY:
        raise TryAgainLater(outcome.message)
    if outcome.verdict == orchestrate.FAIL:
        raise AirflowFailException(outcome.message)       # no retry: trying again would not help


def _stage(name: str):
    @task(task_id=name, pool=POOL if name in CALLS_CLIO else None, execution_timeout=TIMEOUTS[name])
    def run_stage() -> None:
        from airflow.sdk.log import mask_secret

        context = get_current_context()
        _act_on(context, orchestrate.run_stage(
            _config_path(), _trigger(context), name,
            regenerate=bool(context["params"].get("regenerate")), on_secret=mask_secret,
        ))

    return run_stage()


def _failed_tasks(context) -> list[str]:
    """Stage tasks of this DAG run that Airflow itself counts as failed, whatever the ledger says."""
    states = context["ti"].get_task_states(dag_id=context["dag"].dag_id, task_ids=list(STAGE_NAMES),
                                           run_ids=[context["run_id"]])
    return sorted(name for name, state in (states.get(context["run_id"]) or {}).items() if state == "failed")


@task(task_id=SUMMARY, trigger_rule=TriggerRule.ALL_DONE, execution_timeout=TIMEOUTS[SUMMARY])
def run_summary() -> None:
    context = get_current_context()
    outcome = orchestrate.summarise(_config_path(), _trigger(context))
    _act_on(context, outcome)
    # The ledger says the run succeeded. A task can still have failed outside any stage
    # (killed at its time limit, say), and such a run is not to be shown as a success either.
    failed = _failed_tasks(context)
    if failed:
        raise AirflowFailException(f"run {outcome.run_id} ended {outcome.status}, but these tasks failed: "
                                   + ", ".join(failed))


with DAG(
    dag_id=DAG_ID,
    description="Approved sources into one Clio collection, proven searchable, with a cited briefing draft.",
    schedule=None,                      # manual triggers only
    catchup=False,
    max_active_runs=1,
    default_args={"owner": "clio-research", "retries": 1, "retry_delay": RETRY_DELAY},
    params={
        "regenerate": Param(
            False, type="boolean",
            description="Run the retrieval checks and draft the briefing afresh even if nothing changed. "
                        "The questions are put to the model again, which may cost again.",
        ),
    },
    tags=["clio", "research-automation"],
    doc_md=__doc__,
) as dag:
    stages = [_stage(name) for name in STAGE_NAMES]
    for earlier, later in zip(stages, stages[1:]):
        earlier >> later
    stages >> run_summary()
