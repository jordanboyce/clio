"""Upload each snapshotted source, wait for its job, and say what became of it.

Order matters here more than anywhere else. ``submitting`` is saved before the
request is sent and ``submitted`` the moment a job id is read, so a process
that dies in between leaves a record of exactly how far it got.

An upload is never repeated here. When its answer is lost, or Clio answers with
a server error, a job may or may not exist: the source is left as
``needs_reconciliation`` and the stage stops (docs/RESEARCH_AUTOMATION.md, 4.4).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from clio_research import ledger as L
from clio_research.client import ApiError, ClientError, NotSent, ResponseLost, in_passing
from clio_research.context import Context, StageError
from clio_research.listing import ListingChanged, find_by_name, list_all
from clio_research.snapshot import stored_path
from clio_research.verify import DOCUMENT_ID_HEX, verify_row

log = logging.getLogger("clio_research")

TERMINAL = ("completed", "failed", "cancelled")
_REASON_CHARS = 300
# Answers that mean this app cannot work on this collection at all.
_STOP_THE_RUN = (401, 403, 404)
# An upload was sent, or may have been, and what became of it is not known yet.
_END_UNKNOWN = (L.SUBMITTING, L.SUBMITTED, L.INGEST_TIMEOUT, L.NEEDS_RECONCILIATION, L.UNKNOWN)


class _Stop(Exception):
    """The stage ends here; later sources are left for a later run."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


def _short(value: Any) -> str:
    return " ".join(str(value or "").split())[:_REASON_CHARS]


def _upload(ctx: Context, source: dict[str, Any]) -> Optional[int]:
    """Send one source. Returns its job id, or None when Clio refused that file
    and the next one may still be tried."""
    source_id = source["source_id"]
    snapshots = ctx.config.artifacts_dir / "snapshots"

    def mark(state: str, **detail: Any) -> None:
        ctx.ledger.set_state(ctx.run_id, source_id, state, detail=detail)

    kept = stored_path(snapshots, source["content_sha256"])
    if not kept.is_file():
        # Found out before anything is sent, so it cannot be mistaken for an answer that was lost.
        raise StageError(f"the kept copy of {source_id} is missing from state.dir: it was removed after the "
                         "snapshot was taken. Nothing was sent for it")
    ctx.ledger.begin_upload(ctx.run_id, source_id)
    try:
        accepted = ctx.client.upload(ctx.config.collection_id, source["upload_name"], kept, source["size"])
    except NotSent as error:
        mark(L.NOT_SUBMITTED, why="not_connected")
        raise _Stop(str(error)) from None
    except ResponseLost:
        ctx.ledger.resubmit_used(source_id)
        mark(L.NEEDS_RECONCILIATION, why="response_lost")
        raise _Stop(f"the answer to the upload of {source_id} was lost; a job may exist") from None
    except ApiError as error:
        if error.status >= 500 or error.status < 400:
            # A server error, or an answer that could not be read: nothing says no job was made.
            ctx.ledger.resubmit_used(source_id)
            mark(L.NEEDS_RECONCILIATION, why="unclear_answer", **error.as_detail())
            raise _Stop(f"Clio's answer to the upload of {source_id} was unclear; a job may exist") from None
        if error.status in _STOP_THE_RUN:
            mark(L.UNAVAILABLE if error.status == 403 else L.NOT_SUBMITTED, **error.as_detail())
            raise StageError(str(error), error.as_detail()) from None
        if error.status in (409, 429):
            # A definite no for now (queue full, or over budget). Nothing was made.
            mark(L.NOT_SUBMITTED, **error.as_detail())
            raise _Stop(str(error)) from None
        ctx.ledger.resubmit_used(source_id)
        mark(L.REFUSED, **error.as_detail())
        return None

    # From here on Clio has answered for this file, so a person's request to send it again is spent.
    ctx.ledger.resubmit_used(source_id)
    refused = [f for f in accepted.get("refused_files") or [] if f.get("filename") == source["upload_name"]]
    if refused:
        mark(L.REFUSED, code="refused_file", server_said=_short(refused[0].get("error")))
        return None
    try:
        job_id = int(accepted["job_id"])
    except (KeyError, TypeError, ValueError):
        mark(L.NEEDS_RECONCILIATION, why="no_job_id")
        raise _Stop(f"Clio accepted {source_id} without a usable job id") from None
    ctx.ledger.set_state(ctx.run_id, source_id, L.SUBMITTED, job_id=job_id)
    log.info("uploaded %s as job %s", source_id, job_id)
    return job_id


