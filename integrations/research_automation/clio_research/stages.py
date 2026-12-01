"""The stages of a run, and the one function that runs them in order.

Each stage takes a Context and returns ``(status, detail)``. It reads what it
needs from the ledger and leaves its outcome there, so the same functions can
be called one at a time by something else (the Airflow DAG of phase 5) with
nothing but a run id passed between them.
"""

from __future__ import annotations

import logging
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from clio_research import summary
from clio_research.artifacts import cannot_hold, make_private_dir, write_json_atomic
from clio_research.briefing import draft_briefing, paths_of_a_run
from clio_research.client import ClientError, ClioClient, RetryPolicy, in_passing
from clio_research.config import Config
from clio_research.context import Context, StageError
from clio_research.ingest import ingest_and_wait
from clio_research.ledger import Ledger, RunInProgress  # noqa: F401 - RunInProgress is part of this module's face
from clio_research.lock import LockHeld, RunLock  # noqa: F401
from clio_research.snapshot import take_snapshot
from clio_research.verify import verify_retrieval

log = logging.getLogger("clio_research")

SUPPORTED_CONTRACT_MAJOR = "1"
EXIT_CANCELLED = 130   # the shell's own code for a run stopped with Ctrl-C


class StateBelongsElsewhere(Exception):
    """The state folder was made for another collection or another Clio.

    Its ledger says which document is the proven version of each source, which
    job is still awaited and which draft was written, all of it true of one
    collection on one host and of no other.
    """


class StageOutOfOrder(Exception):
    """A stage was asked for while an earlier one of the same run has not run, or did not pass."""

    def __init__(self, run_id: str, why: str):
        super().__init__(why)
        self.run_id = run_id


def _check_belongs(ledger: Ledger, config: Config) -> None:
    here = {"clio_host": config.clio_host, "collection_id": config.collection_id}
    bound = ledger.bound_to()
    if bound is None:
        ledger.bind_to(**here)
    elif bound != here:
        raise StateBelongsElsewhere(
            f"state.dir holds the record of collection '{bound['collection_id']}' on {bound['clio_host']}, and this "
            f"configuration names '{here['collection_id']}' on {here['clio_host']}. Give it a state.dir of its own")


def _check_order(ledger: Ledger, run_id: str, name: str) -> None:
    ended = {stage["stage"]: stage["status"] for stage in ledger.stages(run_id)}
    for earlier in STAGE_NAMES[:STAGE_NAMES.index(name)]:
        if earlier not in ended:
            raise StageOutOfOrder(run_id, f"{earlier} has not run for run {run_id}, so {name} cannot")
        if ended[earlier] in ("failed", "cancelled"):
            raise StageOutOfOrder(run_id, f"{earlier} ended {ended[earlier]} in run {run_id}; "
                                          f"{name} waits until it has been run again and passed")


class RunClosed(Exception):
    """No stage may be run for this run any more."""

    def __init__(self, run_id: str, why: str):
        super().__init__(f"run {run_id} takes no more stages: {why}")
        self.run_id = run_id


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    exit_code: int
    summary_path: Path


def new_run_id() -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"


def make_client(config: Config, key: str, *, sleep: Callable[[float], None] = time.sleep,
                now: Callable[[], float] = time.monotonic) -> ClioClient:
    policy = RetryPolicy(attempts=config.read_attempts, backoff=config.retry_backoff,
                         deadline=config.retry_deadline, sleep=sleep, now=now)
    return ClioClient(config.base_url, key, ca_file=config.ca_file, connect_timeout=config.connect_timeout,
                      read_timeout=config.read_timeout, retry=policy)


def _check_room_for_the_run(ctx: Context) -> None:
    """Refuse a state folder too deep for this system before anything is sent or paid for."""
    config = ctx.config
    run_dir = config.artifacts_dir / "runs" / ctx.run_id
    paths = [run_dir / name for name in ("manifest.json", "retrieval.json", "summary.json")]
    paths.append(config.artifacts_dir / "snapshots" / "00" / ("0" * 64))
    if config.briefing.enabled:
        paths += paths_of_a_run(run_dir, [question.id for question in config.briefing.questions])
    longest = max(paths, key=lambda path: len(str(path)))
    if cannot_hold(longest):
        here, needed = len(str(config.state_dir)), len(str(longest)) - len(str(config.state_dir))
        raise StageError(f"state.dir is too deep for this system: its path is {here} characters long and a run "
                         f"writes files about {needed} characters below it. Move state.dir nearer the root of the drive")


