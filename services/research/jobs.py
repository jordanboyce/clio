"""Background research jobs: analyze, assess or brief many papers unattended.

"Prepare reviews while I sleep": a job is submitted with the papers, the
question and the model, and works through them one at a time on a worker
thread while the researcher does something else. Progress, per-paper
failures and the results land in the collection's ``research_jobs`` /
``research_briefs`` / ``research_assessments`` tables, so they are waiting
when the researcher comes back (the Research tab's review queue).

The model provider is built from the submitting request (its key, its
model) and held in memory for the job's lifetime only; it is never written
down. Like index jobs, research jobs do not survive a restart: a job the
process no longer knows is reported failed with the reason, and finished
papers keep their results. ``not_before`` lets a job wait for a quiet hour.

A job ends in one of four states (``FINISHED``): ``done`` (every paper
worked), ``done_with_errors`` (some worked, some failed: ``failed`` and
``errors`` say which), ``failed`` (none worked, a budget stop, or a crash)
and ``cancelled``. Every job row also carries ``finished``, so a client
that only knows the older states can still tell a job has ended.
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import config
from services.research.store import ResearchStore, now_iso

logger = logging.getLogger(__name__)

# "resolve" (R7): one entry per reference, looked up in the catalogues.
KINDS = ("analyze", "assess", "brief", "resolve")
ACTIVE = ("queued", "running")
FINISHED = ("done", "done_with_errors", "failed", "cancelled")
MAX_DELAY_HOURS = 48
RESTART_REASON = "Stopped: the server restarted while this job was running."


class JobCancelled(Exception):
    """Raised by a worker when Stop was pressed mid-document."""


@dataclass
class _LiveJob:
    job_id: str
    collection_id: str
    kind: str = ""
    document_ids: frozenset = field(default_factory=frozenset)
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None


_live: Dict[str, _LiveJob] = {}
_live_lock = threading.Lock()
_slots: Optional[threading.BoundedSemaphore] = None
_analyze_slots_sem: Optional[threading.BoundedSemaphore] = None
_slots_lock = threading.Lock()


def _job_slots(kind: str = "") -> threading.BoundedSemaphore:
    """Model-free ``analyze`` jobs get their own slot pool so an overnight LLM
    review or screening job never starves fast metadata extraction."""
    global _slots, _analyze_slots_sem
    with _slots_lock:
        limit = max(1, int(getattr(config.settings, "library_max_concurrent_jobs", 1) or 1))
        if kind == "analyze":
            if _analyze_slots_sem is None:
                _analyze_slots_sem = threading.BoundedSemaphore(limit)
            return _analyze_slots_sem
        if _slots is None:
            _slots = threading.BoundedSemaphore(limit)
        return _slots


def _safe_update_job(store: ResearchStore, job_id: str, **fields: Any) -> None:
    try:
        store.update_job(job_id, **fields)
    except Exception as exc:  # noqa: BLE001 - collection may have been deleted mid-job
        logger.debug("Could not update research job %s (%s): %s", job_id, fields.get("status"), exc)


def is_live(job_id: str) -> bool:
    with _live_lock:
        return job_id in _live


def active_job_ids(collection_id: str, kind: Optional[str] = None) -> List[str]:
    """Live (queued or running) job ids in ``collection_id``, optionally filtered by ``kind``."""
    with _live_lock:
        return [
            j.job_id for j in _live.values()
            if j.collection_id == collection_id and (kind is None or j.kind == kind) and not j.cancel.is_set()
        ]


def active_document_ids(collection_id: str, kind: str) -> set:
    """Document ids already queued or running in an active ``kind`` job for ``collection_id``."""
    out = set()
    with _live_lock:
        for job in _live.values():
            if job.collection_id == collection_id and job.kind == kind and not job.cancel.is_set():
                out.update(job.document_ids)
    return out


def reconcile(store: ResearchStore) -> None:
    """Mark jobs this process is not running as failed (they died with an
    earlier process)."""
    for job in store.list_jobs(limit=200):
        if job["status"] in ("queued", "running") and not is_live(job["job_id"]):
            _safe_update_job(store, job["job_id"], status="failed", finished_at=now_iso(), current=RESTART_REASON)


def list_jobs(store: ResearchStore, limit: int = 50) -> List[dict]:
    reconcile(store)
    return store.list_jobs(limit=limit)


def max_documents() -> int:
    """How many papers one job may cover."""
    return max(1, int(getattr(config.settings, "library_max_job_documents", 200) or 200))


def final_status(done: int, failed: int) -> str:
    """The state a job that worked through its papers ends in."""
    if not failed:
        return "done"
    return "done_with_errors" if done else "failed"


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def start_job(
    *,
    collection_id: str,
    store: ResearchStore,
    kind: str,
    documents: List[dict],
    work: Callable[[dict, str], Any],
    params: Dict[str, Any],
    created_by: Optional[str] = None,
    finish: Optional[Callable[[], None]] = None,
    not_before: Optional[str] = None,
    budget_check: Optional[Callable[[], Optional[str]]] = None,
) -> dict:
    """Queue ``work(document, job_id)`` for each document on a background thread.

    ``work`` raises to record a per-paper failure; the job carries on with
    the next paper. ``work`` may raise :class:`JobCancelled` when Stop was
    pressed mid-document. ``finish`` runs once after the last paper (e.g.
    library matching after an analyze batch). ``budget_check`` returns a
    message to stop the job early (the user's daily token budget ran out)."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    limit = max_documents()
    if len(documents) > limit:
        raise ValueError(f"A job may cover at most {limit} papers; select fewer.")
    try:
        start_at = _parse_time(not_before)
    except ValueError as exc:
        raise ValueError(f"not_before is not a date and time: {not_before!r}") from exc
    if start_at and (start_at - datetime.now(timezone.utc)).total_seconds() > MAX_DELAY_HOURS * 3600:
        raise ValueError(f"A job can be scheduled at most {MAX_DELAY_HOURS} hours ahead.")
    job_id = uuid.uuid4().hex[:12]
    doc_ids = [d["document_id"] for d in documents]
    job_params = {**params, "document_ids": doc_ids}
    if start_at:
        job_params["not_before"] = start_at.isoformat(timespec="minutes")
    live = _LiveJob(job_id=job_id, collection_id=collection_id, kind=kind, document_ids=frozenset(doc_ids))
    # Registered before the row exists, so a concurrent listing never
    # mistakes the new job for one an earlier process left behind.
    with _live_lock:
        _live[job_id] = live
    try:
        job = store.create_job(job_id, kind, job_params, total=len(documents), created_by=created_by)
    except Exception:
        with _live_lock:
            _live.pop(job_id, None)
        raise

    def run() -> None:
        errors: List[dict] = []
        done = failed = 0
        try:
            if start_at and start_at > datetime.now(timezone.utc):
                _safe_update_job(store, job_id, current=f"Waiting until {start_at.isoformat(timespec='minutes')}")
                while (remaining := (start_at - datetime.now(timezone.utc)).total_seconds()) > 0:
                    if live.cancel.wait(timeout=min(remaining, 10)):
                        _safe_update_job(store, job_id, status="cancelled", finished_at=now_iso(), current=None)
                        return
            _safe_update_job(store, job_id, current="Waiting for another Library job to finish")
            slots = _job_slots(kind)
            while not slots.acquire(timeout=1.0):
                if live.cancel.is_set():
                    _safe_update_job(store, job_id, status="cancelled", finished_at=now_iso(), current=None)
                    return
            try:
                _safe_update_job(store, job_id, status="running", started_at=now_iso(), current=None)
                for doc in documents:
                    if live.cancel.is_set():
                        _safe_update_job(store, job_id, status="cancelled", finished_at=now_iso(), current=None,
                                         done=done, failed=failed, errors=errors)
                        return
                    if budget_check:
                        stop = budget_check()
                        if stop:
                            errors.append({"document_id": None, "filename": None, "error": stop})
                            _safe_update_job(store, job_id, status="failed", finished_at=now_iso(), current=stop,
                                             done=done, failed=failed, errors=errors)
                            return
                    _safe_update_job(store, job_id, current=doc.get("filename") or doc["document_id"])
                    try:
                        work(doc, job_id)
                        done += 1
                    except JobCancelled:
                        _safe_update_job(store, job_id, status="cancelled", finished_at=now_iso(), current=None,
                                         done=done, failed=failed, errors=errors)
                        return
                    except Exception as exc:  # noqa: BLE001 - one paper never sinks the batch
                        failed += 1
                        logger.warning("Research %s job %s: %s failed: %s", kind, job_id,
                                       doc.get("filename"), exc)
                        errors.append({"document_id": doc["document_id"], "filename": doc.get("filename"),
                                       "error": str(exc)[:300] or exc.__class__.__name__})
                    _safe_update_job(store, job_id, done=done, failed=failed, errors=errors)
                if live.cancel.is_set():
                    _safe_update_job(store, job_id, status="cancelled", finished_at=now_iso(), current=None,
                                     done=done, failed=failed, errors=errors)
                    return
                if finish:
                    try:
                        finish()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Research job %s finishing step failed: %s", job_id, exc)
                        # Not silent: the papers worked, but the last step did not.
                        failed_step = f"The finishing step failed: {str(exc)[:240] or exc.__class__.__name__}"
                        errors.append({"document_id": None, "filename": None, "error": failed_step})
                status = final_status(done, failed)
                if status == "done" and any(e.get("document_id") is None for e in errors):
                    status = "done_with_errors"
                _safe_update_job(store, job_id, status=status, finished_at=now_iso(), current=None,
                                 done=done, failed=failed, errors=errors)
            finally:
                slots.release()
        except Exception as exc:  # noqa: BLE001 - the job row must not stay "running"
            logger.exception("Research job %s crashed", job_id)
            from services import ops_counters

            ops_counters.incr("jobs_failed", "library")
            _safe_update_job(store, job_id, status="failed", finished_at=now_iso(), current=str(exc)[:300])
        finally:
            with _live_lock:
                _live.pop(job_id, None)

    thread = threading.Thread(target=run, name=f"research-{kind}-{job_id}", daemon=True)
    live.thread = thread
    thread.start()
    return job


def is_cancelled(job_id: str) -> bool:
    """Whether Stop was pressed on a job that is still running."""
    with _live_lock:
        live = _live.get(job_id)
    return bool(live and live.cancel.is_set())


def cancel_job(store: ResearchStore, job_id: str) -> bool:
    with _live_lock:
        live = _live.get(job_id)
    if live is None:
        job = store.get_job(job_id)
        if job and job["status"] in ("queued", "running"):
            _safe_update_job(store, job_id, status="failed", finished_at=now_iso(), current=RESTART_REASON)
        return False
    live.cancel.set()
    return True


def remove_job(store: ResearchStore, job_id: str) -> bool:
    """Drop a finished job from the list. False when it is still waiting or
    running (stop it first) or is not there. What the job wrote stays."""
    reconcile(store)
    return store.delete_job(job_id)


def clear_finished(store: ResearchStore) -> int:
    """Drop every finished job from the list; waiting and running ones stay."""
    reconcile(store)
    return store.delete_finished_jobs()


def wait_for(job_id: str, timeout: float = 30.0) -> None:
    """Block until a job's thread ends (tests, and the shutdown hook)."""
    with _live_lock:
        live = _live.get(job_id)
    if live and live.thread:
        live.thread.join(timeout)


def request_shutdown(timeout: float = 5.0) -> None:
    """Cancel all active Library jobs and wait briefly for threads to drain."""
    with _live_lock:
        active = list(_live.values())
    for job in active:
        job.cancel.set()
    if not active:
        return
    per_thread = max(0.2, timeout / max(len(active), 1))
    for job in active:
        if job.thread and job.thread.is_alive():
            job.thread.join(timeout=per_thread)