def _wait_for_job(ctx: Context, job_id: int) -> Optional[dict[str, Any]]:
    """Poll until the job ends. None when the deadline comes first: the job is
    left running in Clio, neither cancelled nor replaced."""
    deadline = ctx.now() + ctx.config.job_deadline
    interval = ctx.config.poll_interval
    while True:
        try:
            job = ctx.client.job(job_id)
        except (NotSent, ResponseLost):
            job = {}   # a read: safe to ask again, until the deadline
        except ApiError as error:
            if not in_passing(error):
                raise
            job = {}   # Clio, or a gateway before it, is busy for now: the job is still there to ask about
        if job.get("status") in TERMINAL:
            return job
        if ctx.now() + interval > deadline:
            return None
        ctx.sleep(interval)
        interval = min(interval * 2, ctx.config.poll_max_interval)


def _settle(ctx: Context, source: dict[str, Any], job: dict[str, Any]) -> None:
    """Record what a finished job did with this source, from the evidence the API gives."""
    source_id, name = source["source_id"], source["upload_name"]

    def mark(state: str, document_id: Optional[str] = None, **detail: Any) -> None:
        ctx.ledger.set_state(source["run_id"], source_id, state, document_id=document_id, detail=detail)
        log.info("%s: %s", source_id, state)

    failure = next((f for f in job.get("failed_files") or [] if f.get("filename") == name), None)
    if failure is not None:
        # ``reason`` and ``fix`` are written for people. This file's raw ``error`` is left behind:
        # it can name a server path or a library's internals. (A job that failed as a whole has
        # no such pair, so one line of its own ``error`` is kept further down.)
        mark(L.FAILED, reason=_short(failure.get("reason")), fix=_short(failure.get("fix")))
        return
    try:
        matches = find_by_name(ctx.client, ctx.config.collection_id, name)
    except ListingChanged:
        mark(L.UNKNOWN, why="listing_changed")
        return
    status = job.get("status")
    if len(matches) > 1:
        mark(L.UNKNOWN, why="several_documents_share_the_name", job_status=status)
    elif status == "completed":
        if matches:
            mark(L.INDEXED, document_id=matches[0].get("document_id"))
        else:
            mark(L.ABSENT_AFTER_INDEX)
    elif matches and matches[0].get("document_id") == _expected_id(source):
        # The job ended badly after it had finished this file: what it finished is kept.
        mark(L.INDEXED, document_id=matches[0].get("document_id"), job_status=status)
    else:
        mark(L.JOB_FAILED, job_status=status, job_error=_short(job.get("error")))


def _settle_or_leave(ctx: Context, source: dict[str, Any], job_id: int, job: dict[str, Any]) -> None:
    """Record what a finished job made. When Clio cannot be read just then, the
    row keeps its job id and the stage stops: the next run asks the job again."""
    try:
        _settle(ctx, source, job)
    except ClientError as error:
        if isinstance(error, ApiError) and error.status in (401, 403):
            raise StageError(str(error), error.as_detail()) from None
        if in_passing(error):
            raise _Stop(f"job {job_id} ended, and Clio could not be read to see what it made; "
                        "the next run reads it again") from None
        detail = error.as_detail() if isinstance(error, ApiError) else {"why": "listing_unreadable"}
        ctx.ledger.set_state(source["run_id"], source["source_id"], L.UNKNOWN, detail=detail)


def _expected_id(row: dict[str, Any]) -> str:
    return row["content_sha256"][:DOCUMENT_ID_HEX]


def _listed_as_expected(ctx: Context, row: dict[str, Any]) -> bool:
    """Is exactly one document listed under the source's name, holding the bytes that were sent?"""
    try:
        matches = find_by_name(ctx.client, ctx.config.collection_id, row["upload_name"])
    except ListingChanged:
        return False
    return len(matches) == 1 and matches[0].get("document_id") == _expected_id(row)


def _reconcile(ctx: Context, row: dict[str, Any]) -> None:
    """An upload whose job id was never learnt, or no longer answers.

    Clio has no list of jobs for an app to read, so the only evidence is the
    document itself. It is looked for over a bounded window. Found: the upload
    landed. Not found: it may still be waiting, may have failed, or may never
    have arrived, and nothing here can tell which. The source is left for a
    person, and nothing is sent again.
    """
    deadline = ctx.now() + ctx.config.reconcile_window
    interval = ctx.config.poll_interval
    while True:
        try:
            found = _listed_as_expected(ctx, row)
        except ApiError as error:
            if error.status in (401, 403):
                raise StageError(str(error), error.as_detail()) from None
            found = False
        except ClientError:
            found = False
        if found:
            ctx.ledger.set_state(row["run_id"], row["source_id"], L.INDEXED, document_id=_expected_id(row),
                                 detail={"reconciled": "found_in_listing"})
            log.info("%s: found in the listing; the upload had landed", row["source_id"])
            return
        if ctx.now() + interval > deadline:
            break
        ctx.sleep(interval)
        interval = min(interval * 2, ctx.config.poll_max_interval)
    ctx.ledger.set_state(row["run_id"], row["source_id"], L.NEEDS_RECONCILIATION,
                         detail={"why": row["detail"].get("why") or (
                             "job_no_longer_answers" if row["job_id"] else "answer_never_recorded"),
                                 "looked_until": L.utc_now()})
    log.warning("%s: could not be settled by reading; left for a person", row["source_id"])