def preflight(ctx: Context, *, need_write: bool = True) -> tuple[str, dict[str, Any]]:
    """Read-only: is this the API we know, and may this app do the work?"""
    if ctx.ledger is not None:        # a real run, which will write: a dry run and `preflight` do not
        _check_room_for_the_run(ctx)
    me = ctx.client.me()
    version = str(me.get("contract_version") or "")
    if version.split(".")[0] != SUPPORTED_CONTRACT_MAJOR:
        raise StageError(f"this client knows contract 1.x and Clio reports '{version}'")
    collection_id = ctx.config.collection_id
    if collection_id not in (me.get("collections") or []):
        raise StageError(f"the app was not granted collection '{collection_id}'")
    if need_write and not me.get("can_write"):
        raise StageError("the app is read-only: an admin must allow it to add documents")
    entry = next((c for c in ctx.client.collections() if c.get("collection_id") == collection_id), None)
    if entry is None:
        raise StageError(f"collection '{collection_id}' is granted but no longer exists")
    return "ok", {
        "app": me.get("name"), "contract_version": version, "can_write": bool(me.get("can_write")),
        "expires_at": me.get("expires_at"), "budgets": me.get("budgets"),
        "sensitivity": entry.get("sensitivity"), "document_count": entry.get("document_count"),
    }


def snapshot_inputs(ctx: Context) -> tuple[str, dict[str, Any]]:
    bound = ctx.ledger.get_run(ctx.run_id)["snapshot_id"]
    if bound:
        # Asked for again (a retried task): the run keeps the inputs it was given the first time.
        return "ok", {"snapshot_id": bound, "sources": len(ctx.ledger.sources(ctx.run_id)), "reused": True}
    snapshot = take_snapshot(ctx.config, ctx.config.artifacts_dir)
    if snapshot.unlisted_folders:
        # Going on would take the files in them for removed, and miss the new ones.
        raise StageError(f"{snapshot.unlisted_folders} folder(s) under source.root could not be listed; "
                         "nothing was sent")
    if snapshot.clashing_names:
        raise StageError(f"more than one file has the same name once its spelling is normalised: "
                         f"{snapshot.clashing_names[0]}. Rename one of them; nothing was sent")
    if not snapshot.sources:
        raise StageError("no approved sources were found under source.root")
    write_json_atomic(ctx.config.artifacts_dir / "runs" / ctx.run_id / "manifest.json", snapshot.manifest())
    ctx.ledger.bind_snapshot(ctx.run_id, snapshot.snapshot_id, snapshot.sources)
    return "ok", {"snapshot_id": snapshot.snapshot_id, "sources": len(snapshot.sources),
                  "ignored_files": snapshot.ignored_files}


STAGES: tuple[tuple[str, Callable[[Context], tuple[str, dict[str, Any]]]], ...] = (
    ("preflight", preflight),
    ("snapshot_inputs", snapshot_inputs),
    ("ingest_and_wait", ingest_and_wait),
    ("verify_retrieval", verify_retrieval),
    ("draft_briefing", draft_briefing),
)
STAGE_NAMES = tuple(name for name, _ in STAGES)
LOCK_FILE_NAME = "run.lock"


def resubmit(config: Config, source_id: str) -> dict[str, Any]:
    """A person's decision that a source is to be sent again on the next run,
    whatever the ledger holds for it. KeyError for a source it has never seen."""
    with _locked_ledger(config) as ledger:
        under_way = ledger.staged_run_under_way()
        if under_way is not None:
            # No process holds the lock between the stages of such a run, and it is alive all the same.
            raise RunInProgress(under_way)
        return ledger.request_resubmit(source_id)


def status(config: Config) -> dict[str, Any]:
    """What the ledger holds: recent runs, and for each source its proven version
    and anything left unfinished. Changes nothing, asks nothing of Clio, and makes
    no state folder if none exists yet. It does open the ledger as SQLite opens
    any database, so the state folder must be writable by whoever asks."""
    if not config.ledger_path.is_file():
        return {"runs": [], "sources": []}
    ledger = Ledger(config.ledger_path)
    try:
        sources = []
        seen = {record["source_id"]: record for record in ledger.source_records()}
        for source_id in ledger.known_source_ids():
            record = seen.get(source_id) or {}
            unfinished = ledger.open_row(source_id)
            sources.append({
                "source_id": source_id,
                "upload_name": record.get("upload_name"),
                "current_sha256": record.get("current_sha256"),
                "current_document_id": record.get("current_document_id"),
                "current_since": record.get("current_at"),
                "resubmit": bool(record.get("resubmit")),
                "unfinished": None if unfinished is None else {
                    "state": unfinished["state"], "job_id": unfinished["job_id"], "run_id": unfinished["run_id"],
                    "content_sha256": unfinished["content_sha256"],
                },
            })
        return {"runs": ledger.recent_runs(), "sources": sources}
    finally:
        ledger.close()


