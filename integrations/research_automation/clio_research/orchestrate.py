"""What something that runs the stages one at a time needs to be told.

An orchestrator (the Airflow DAG in ``airflow/dags``) knows four things it can
do with a task: carry on, mark it skipped, try it again later, or fail it for
good. This module turns a stage's outcome into one of those, and nothing else
about the run crosses over: no document text, none of the model's words, no
credential. Everything else stays in the ledger and the run's own files.

It imports nothing from any orchestrator, so the same rules are tested without
one, and it never raises for what a stage did: the verdict is the answer.

Two layers may try again, and they are kept from multiplying:

* the client repeats a read a few times over seconds (``[limits]`` in the
  config);
* the orchestrator may run a stage again, minutes later, only when the verdict
  is ``retry``: the failure said nothing against the request itself, or another
  process held the lock.

An upload is never sent twice by either layer, and the questions put to the
model are counted in the ledger, so a stage run again cannot spend past the
run's own caps.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from clio_research import redact, stages, summary
from clio_research.config import Config, ConfigError, load_config, read_app_key

PROCEED = "proceed"   # the stage did its part; later stages may do theirs
SKIP = "skip"         # there was nothing for this stage to do, and that is not a failure
RETRY = "retry"       # worth running this same stage again later
FAIL = "fail"         # trying again would not help; a person has to look

FIRST_STAGE = stages.STAGE_NAMES[0]
SUMMARY = "run_summary"


@dataclass(frozen=True)
class Outcome:
    verdict: str
    stage: str
    status: str                   # the stage's own word, or the run's for the summary
    message: str                  # for a log: states, ids, and a short code from Clio with the key taken out
    run_id: Optional[str] = None
    artifacts: dict[str, str] = field(default_factory=dict)   # what was written, by path

    def reference(self) -> dict[str, Any]:
        """All that may be handed from one task to another (an XCom, say): ids and paths."""
        return {"run_id": self.run_id, "stage": self.stage, "status": self.status, "artifacts": dict(self.artifacts)}


def _load(config_path: Path | str) -> tuple[Optional[Config], str]:
    try:
        return load_config(config_path), ""
    except ConfigError as error:
        return None, "config: " + "; ".join(error.problems)
    except OSError as error:
        return None, f"config: {config_path} could not be read ({type(error).__name__})"


def _artifacts(detail: Mapping[str, Any]) -> dict[str, str]:
    found = {}
    for name in ("retrieval", "briefing"):
        path = (detail.get(name) or {}).get("path")
        if path:
            found[name] = str(path)
    return found


def run_stage(config_path: Path | str, external_id: str, name: str, *, regenerate: bool = False,
              env: Optional[Mapping[str, str]] = None,
              on_secret: Optional[Callable[[str], None]] = None) -> Outcome:
    """Run one stage of the run that belongs to ``external_id`` and say what to do next.

    The first stage also starts the run, once: asked again under the same
    ``external_id`` it finds the run it started before. ``regenerate`` is read
    only then. The app key is looked up here, when the stage runs, and is
    handed to ``on_secret`` first so that the orchestrator can mask it in its
    own logs.
    """
    def said(verdict: str, status: str, message: str, run_id: Optional[str] = None, **artifacts: str) -> Outcome:
        return Outcome(verdict, name, status, message, run_id, dict(artifacts))

    config, problem = _load(config_path)
    if config is None:
        return said(FAIL, "failed", problem)
    try:
        key = read_app_key(config, os.environ if env is None else env)
    except ConfigError as error:
        return said(FAIL, "failed", f"config: {error}")
    if on_secret is not None:
        on_secret(key)
    redact.guard(key)

    run_id: Optional[str] = None
    try:
        if name == FIRST_STAGE:
            run_id = stages.start_run(config, regenerate=regenerate, external_id=external_id)
        else:
            run_id = stages.find_run(config, external_id)
            if run_id is None:
                return said(FAIL, "failed", f"no run was started for this trigger; {FIRST_STAGE} has to run first")
        status, detail = stages.run_stage(config, key, run_id, name)
    except stages.LockHeld as error:
        return said(RETRY, "failed", str(error), run_id)
    except stages.RunInProgress as error:
        return said(FAIL, "failed", f"{error}. If nothing is running it, close it with: "
                                    f"clio-research abandon --config <file> --run {error.run_id}")
    except (stages.RunClosed, stages.StageOutOfOrder) as error:
        return said(FAIL, "failed", str(error), error.run_id)
    except stages.StateBelongsElsewhere as error:
        return said(FAIL, "failed", f"config: {error}", run_id)

    message = str(detail.get("message") or f"{name}: {status}")
    artifacts = _artifacts(detail)
    if status == "failed":
        return said(RETRY if detail.get("retryable") else FAIL, status, message, run_id, **artifacts)
    if status == "cancelled":
        return said(FAIL, status, message, run_id, **artifacts)
    if status == "skipped":
        reason = (detail.get("briefing") or {}).get("reason") or (detail.get("briefing") or {}).get("status") or ""
        return said(SKIP, status, f"{name}: skipped ({reason})" if reason else message, run_id, **artifacts)
    # "ok", or "stopped": the stage went as far as it could and recorded why. Later stages
    # still do their part for what is proven, exactly as a run from the command line does,
    # and it is the summary that says whether the run as a whole is a success.
    return said(PROCEED, status, message, run_id, **artifacts)


def summarise(config_path: Path | str, external_id: str, *, env: Optional[Mapping[str, str]] = None) -> Outcome:
    """Close the run that belongs to ``external_id``, write its summary, and say whether it succeeded.

    Meant to be called whatever became of the stages. The verdict is ``fail``
    for a run that failed, is incomplete or needs a person, so that an
    orchestrator never shows such a run as a success.
    """
    def said(verdict: str, status: str, message: str, run_id: Optional[str] = None, **artifacts: str) -> Outcome:
        return Outcome(verdict, SUMMARY, status, message, run_id, dict(artifacts))

    config, problem = _load(config_path)
    if config is None:
        return said(FAIL, "failed", problem)
    try:
        result = stages.settle_run(config, external_id)
    except stages.LockHeld as error:
        return said(RETRY, "failed", str(error))
    except stages.StateBelongsElsewhere as error:
        return said(FAIL, "failed", f"config: {error}")
    if result is None:
        return said(FAIL, "failed", f"no run was started for this trigger: see the {FIRST_STAGE} task")

    artifacts = {"summary": str(result.summary_path)} if result.summary_path.is_file() else {}
    for stage in stages.status_of_stages(config, result.run_id):
        artifacts.update(_artifacts(stage["detail"]))
    if result.status in (summary.SUCCEEDED, summary.NO_CHANGE):
        return said(PROCEED, result.status, f"run {result.run_id} ended {result.status}", result.run_id, **artifacts)
    where = f"; see {result.summary_path}" if "summary" in artifacts else ""
    return said(FAIL, result.status, f"run {result.run_id} ended {result.status}{where}", result.run_id, **artifacts)