def _resume(ctx: Context, row: dict[str, Any]) -> None:
    """Carry an unfinished upload forward from wherever it stopped. Never sends anything."""
    state = row["state"]
    if state in (L.SUBMITTED, L.INGEST_TIMEOUT) and row["job_id"]:
        try:
            job = _wait_for_job(ctx, row["job_id"])
        except ApiError as error:
            if error.status in (401, 403):
                raise StageError(str(error), error.as_detail()) from None
            _reconcile(ctx, row)      # Clio no longer answers for that job
            return
        if job is None:
            ctx.ledger.set_state(row["run_id"], row["source_id"], L.INGEST_TIMEOUT,
                                 detail={"waited_seconds": ctx.config.job_deadline})
            raise _Stop(f"job {row['job_id']} is still not finished; it was left running")
        _settle_or_leave(ctx, row, row["job_id"], job)
    elif state in (L.SUBMITTING, L.SUBMITTED, L.INGEST_TIMEOUT, L.NEEDS_RECONCILIATION, L.UNKNOWN):
        _reconcile(ctx, row)
    elif state == L.VERSION_UNCONFIRMED:
        try:
            if _listed_as_expected(ctx, row):
                ctx.ledger.set_state(row["run_id"], row["source_id"], L.INDEXED, document_id=_expected_id(row))
        except ClientError:
            pass
    # ``indexed`` and ``not_retrievable`` are already in Clio: the verify stage takes them.


def _finish_earlier_work(ctx: Context) -> None:
    """Before anything is planned or sent: settle what earlier runs left unfinished.

    The same bytes: the earlier upload becomes this run's own row and is carried
    on from there. Different bytes (the file was edited meanwhile): the earlier
    upload is settled where it is, and while its end is still unknown the new
    version is not sent on top of it.
    """
    ledger, run_id = ctx.ledger, ctx.run_id
    for row in ledger.sources(run_id):
        if row["state"] in L.OPEN_STATES and row["carried_from"] is None:
            _resume(ctx, row)         # this stage is being run again for the same run
    for row in ledger.sources(run_id, L.SNAPSHOTTED):
        source_id = row["source_id"]
        earlier = ledger.open_row(source_id, exclude_run=run_id)
        if earlier is None:
            continue
        log.info("%s: run %s left it %s", source_id, earlier["run_id"], earlier["state"])
        if earlier["content_sha256"] == row["content_sha256"]:
            ledger.adopt(run_id, earlier)
            _resume(ctx, ledger.get_source(run_id, source_id))
            continue
        _resume(ctx, earlier)
        settled = ledger.get_source(earlier["run_id"], source_id)
        if settled["state"] in (L.INDEXED, L.NOT_RETRIEVABLE):
            verify_row(ctx, settled)
            settled = ledger.get_source(earlier["run_id"], source_id)
        if settled["state"] in _END_UNKNOWN:
            ledger.set_state(run_id, source_id, settled["state"], carried_from=earlier["run_id"], detail={
                "waiting_on_sha256": earlier["content_sha256"], "waiting_on_run": earlier["run_id"]})
        elif settled["state"] in L.OPEN_STATES:
            # Its job is over and what it made is in Clio, unproven. Nothing is in flight, so the
            # edited file is sent, and replaces that document under the same name.
            ledger.set_state(earlier["run_id"], source_id, L.SUPERSEDED, detail={"superseded_by_run": run_id})