def plan(config: Config, key: str | None) -> dict[str, Any]:
    """A dry run: what a run would take and upload. Nothing is written here and
    Clio is only read from (and not even that when no key is at hand)."""
    snapshot = take_snapshot(config, config.artifacts_dir, copy=False)
    if key is None:
        checked: dict[str, Any] = {"status": "skipped",
                                   "message": "no app key was found (CLIO_RESEARCH_APP_KEY), so Clio was not asked"}
    else:
        ctx = Context(config, make_client(config, key), None, "dry-run", time.sleep, time.monotonic)  # type: ignore[arg-type]
        try:
            _, detail = preflight(ctx, need_write=False)
            checked = {"status": "ok", **detail}
        except (StageError, ClientError) as error:
            checked = {"status": "failed", "message": str(error)}
    manifest = snapshot.manifest()
    return {
        "dry_run": True,
        "collection_id": config.collection_id,
        "clio_host": config.clio_host,
        "preflight": checked,
        "snapshot_id": snapshot.snapshot_id,
        "sources": manifest["sources"],
        "ignored_files": snapshot.ignored_files,
        "would_upload": sum(1 for s in snapshot.sources if s.state == "snapshotted"),
    }


@contextmanager
def _locked_ledger(config: Config) -> Iterator[Ledger]:
    """The ledger, with this host's run lock held around it. LockHeld when another process has it."""
    make_private_dir(config.state_dir)
    with RunLock(config.state_dir / LOCK_FILE_NAME):
        ledger = Ledger(config.ledger_path)
        try:
            _check_belongs(ledger, config)
            yield ledger
        finally:
            ledger.close()


def _run_one_stage(ctx: Context, name: str) -> tuple[str, dict[str, Any]]:
    """Run a stage and record how it ended. Never raises for what the stage did."""
    stage = dict(STAGES)[name]
    # Started again, it has not ended yet: an earlier pass's "ok" must not stand in for this one.
    ctx.ledger.clear_stage(ctx.run_id, name)
    try:
        status, detail = stage(ctx)
    except KeyboardInterrupt:
        # Stopped by hand. Everything done so far is already in the ledger,
        # so the next run carries on from it.
        status, detail = "cancelled", {"message": "stopped by the operator; the next run carries on from here"}
    except StageError as error:
        status, detail = "failed", {"message": str(error), **error.detail}
    except ClientError as error:
        # ``retryable``: nothing was wrong with the request, so the same stage may pass later.
        status, detail = "failed", {"message": str(error), "retryable": in_passing(error)}
    except Exception as error:  # noqa: BLE001 - a summary is owed however a stage ends
        # Only the kind of error is kept: its message may quote a source or a path.
        status, detail = "failed", {"message": f"the stage stopped on an unexpected {type(error).__name__}"}
        log.debug("stage %s raised", name, exc_info=True)
    ctx.ledger.record_stage(ctx.run_id, name, status, detail)
    log.info("stage %s: %s", name, status)
    if status == "failed":
        log.error("stage %s failed: %s", name, detail.get("message"))
    return status, detail


def _finish(ctx: Context, *, cancelled: bool = False) -> RunResult:
    """Close the run with the status its sources and stages add up to, and write the summary."""
    stages_so_far = ctx.ledger.stages(ctx.run_id)
    # A stage that failed ends the run there, so the ones after it are not owed a report.
    # Short of that, every stage has to have said how it ended.
    owed = () if any(s["status"] in ("failed", "cancelled") for s in stages_so_far) else STAGE_NAMES
    status = summary.run_status(ctx.ledger.sources(ctx.run_id), stages_so_far, owed)
    ctx.ledger.finish_run(ctx.run_id, status)
    path = summary.write(ctx, status, owed)
    log.info("run %s ended %s; summary at %s", ctx.run_id, status, path)
    return RunResult(ctx.run_id, status, EXIT_CANCELLED if cancelled else summary.EXIT_CODES[status], path)


def run(config: Config, key: str, *, regenerate: bool = False, sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.monotonic) -> RunResult:
    """One whole run, holding the lock throughout. A summary is written however it ends.

    ``regenerate`` asks for the retrieval checks and the briefing to be done
    afresh even though nothing changed. It is kept on the run in the ledger, so a
    stage reads it from there.
    """
    with _locked_ledger(config) as ledger:
        run_id = new_run_id()
        for stale in ledger.create_run(run_id, config.collection_id, options={"regenerate": bool(regenerate)}):
            log.warning("run %s was cut short earlier; its unfinished uploads are picked up now", stale)
        ctx = Context(config, make_client(config, key, sleep=sleep, now=now), ledger, run_id, sleep, now)
        log.info("run %s started for collection %s", run_id, config.collection_id)
        status = "ok"
        for name in STAGE_NAMES:
            status, _ = _run_one_stage(ctx, name)
            if status in ("failed", "cancelled"):
                break
        return _finish(ctx, cancelled=status == "cancelled")