def _plan(ctx: Context) -> dict[str, int]:
    """Decide, for each source not yet dealt with, whether anything needs sending.

    Unchanged and proven: nothing is sent, once its document is seen to be still
    listed. The same bytes that already met an end they would meet again: that
    end is carried forward. The same bytes as another source: one upload carries
    both. Everything else is left ``snapshotted``, to be uploaded.
    """
    ledger, run_id = ctx.ledger, ctx.run_id
    unchanged: list[tuple[dict[str, Any], dict[str, Any]]] = []
    pending: list[tuple[dict[str, Any], Optional[dict[str, Any]]]] = []   # a row, and the end to carry if any
    counts = {"current": 0, "drifted": 0, "carried": 0, "duplicates": 0}

    # content hash -> the source whose document carries it. An upload taken over from an
    # earlier run carries its bytes as much as one sent in this run does.
    holders: dict[str, str] = {}
    for row in ledger.sources(run_id):
        if row["state"] in L.OPEN_STATES and row["content_sha256"]:
            holders.setdefault(row["content_sha256"], row["source_id"])

    for row in ledger.sources(run_id, L.SNAPSHOTTED):
        record = ledger.source_record(row["source_id"])
        if record is not None and record["resubmit"]:
            pending.append((row, None))
            continue
        if record is not None and record["current_sha256"] == row["content_sha256"]:
            unchanged.append((row, record))
            continue
        last = ledger.last_attempt(row["source_id"], exclude_run=run_id)
        repeats = (last is not None and last["state"] in L.REPEATING_FAILURES
                   and last["content_sha256"] == row["content_sha256"])
        pending.append((row, last if repeats else None))

    listed: dict[str, list[str]] = {}
    if unchanged or any(last is not None and last["state"] == L.ABSENT_AFTER_INDEX for _, last in pending):
        try:
            listed = list_all(ctx.client, ctx.config.collection_id)
        except ListingChanged:
            raise _Stop("the collection kept changing while it was being listed; nothing was sent") from None
    if unchanged:
        for row, record in unchanged:
            ids = listed.get(row["upload_name"], [])
            if ids == [record["current_document_id"]]:
                ledger.set_state(run_id, row["source_id"], L.CURRENT, document_id=record["current_document_id"],
                                 detail={"verified_in_run": record["current_run_id"]})
                holders[row["content_sha256"]] = row["source_id"]
                counts["current"] += 1
            else:
                # Someone removed or replaced it in Clio. Reported; put back only when a person asks.
                ledger.set_state(run_id, row["source_id"], L.DRIFTED, detail={
                    "expected_document_id": record["current_document_id"], "listed_under_the_name": len(ids)})
                counts["drifted"] += 1

    for row, last in pending:
        primary = holders.get(row["content_sha256"], row["source_id"])
        if primary != row["source_id"]:
            # Clio keeps each file's bytes once and would refuse the second name.
            ledger.set_state(run_id, row["source_id"], L.DUPLICATE_OF, detail={"primary": primary})
            counts["duplicates"] += 1
        elif (last is not None and last["state"] == L.ABSENT_AFTER_INDEX
              and listed.get(row["upload_name"], []) == [_expected_id(row)]):
            # Nothing was listed when its job ended (held for review, perhaps) and it is listed now.
            ledger.set_state(run_id, row["source_id"], L.INDEXED, document_id=_expected_id(row),
                             detail={"listed_since_run": last["run_id"]})
            holders[row["content_sha256"]] = row["source_id"]
        elif last is not None:
            ledger.set_state(run_id, row["source_id"], last["state"], carried_from=last["run_id"],
                             detail={**last["detail"], "carried_from_run": last["run_id"]})
            counts["carried"] += 1
        else:
            holders[row["content_sha256"]] = row["source_id"]       # left snapshotted: it is sent
    return counts


def ingest_and_wait(ctx: Context) -> tuple[str, dict[str, Any]]:
    uploaded = 0
    planned: dict[str, int] = {}
    try:
        _finish_earlier_work(ctx)
        planned = _plan(ctx)
        for source in ctx.ledger.sources(ctx.run_id, L.SNAPSHOTTED):
            job_id = _upload(ctx, source)
            if job_id is None:
                continue
            uploaded += 1
            try:
                job = _wait_for_job(ctx, job_id)
            except ApiError as error:
                if error.status in (401, 403):
                    raise StageError(str(error), error.as_detail()) from None
                # The job id no longer answers: nothing can be said about the source.
                ctx.ledger.set_state(ctx.run_id, source["source_id"], L.UNKNOWN, detail=error.as_detail())
                continue
            if job is None:
                ctx.ledger.set_state(ctx.run_id, source["source_id"], L.INGEST_TIMEOUT,
                                     detail={"waited_seconds": ctx.config.job_deadline})
                raise _Stop(f"job {job_id} did not finish within the deadline; it was left running")
            _settle_or_leave(ctx, source, job_id, job)
    except _Stop as stop:
        log.warning("ingest stopped: %s", stop.why)
        return "stopped", {"uploaded": uploaded, **planned, "message": stop.why}
    return "ok", {"uploaded": uploaded, **planned}