# ── one stage at a time ──────────────────────────────────────────────────────
#
# For something that drives the stages itself (the Airflow DAG of phase 5). Each
# call takes the lock, opens the ledger, does one thing and lets go. Only the run
# id passes between calls: everything else a stage needs is in the ledger.

def start_run(config: Config, *, regenerate: bool = False, external_id: Optional[str] = None) -> str:
    """Begin a staged run and return its id. RunInProgress while another is unfinished.

    ``external_id`` is the orchestrator's own name for what it is doing (an
    Airflow DAG run, say). Asked again under the same name, this returns the
    run it made the first time and starts nothing: so a first task that is
    cleared and run again still leads to the same run, and to the inputs that
    run was given.
    """
    with _locked_ledger(config) as ledger:
        if external_id is not None:
            known = ledger.run_for(external_id)
            if known is not None:
                return known["run_id"]
        run_id = new_run_id()
        ledger.create_run(run_id, config.collection_id, staged=True, options={"regenerate": bool(regenerate)},
                          external_id=external_id)
        return run_id


def find_run(config: Config, external_id: str) -> Optional[str]:
    """The run started under this outside name, or None. Reads only."""
    if not config.ledger_path.is_file():
        return None
    ledger = Ledger(config.ledger_path)
    try:
        known = ledger.run_for(external_id)
        return None if known is None else known["run_id"]
    finally:
        ledger.close()


def run_stage(config: Config, key: str, run_id: str, name: str, *, sleep: Callable[[float], None] = time.sleep,
              now: Callable[[], float] = time.monotonic) -> tuple[str, dict[str, Any]]:
    """Run one stage of a staged run. Safe to call again for the same stage: a
    stage picks up where its last call left off and sends nothing twice."""
    if name not in STAGE_NAMES:
        raise KeyError(name)
    with _locked_ledger(config) as ledger:
        run = ledger.get_run(run_id)   # KeyError for a run this ledger does not have
        # A run works from the snapshot it bound. Once a later run exists, sending from an
        # older snapshot could put old bytes over newer documents, so it is refused outright.
        if run["status"] == "abandoned":
            raise RunClosed(run_id, "it was abandoned")
        newest = ledger.newest_run_id()
        if newest != run_id:
            raise RunClosed(run_id, f"run {newest} has started since, and this one can only be read")
        _check_order(ledger, run_id, name)
        if run["status"] != "running":
            ledger.reopen_run(run_id)  # closed, and now being worked on again
        ctx = Context(config, make_client(config, key, sleep=sleep, now=now), ledger, run_id, sleep, now)
        return _run_one_stage(ctx, name)


def finish_run(config: Config, run_id: str) -> RunResult:
    """Close a staged run and write its summary. May be called again; the summary is rewritten from the ledger."""
    with _locked_ledger(config) as ledger:
        ledger.get_run(run_id)
        ctx = Context(config, None, ledger, run_id, time.sleep, time.monotonic)  # type: ignore[arg-type]
        return _finish(ctx)


def status_of_stages(config: Config, run_id: str) -> list[dict[str, Any]]:
    """How each stage of a run ended, as the ledger has it. Reads only."""
    ledger = Ledger(config.ledger_path)
    try:
        return ledger.stages(run_id)
    finally:
        ledger.close()


def settle_run(config: Config, external_id: str) -> Optional[RunResult]:
    """How the run started under this outside name ended, closing it first if it
    is still open. None when no run was started under that name. A run already
    closed is reported as it stands, and nothing about it is rewritten."""
    with _locked_ledger(config) as ledger:
        run = ledger.run_for(external_id)
        if run is None:
            return None
        run_id = run["run_id"]
        if run["status"] == "running":
            ctx = Context(config, None, ledger, run_id, time.sleep, time.monotonic)  # type: ignore[arg-type]
            return _finish(ctx)
        path = config.artifacts_dir / "runs" / run_id / "summary.json"
        return RunResult(run_id, run["status"], summary.EXIT_CODES.get(run["status"], 1), path)


def abandon_run(config: Config, run_id: str) -> dict[str, Any]:
    """Give up on a staged run that will not be finished. Its unfinished uploads
    stay in the ledger, and the next run picks them up like any others."""
    with _locked_ledger(config) as ledger:
        if ledger.get_run(run_id)["status"] == "running":
            ledger.finish_run(run_id, "abandoned")
        return ledger.get_run(run_id)
