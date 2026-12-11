"""Background upload service for processing large files in a separate thread.

Handles:
- File staging
- Background document indexing (in separate thread that survives page refreshes)
- Progress tracking via upload_jobs table
- Real-time progress events via SSE (v4.0)
"""

import logging
import os
import tempfile
import threading
import shutil
import json
import queue
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import List, Optional, Dict, Callable, Any, Tuple
from services.clock import utcnow
from dataclasses import dataclass, field, asdict
from enum import Enum

from config import settings
from services import audit, git_source, ops_counters, pasted_text, source_changes, storage_quota
from services.app_database import app_db
from services.indexer_manager import indexer_manager
from services.collection_locks import collection_write_lock
from services.collection_service import collection_service
from services.indexing import ChunkBatcher
from services.embedder import EmbeddingDimensionMismatch, EmbeddingUnavailable, ensure_embedding_ready
from services.link_fetcher import fetch_link

logger = logging.getLogger(__name__)

# How many file names of each kind a job keeps under nothing_to_index.
_NOTHING_EXAMPLES = 25

# Long enough for a large transfer, whose job is only submitted when it ends.
STAGED_UPLOAD_MAX_AGE_SECONDS = 24 * 60 * 60

# Periodic FAISS durability checkpoints during long bulk jobs so a crash or
# OOM mid-job does not lose all vectors persisted to SQLite so far.
CHECKPOINT_CHUNKS = 1000
CHECKPOINT_SECONDS = 30.0
# How often _process_bulk_job checks cancellation while awaiting an extraction
# future, and the total cap spent waiting for in-flight futures on cancel.
FUTURE_POLL_SECONDS = 0.5
CANCEL_DRAIN_SECONDS = 5.0

# What a job needs to run again after a restart is kept on its row (E7): the
# kind and the arguments. A job over this many files keeps none, rather than
# a multi-megabyte row; it can still be started again from its source.
RERUN_SPEC_MAX_ITEMS = 20_000
INTERRUPTED_REASON = ("Interrupted - the server restarted while this job was running. "
                      "What it finished is kept; run it again to do the rest.")
STALLED_REASON = ("Stopped: this job made no progress for {minutes} minutes. What it finished "
                  "is kept; run it again to do the rest.")


def new_staged_path(collection_id: str, filename: str) -> Path:
    """A private place for a file to wait until it is indexed, under its real name.

    It takes that name in the library only then (``_install_staged``), so a file
    that fails or is refused leaves what is there alone.
    """
    staging = collection_service.get_staging_path(collection_id)
    staging.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=staging)) / filename


def _is_staged(collection_id: str, path: Path) -> bool:
    """Whether ``path`` is an upload waiting in a staging folder: this collection's or any other.

    A file in any staging folder is an upload on its way into the library and
    is never a file to refer to where it lies: the folder is temporary, and
    is cleared a day later or at the next start. Asking only about this
    collection's folder is what turned an upload staged under another
    collection into a reference to a copy that was then deleted.
    """
    resolved = Path(path).resolve()
    if resolved.parent.parent == collection_service.get_staging_path(collection_id).resolve():
        return True
    staging = resolved.parent.parent
    return staging.name == ".staged" and staging.parent.parent == collection_service.base_dir.resolve()


def _install_staged(indexer, document_id: str, staged: Path, documents_dir: Path) -> None:
    """Move an indexed file to its name, unless its row was replaced or deleted meanwhile."""
    try:
        if not indexer.vector_store.metadata_store.get_document_info(document_id):
            return
        try:
            os.replace(staged, documents_dir / staged.name)
        except OSError:
            indexer.delete_document(document_id)
            raise
    finally:
        shutil.rmtree(staged.parent, ignore_errors=True)


def _remove_staged(collection_id: str, paths: List[str]) -> None:
    """Drop the uploads among these paths. Those a job indexed have moved out already."""
    for path in map(Path, paths):
        if _is_staged(collection_id, path):
            shutil.rmtree(path.parent, ignore_errors=True)


def _claim_stored_path(documents_dir: Path, filename: str) -> Path:
    """An unused name in the library, created empty so that nothing else can take it.

    A taken name gets a counter. A file there may belong to another source, and
    its writer may be an agent or a worker of this same job, so writing over it
    would leave that source's row describing bytes that are gone.
    """
    wanted = documents_dir / filename
    candidate = wanted
    counter = 0
    while True:
        try:
            candidate.open("xb").close()
            return candidate
        except FileExistsError:
            counter += 1
            candidate = documents_dir / f"{wanted.stem}_{counter}{wanted.suffix}"


class UploadPhase(str, Enum):
    """Upload processing phases for granular progress tracking."""

    PENDING = "pending"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    SAVING = "saving"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class ProgressEvent:
    """Real-time progress event for SSE streaming."""

    job_id: int
    event_type: str  # phase_start, phase_progress, file_complete, job_complete, error
    phase: str
    current_file: Optional[str] = None
    file_index: int = 0
    total_files: int = 0
    phase_progress: int = 0  # 0-100 within phase
    phase_detail: Optional[str] = None
    chunks_processed: int = 0
    chunks_total: int = 0
    overall_percent: float = 0.0
    error: Optional[str] = None
    timestamp: str = field(default_factory=lambda: utcnow().isoformat())

    def to_sse(self) -> str:
        """Format as SSE event string."""
        data = json.dumps(asdict(self))
        return f"event: {self.event_type}\ndata: {data}\n\n"


@dataclass
class _BulkFileWork:
    """One file in a bulk index job, with job-type-specific hooks.

    stage() runs in an extraction worker thread and must return the path to
    index (copying into the library first when the job requires it).
    finalize(indexer, doc_metadata) runs after the document is persisted;
    cleanup() runs when the file fails (e.g. to remove a staged copy).
    """

    display_name: str
    stage: Callable[[], Path]
    finalize: Optional[Callable[[Any, Any], None]] = None
    cleanup: Optional[Callable[[], None]] = None
    # Bytes of the source, known before staging so the storage cap can refuse
    # the file without copying it; held_bytes is the reservation taken
    # against the cap until the row commits or the file fails.
    size_bytes: int = 0
    # A browser upload waiting in the staging folder: kept after a failure,
    # so the failure can offer Retry (U2) without asking for the file again.
    staged_source: Optional[Path] = None
    # Set when the file failed and its staged copy is kept for that Retry;
    # the stale-upload sweep removes it if nobody retries.
    keep_for_retry: bool = False
    # For a picture in a folder index: whether a document points at it, and
    # the line that does (services/picture_references.py). None: no opinion.
    picture_hint: Optional[Any] = None
    held_bytes: int = 0
    # Matches the item entry in rerun_spec["items"] so completed/skipped items
    # are checkpointed in rerun_spec["completed"] and skipped on resume/rerun.
    item_key: Optional[str] = None


@dataclass
class _QueuedJob:
    """A job that has a row and a plan but has not been given a thread yet.

    Indexing used to refuse a second job for a collection with a 409 and
    leave the caller to retry by hand, which is why adding a folder right
    after adding files so often looked broken. Jobs now wait their turn
    here instead: FIFO, at most one running per collection, and never more
    than ``MAX_CONCURRENT_INDEX_JOBS`` running at once.
    """

    job_id: int
    collection_id: str
    target: Callable[..., None]
    args: tuple
    # Needs no embedding, so it neither waits for nor counts against
    # MAX_CONCURRENT_INDEX_JOBS. Still one job per collection, in order: a
    # delete running beside an upload into the same collection is the race
    # the per-collection rule exists to prevent.
    light: bool = False
    # What to give back if it is cancelled before it starts.
    on_cancel: Optional[Callable[[], None]] = None


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


@dataclass
class FolderScan:
    """What a folder scan picked up: the files to index, and how many were
    left out because nothing can index them (unsupported name, over the
    size limit)."""
    files: List[str]
    skipped_unsupported: int = 0

    def __iter__(self):
        return iter(self.files)

    def __len__(self) -> int:
        return len(self.files)


class RepoIndexResult(tuple):
    """``(job_id, files_found, skipped_unchanged)`` as before, so callers
    that unpack three values keep working; ``skipped_unsupported`` rides
    along as an attribute."""

    skipped_unsupported: int

    def __new__(cls, job_id: Optional[int], files_found: int, skipped_unchanged: int,
                skipped_unsupported: int = 0):
        self = super().__new__(cls, (job_id, files_found, skipped_unchanged))
        self.skipped_unsupported = skipped_unsupported
        return self

    @property
    def job_id(self) -> Optional[int]:
        return self[0]

    @property
    def files_found(self) -> int:
        return self[1]

    @property
    def skipped_unchanged(self) -> int:
        return self[2]


class UploadService:
    """Manages background document upload and indexing.

    Uses threading to ensure uploads continue even when the client
    disconnects or refreshes the page.

    v4.0: Adds real-time progress events via SSE.
    """

    # A waiting list this long means something is submitting in a loop; past
    # here we refuse rather than accept work we will not get to.
    MAX_QUEUED_JOBS = 50

    # adopt_misfiled_uploads has run in this process (once is enough).
    _misfiled_uploads_checked = False

    def __init__(self):
        self._active_threads: Dict[int, threading.Thread] = {}
        # job_id -> collection_id for every job currently holding a thread,
        # so the dispatcher can keep one running job per collection without
        # a database round trip.
        self._active_collections: Dict[int, str] = {}
        self._active_light: set = set()  # running jobs outside the concurrency cap
        self._queue: deque = deque()  # _QueuedJob, FIFO
        self._lock = threading.Lock()
        # SSE event queues per job (for real-time streaming)
        self._event_queues: Dict[int, List[queue.Queue]] = {}
        self._queues_lock = threading.Lock()
        # Cancellation flags
        self._cancel_flags: Dict[int, bool] = {}
        # Jobs forcefully failed by the stall watchdog; if their thread wakes
        # up later it must not overwrite the failed DB row.
        self._stalled_jobs: set = set()
        # Jobs asked to stop because the process is shutting down (marked
        # interrupted/failed rather than user-cancelled so they stay runnable).
        self._shutdown_jobs: set = set()
        self._shutting_down = False
        # job_id -> monotonic time of its last progress, for running jobs:
        # the stall watchdog stops one that goes quiet (check_stalled_jobs).
        self._last_progress: Dict[int, float] = {}
        self._watchdog: Optional[threading.Thread] = None
        self._checkpoint_lock = threading.Lock()

    def active_job_count(self) -> int:
        with self._lock:
            return len(self._active_threads)

    def queued_job_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def queue_position(self, job_id: int) -> Optional[int]:
        """1-based place in line, or None if the job is not waiting."""
        with self._lock:
            for position, queued in enumerate(self._queue, 1):
                if queued.job_id == job_id:
                    return position
        return None

    def _is_stalled(self, job_id: int) -> bool:
        with self._lock:
            return job_id in self._stalled_jobs

    def _is_shutdown_stop(self, job_id: int) -> bool:
        with self._lock:
            return job_id in self._shutdown_jobs

    def request_shutdown(self, timeout: float = 5.0) -> None:
        """Stop dispatching queued jobs and ask running ones to checkpoint and exit.

        Called during application shutdown before ``indexer_manager.save_all()``
        so active worker threads flush their progress instead of being cut off
        mid-write or keeping the process alive indefinitely. Pending jobs stay
        ``pending`` in the database and are re-queued on next startup by
        ``recover_orphaned_jobs()``.
        """
        with self._lock:
            self._shutting_down = True
            # Drop waiting jobs from memory so finishing threads cannot start
            # them during shutdown; their DB rows stay pending for next start.
            self._queue.clear()
            running = list(self._active_threads.items())
            for jid, _ in running:
                self._cancel_flags[jid] = True
                self._shutdown_jobs.add(jid)
        try:
            if not running:
                return
            logger.info(f"Waiting up to {timeout:.1f}s for {len(running)} active index job(s) to checkpoint...")
            deadline = time.monotonic() + max(0.0, float(timeout))
            for jid, thread in running:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                thread.join(timeout=remaining)
                if thread.is_alive():
                    logger.warning(f"Index job {jid} did not finish within shutdown timeout")
        finally:
            with self._lock:
                self._shutting_down = False

    def _check_queue_capacity(self) -> None:
        """Refuse submission only when the waiting list itself is full.

        Every job funnels through one embedding lock, so running many at
        once just shuffles the queue while starving live search — the
        concurrency cap lives in the dispatcher instead, which holds extra
        jobs back rather than rejecting them. Raises RuntimeError, which
        the routers already translate to an HTTP conflict.
        """
        with self._lock:
            waiting = len(self._queue)
        if waiting >= self.MAX_QUEUED_JOBS:
            raise RuntimeError(
                f"{waiting} indexing jobs are already waiting to run. "
                "Wait for the queue to drain before adding more."
            )

    def _submit(self, job: _QueuedJob) -> None:
        """Put a job on the queue and start it if a slot is free."""
        with self._lock:
            self._cancel_flags.setdefault(job.job_id, False)
            self._queue.append(job)
        self._start_watchdog()
        self._dispatch()

    # ── Stalled jobs (E7) ────────────────────────────────────────────────

    def _start_watchdog(self) -> None:
        if not settings.job_stall_timeout_seconds:
            return
        with self._lock:
            if self._watchdog is not None and self._watchdog.is_alive():
                return
            # Not "index-job-...": that prefix names the job threads themselves.
            self._watchdog = threading.Thread(target=self._watch_for_stalls, name="clio-stall-watchdog",
                                              daemon=True)
            self._watchdog.start()

    def _watch_for_stalls(self) -> None:
        while True:
            if self._shutting_down:
                return
            timeout = int(settings.job_stall_timeout_seconds or 0)
            if not timeout:
                return
            time.sleep(max(5.0, min(60.0, timeout / 4)))
            if self._shutting_down:
                return
            try:
                self.check_stalled_jobs()
            except Exception as e:  # noqa: BLE001 - the watchdog must keep watching
                logger.warning(f"Could not check for stalled index jobs: {e}")

    def _note_progress(self, job_id: int) -> None:
        with self._lock:
            if job_id in self._active_threads:
                self._last_progress[job_id] = time.monotonic()

    def check_stalled_jobs(self, now: Optional[float] = None) -> List[int]:
        """Stop each running job quiet for longer than JOB_STALL_TIMEOUT_SECONDS.

        A thread cannot be killed, so the job is asked to stop (it does at
        its next file boundary, if it ever gets there), marked failed with
        what to do, and its place given up so its collection's queue moves.
        Returns the jobs it stopped.
        """
        timeout = int(settings.job_stall_timeout_seconds or 0)
        if not timeout:
            return []
        now = time.monotonic() if now is None else now
        with self._lock:
            stalled = [jid for jid in self._active_threads
                       if now - self._last_progress.get(jid, now) > timeout]
            for jid in stalled:
                self._cancel_flags[jid] = True
                self._stalled_jobs.add(jid)
                self._active_threads.pop(jid, None)
                self._active_collections.pop(jid, None)
                self._active_light.discard(jid)
                self._last_progress.pop(jid, None)
        reason = STALLED_REASON.format(minutes=max(1, round(timeout / 60)))
        for jid in stalled:
            logger.warning(f"Index job {jid} made no progress for {timeout}s; stopping it")
            ops_counters.incr("jobs_failed", "index")
            try:
                app_db.update_upload_job(jid, status="failed", error=reason, current_file=None)
            except Exception:
                logger.exception(f"Could not mark stalled job {jid} failed")
            self._broadcast_event(ProgressEvent(job_id=jid, event_type="job_error",
                                                phase=UploadPhase.FAILED.value, error=reason))
        if stalled:
            self._dispatch()
        return stalled

    # ── Running a job again (E7) ─────────────────────────────────────────

    @staticmethod
    def _save_rerun_spec(job_id: int, kind: str, collection_id: str, items: List[str],
                         uploaded_by: Optional[str], **options: Any) -> None:
        """Keep what it takes to run this job again on its row."""
        if len(items) > RERUN_SPEC_MAX_ITEMS:
            return
        spec = {"kind": kind, "collection_id": collection_id, "items": list(items),
                "uploaded_by": uploaded_by, **options}
        try:
            app_db.update_upload_job(job_id, rerun_spec=json.dumps(spec))
        except Exception as e:  # noqa: BLE001 - the job runs either way
            logger.warning(f"Could not record how to run job {job_id} again: {e}")

    @staticmethod
    def _rerun_spec(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        raw = job.get("rerun_spec")
        if not raw:
            return None
        try:
            spec = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return spec if isinstance(spec, dict) and spec.get("kind") in ("local", "repo", "link", "import") else None

    def checkpoint_item(self, job_id: int, item_key: str) -> None:
        """Record a finished/skipped item inside rerun_spec['completed'] so an
        interrupted batch auto-resumes or reruns from the remaining items
        without re-fetching or re-hashing already-indexed work. Never raises."""
        if not item_key:
            return
        with self._checkpoint_lock:
            try:
                job = app_db.get_upload_job(job_id)
                spec = self._rerun_spec(job) if job else None
                if spec is None:
                    return
                completed = list(spec.get("completed") or spec.get("completed_items") or [])
                if item_key in completed:
                    return
                completed.append(item_key)
                spec["completed"] = completed
                app_db.update_upload_job(job_id, rerun_spec=json.dumps(spec))
            except Exception as e:  # noqa: BLE001 - checkpointing must never fail indexing
                logger.warning(f"Could not checkpoint item for job {job_id}: {e}")

    @staticmethod
    def _remaining_items(spec: Dict[str, Any]) -> List[str]:
        """The uncheckpointed inputs still there: links/imports always, files only while they exist."""
        completed = {str(c) for c in (spec.get("completed") or spec.get("completed_items") or [])}
        items = [str(i) for i in (spec.get("items") or []) if str(i) not in completed]
        if spec["kind"] in ("link", "import"):
            return items
        return [i for i in items if Path(i).is_file()]

    def can_rerun(self, job: Dict[str, Any]) -> bool:
        """Offer "Run again"? Only for a finished job that did not complete,
        whose uncheckpointed inputs are (at least partly) still there."""
        if job.get("status") not in ("failed", "cancelled"):
            return False
        spec = self._rerun_spec(job)
        if spec is None:
            return False
        if spec["kind"] == "import":
            return bool(self._remaining_items(spec)) and app_db.get_collection(spec["collection_id"]) is not None
        return bool(self._remaining_items(spec))

    def _queued_job_from_spec(self, job_id: int, spec: Dict[str, Any], items: List[str]) -> _QueuedJob:
        collection_id = spec["collection_id"]
        uploaded_by = spec.get("uploaded_by")
        if spec["kind"] == "import":
            from services.collection_bundle import resume_import

            return _QueuedJob(job_id=job_id, collection_id=collection_id, target=resume_import,
                              args=(job_id, collection_id, spec.get("source_model")))
        if spec["kind"] == "local":
            return _QueuedJob(job_id=job_id, collection_id=collection_id, target=self._run_local_index,
                              args=(job_id, items, collection_id, bool(spec.get("copy_to_library")), uploaded_by,
                                    spec.get("source_decisions")),
                              on_cancel=lambda: _remove_staged(collection_id, items))
        if spec["kind"] == "repo":
            return _QueuedJob(job_id=job_id, collection_id=collection_id, target=self._run_repo_index,
                              args=(job_id, items, spec.get("repo_path") or "", collection_id, uploaded_by,
                                    bool(spec.get("all_pictures")), dict(spec.get("replaces") or {})))
        return _QueuedJob(job_id=job_id, collection_id=collection_id, target=self._run_link_index,
                          args=(job_id, items, collection_id, uploaded_by))

    def server_paths_of(self, job_id: int) -> List[str]:
        """The server paths running ``job_id`` again would read, other than
        browser uploads waiting in a collection's staging folder."""
        job = app_db.get_upload_job(job_id)
        spec = self._rerun_spec(job) if job else None
        if spec is None or spec["kind"] in ("link", "import"):
            return []
        if spec["kind"] == "repo":
            return [spec.get("repo_path") or ""]
        return [i for i in self._remaining_items(spec) if not _is_staged(spec["collection_id"], Path(i))]

    def rerun_job(self, job_id: int) -> int:
        """Start a new job that does what ``job_id`` did not finish.

        Items already checkpointed as completed are skipped immediately, and
        files already indexed are skipped by their bytes, so only the rest is
        extracted and embedded. Raises ValueError when there is nothing left.
        """
        job = app_db.get_upload_job(job_id)
        if not job or not self.can_rerun(job):
            raise ValueError("This job cannot be run again: what it read is no longer there.")
        spec = self._rerun_spec(job)
        items = self._remaining_items(spec)
        if spec["kind"] not in ("link", "import"):
            items, _unchanged, _ = self._split_unchanged(items, spec["collection_id"])
            if not items:
                raise ValueError("Nothing left to run: every file of that job is already in the collection.")
        self._check_queue_capacity()
        new_id = app_db.create_upload_job(spec["collection_id"], len(items),
                                          job_type=job.get("job_type") or "index")
        audit.record("document.index_job", actor=spec.get("uploaded_by"), collection_id=spec["collection_id"],
                     target=str(new_id), detail={"kind": spec["kind"], "files": len(items), "rerun_of": job_id})
        self._save_rerun_spec(
            new_id, spec["kind"], spec["collection_id"], items, spec.get("uploaded_by"),
            **{
                k: v for k, v in spec.items()
                if k not in ("kind", "collection_id", "items", "uploaded_by", "completed", "completed_items")
            },
        )
        self._submit(self._queued_job_from_spec(new_id, spec, items))
        logger.info(f"Running job {job_id} again as job {new_id}: {len(items)} item(s)")
        return new_id

    def _next_job(self) -> Optional[_QueuedJob]:
        """The first waiting job allowed to start. Call with the lock held.

        Skips collections with a job running, so a queue headed by a busy
        collection does not block jobs for other collections behind it, and
        anything behind a job of the same collection, so each collection's
        jobs run in the order they were asked for.
        """
        cap = max(0, int(settings.max_concurrent_index_jobs or 0))
        slot_free = not cap or len(self._active_threads) - len(self._active_light) < cap
        unavailable = set(self._active_collections.values())
        for job in self._queue:
            if job.collection_id in unavailable:
                continue
            if job.light or slot_free:
                return job
            unavailable.add(job.collection_id)
        return None

    def _dispatch(self) -> None:
        """Start as many waiting jobs as the caps allow."""
        while True:
            with self._lock:
                if self._shutting_down:
                    return
                picked = self._next_job()
                if picked is None:
                    return
                self._queue.remove(picked)
                waiting = len(self._queue)
                thread = threading.Thread(
                    target=self._run_job,
                    args=(picked,),
                    name=f"index-job-{picked.job_id}",
                    daemon=False,
                )
                self._active_threads[picked.job_id] = thread
                self._active_collections[picked.job_id] = picked.collection_id
                if picked.light:
                    self._active_light.add(picked.job_id)
            thread.start()
            logger.info(
                f"Started index job {picked.job_id} for collection "
                f"'{picked.collection_id}' ({waiting} still queued)"
            )

    def _run_job(self, job: _QueuedJob) -> None:
        """Thread body: run the job, then always free its slot and dispatch.

        The slot is released here rather than inside the pipeline so that a
        job which dies before the pipeline starts (a missing documents
        directory, say) cannot strand its collection permanently.
        """
        self._note_progress(job.job_id)
        try:
            job.target(*job.args)
        except Exception as e:
            if not self._is_stalled(job.job_id):
                logger.error(f"Index job {job.job_id} crashed: {e}", exc_info=True)
                ops_counters.incr("jobs_failed", "index")
                try:
                    app_db.update_upload_job(
                        job.job_id, status="failed", error=str(e), current_file=None
                    )
                except Exception:
                    logger.exception(f"Could not mark job {job.job_id} failed")
                self._broadcast_event(ProgressEvent(
                    job_id=job.job_id,
                    event_type="job_error",
                    phase=UploadPhase.FAILED.value,
                    error=str(e),
                ))
        finally:
            with self._lock:
                was_stalled = job.job_id in self._stalled_jobs
                self._stalled_jobs.discard(job.job_id)
                self._shutdown_jobs.discard(job.job_id)
                self._active_threads.pop(job.job_id, None)
                self._active_collections.pop(job.job_id, None)
                self._active_light.discard(job.job_id)
                self._cancel_flags.pop(job.job_id, None)
                self._last_progress.pop(job.job_id, None)
            if not was_stalled:
                self._dispatch()

    def recover_orphaned_jobs(self) -> Dict[str, int]:
        """Close out jobs the last process left mid-flight. Call once at startup.

        Upload jobs live in threads and reindex jobs in asyncio tasks;
        neither survives a restart, but their rows do. Until this ran, a
        restart mid-index left a job that showed as running forever in the
        drawer, and the guard that keeps one job per collection refused
        every future job for that collection.
        Since E7 a job keeps what it takes to run again. One that was still
        waiting for its turn is queued again as it was; one that was running
        is marked interrupted and offered "Run again", and the uploads staged
        for either are kept for that.
        """
        try:
            active = app_db.get_all_active_upload_jobs()
        except Exception as e:
            logger.error(f"Could not read the jobs the last process left: {e}")
            active = []
        requeue, completed_jobs, keep_staged = [], [], set()
        for job in active:
            spec = self._rerun_spec(job)
            if spec is None:
                continue
            items = self._remaining_items(spec)
            if spec["kind"] == "local":
                keep_staged |= {Path(i).parent for i in items if _is_staged(spec["collection_id"], Path(i))}
            has_checkpoint = bool(spec.get("completed") or spec.get("completed_items"))
            if job["status"] == "pending" and items:
                requeue.append((job["id"], spec, items))
            elif job["status"] == "running" and has_checkpoint:
                if items:
                    requeue.append((job["id"], spec, items))
                else:
                    completed_jobs.append(job["id"])
        self.sweep_staged_uploads(max_age=0, keep=keep_staged)
        try:
            collection_service.sweep_deleted()
        except Exception as e:  # noqa: BLE001 - never a reason not to start
            logger.warning(f"Could not remove the folders of deleted collections: {e}")
        keep_ids = [j for j, _, _ in requeue] + completed_jobs
        try:
            counts = app_db.fail_interrupted_jobs(INTERRUPTED_REASON, keep_job_ids=keep_ids)
        except Exception as e:
            logger.error(f"Could not reconcile interrupted jobs: {e}")
            return {"upload_jobs": 0, "reindex_jobs": 0, "requeued": 0, "completed": 0}
        for job_id in completed_jobs:
            app_db.update_upload_job(job_id, status="completed", current_file=None)
        for job_id, spec, items in requeue:
            app_db.update_upload_job(job_id, status="pending", current_file=None)
            self._submit(self._queued_job_from_spec(job_id, spec, items))
        counts["requeued"] = len(requeue)
        counts["completed"] = len(completed_jobs)
        if counts.get("upload_jobs") or counts.get("reindex_jobs") or requeue or completed_jobs:
            logger.warning(
                f"Marked {counts['upload_jobs']} interrupted index job(s) and "
                f"{counts['reindex_jobs']} interrupted re-index job(s) as failed; "
                f"queued {len(requeue)} job(s) again and closed {len(completed_jobs)} already-finished job(s)"
            )
        return counts

    def sweep_staged_uploads(self, max_age: float = STAGED_UPLOAD_MAX_AGE_SECONDS, keep=()) -> None:
        """Remove uploads no job came for: the browser closed after the transfer, say.

        A collection with a job waiting or running is left alone, because a long
        queue can keep that job's files waiting for longer than this.
        """
        cutoff = time.time() - max_age
        with self._lock:
            busy = set(self._active_collections.values()) | {q.collection_id for q in self._queue}
        kept = {Path(k).resolve() for k in keep}
        if not self._misfiled_uploads_checked:
            # Once for each process, and before anything is removed: these
            # folders hold the only copy of some sources.
            self._misfiled_uploads_checked = True
            try:
                kept |= self.adopt_misfiled_uploads()
            except Exception as e:  # noqa: BLE001 - never a reason not to start
                logger.error(f"Could not check for uploads recorded as references to their staged copy: {e}")
                return
        for staged in collection_service.base_dir.glob("*/.staged/*"):
            try:
                if kept and staged.resolve() in kept:
                    continue
                if staged.parent.parent.name not in busy and staged.stat().st_mtime <= cutoff:
                    shutil.rmtree(staged, ignore_errors=True)
            except OSError as e:
                logger.warning(f"Could not check staged upload {staged}: {e}")

    def adopt_misfiled_uploads(self) -> set:
        """Store the uploads that were recorded as references to their staged copy.

        From v1.3.0 until this was fixed, a file added from a browser to any
        collection but Default was staged under Default and indexed as a
        reference to that temporary copy (see ``_is_staged``). Its text is
        searchable, but its file is in a folder that the next start clears.
        Each such file is moved into its collection and its source becomes an
        ordinary upload. Where the copy is already gone the source stays
        searchable and is named in the log, so the file can be added again.

        Returns the staged folders that must be kept because their source
        could not be put right this time.
        """
        import sqlite3

        from services.governance import content_hash_of

        keep = set()
        for db_path in sorted(collection_service.base_dir.glob("*/indexes/metadata.db")):
            collection_id = db_path.parent.parent.name
            if collection_id.startswith("."):
                continue  # a deleted collection's folder, waiting to be removed
            try:
                import urllib.parse

                with sqlite3.connect(
                    f"file:{urllib.parse.quote(db_path.as_posix(), safe='/:')}?mode=ro", uri=True
                ) as conn:
                    rows = conn.execute(
                        "SELECT document_id, filename, source_path FROM documents "
                        "WHERE source_type = 'local_reference' AND source_path LIKE '%.staged%'"
                    ).fetchall()
            except sqlite3.Error:
                continue  # no such columns yet, or not readable: nothing recorded this way
            rows = [(doc_id, name, Path(src)) for doc_id, name, src in rows
                    if name and src and _is_staged(collection_id, Path(src))]
            if not rows:
                continue
            try:
                store = indexer_manager.get_indexer(collection_id).vector_store.metadata_store
                documents_dir = indexer_manager.get_documents_path(collection_id)
            except Exception as e:  # noqa: BLE001 - one damaged collection must not stop the rest
                logger.error(f"Could not open collection '{collection_id}' to store its staged uploads: {e}")
                keep |= {staged.parent.resolve() for _, _, staged in rows}
                continue
            stored, lost = 0, []
            with collection_write_lock(collection_id):
                for document_id, filename, staged in rows:
                    try:
                        if staged.is_file():
                            target = documents_dir / filename
                            if not target.exists():
                                os.replace(staged, target)
                            elif content_hash_of(target) != content_hash_of(staged):
                                # The name belongs to another source's file.
                                target = _claim_stored_path(documents_dir, filename)
                                os.replace(staged, target)
                                store.rename_document(document_id, target.name)
                            shutil.rmtree(staged.parent, ignore_errors=True)
                            stored += 1
                        else:
                            lost.append(filename)
                        store.update_document_source(document_id, None, "upload")
                    except Exception as e:  # noqa: BLE001
                        logger.error(f"Could not store the staged upload {filename} in '{collection_id}': {e}")
                        keep.add(staged.parent.resolve())
            if stored:
                logger.warning(
                    f"Collection '{collection_id}': {stored} uploaded file(s) were held in a temporary "
                    "folder and are now stored in the collection."
                )
            if lost:
                shown = ", ".join(lost[:20]) + (f" and {len(lost) - 20} more" if len(lost) > 20 else "")
                logger.warning(
                    f"Collection '{collection_id}': the stored file of {len(lost)} uploaded source(s) was "
                    f"cleared from a temporary folder by an earlier version. They are still searchable, "
                    f"but cannot be opened or re-indexed until the files are added again: {shown}"
                )
        return keep

    def subscribe_to_events(self, job_id: int) -> queue.Queue:
        """Subscribe to real-time progress events for a job.

        Returns a queue that will receive ProgressEvent objects.
        """
        event_queue = queue.Queue()
        with self._queues_lock:
            if job_id not in self._event_queues:
                self._event_queues[job_id] = []
            self._event_queues[job_id].append(event_queue)
        return event_queue

    def unsubscribe_from_events(self, job_id: int, event_queue: queue.Queue):
        """Unsubscribe from progress events."""
        with self._queues_lock:
            if job_id in self._event_queues:
                try:
                    self._event_queues[job_id].remove(event_queue)
                    if not self._event_queues[job_id]:
                        del self._event_queues[job_id]
                except ValueError:
                    pass

    def _broadcast_event(self, event: ProgressEvent):
        """Broadcast progress event to all subscribers."""
        self._note_progress(event.job_id)
        with self._queues_lock:
            queues = self._event_queues.get(event.job_id, [])
            for q in queues:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass  # Skip if queue is full

    def cancel_job(self, job_id: int, force: bool = False) -> str:
        """Cancel a job, whether it is waiting in the queue or already running.

        Returns what happened, so the caller can tell the person something
        true: "cancelled" (the job is finished and will not run), "cancelling"
        (a running job was asked to stop and will at the next file boundary),
        or "" (no such job here).
        """
        # A job still in the queue has touched nothing: drop it outright
        # rather than leaving it to start and immediately stop.
        with self._lock:
            waiting = next((q for q in self._queue if q.job_id == job_id), None)
            if waiting is not None:
                self._queue.remove(waiting)
                self._cancel_flags.pop(job_id, None)
        if waiting is not None:
            if waiting.on_cancel:
                waiting.on_cancel()
            logger.info(f"Cancelled queued job {job_id} before it started")
            app_db.update_upload_job(
                job_id, status="cancelled", error="Cancelled before it started",
                current_file=None,
            )
            self._broadcast_event(ProgressEvent(
                job_id=job_id,
                event_type="job_cancelled",
                phase="cancelled",
                error="Cancelled before it started",
            ))
            return "cancelled"

        with self._lock:
            if job_id in self._active_threads:
                self._cancel_flags[job_id] = True
                running = True
            else:
                running = False
        if running:
            logger.info(f"Cancellation requested for job {job_id}")
            # Tell every listener immediately. A running job stops at the
            # next file boundary, which can be a while on a large file, and
            # a Cancel button that visibly does nothing gets clicked again.
            self._broadcast_event(ProgressEvent(
                job_id=job_id,
                event_type="job_cancelling",
                phase="cancelling",
            ))
            return "cancelling"

        # Thread not found - if force=True, mark as cancelled directly in DB
        if force:
            logger.info(f"Force-cancelling orphaned job {job_id} (thread not active)")
            app_db.update_upload_job(
                job_id,
                status="cancelled",
                error="Force cancelled (job thread was not active)",
                current_file=None,
            )
            # Broadcast cancellation event for any listeners
            self._broadcast_event(ProgressEvent(
                job_id=job_id,
                event_type="job_cancelled",
                phase="cancelled",
                error="Force cancelled (job thread was not active)",
            ))
            return "cancelled"

        return ""

    def _is_cancelled(self, job_id: int) -> bool:
        """Check if job has been cancelled."""
        return self._cancel_flags.get(job_id, False)

    def cancel_requested(self, job_id: int) -> bool:
        """True while a running job is stopping but has not stopped yet."""
        with self._lock:
            return bool(self._cancel_flags.get(job_id))

    def get_job_status(self, job_id: int) -> Optional[dict]:
        """Get upload job status with progress percentage.

        Args:
            job_id: Job ID

        Returns:
            Job details with progress_percent, or None if not found
        """
        job = app_db.get_upload_job(job_id)
        if not job:
            return None

        # Calculate progress percentage
        if job["total_files"] > 0:
            progress = (job["processed_files"] / job["total_files"]) * 100
        else:
            progress = 0
        if job["status"] in ("completed", "failed", "cancelled"):
            # A finished job's bar should not sit at 97% forever because the
            # last throttled progress write lost a race with the final one.
            progress = 100 if job["status"] == "completed" else progress

        # Parse result_summary if present
        result_summary = None
        if job.get("result_summary"):
            try:
                result_summary = json.loads(job["result_summary"])
            except json.JSONDecodeError:
                pass

        return {
            "job_id": job["id"],
            "collection_id": job["collection_id"],
            "status": job["status"],
            "total_files": job["total_files"],
            "processed_files": job["processed_files"],
            "current_file": job["current_file"],
            "progress_percent": round(progress, 1),
            "error": job["error"],
            "result_summary": result_summary,
            "started_at": job["started_at"],
            "completed_at": job["completed_at"],
            # v4.0: Granular progress
            "phase": job.get("phase"),
            "phase_progress": job.get("phase_progress"),
            "phase_detail": job.get("phase_detail"),
            "chunks_processed": job.get("chunks_processed"),
            "chunks_total": job.get("chunks_total"),
            # Job type: 'upload' for browser uploads, 'index' for local file indexing
            "job_type": job.get("job_type", "upload"),
            # Place in line while waiting for a slot (None once running)
            "queue_position": self.queue_position(job["id"]),
            # Interrupted or stopped with its inputs still there (E7)
            "can_rerun": self.can_rerun(job),
            # A running job that has been asked to stop
            "cancel_requested": self.cancel_requested(job["id"]),
        }


    def submit_job(
        self,
        collection_id: str,
        job_type: str,
        total_files: int,
        target: Callable[..., None],
        args: Tuple = (),
        light: bool = False,
    ) -> int:
        """Queue a job of another kind (e.g. a collection import) on the same
        dispatcher, so it shows in the jobs drawer, respects the one-job-per-
        collection rule and can be cancelled like any index job.

        `target(job_id, *args)` runs on the job thread; it reports through
        report_progress()/finish_job() and may check is_cancelled(job_id).
        Pass ``light`` for a job that never embeds, so it does not wait on
        another collection's indexing. Raises RuntimeError when the waiting
        list is full.
        """
        self._check_queue_capacity()
        job_id = app_db.create_upload_job(collection_id, total_files, job_type=job_type)
        self._submit(_QueuedJob(
            job_id=job_id,
            collection_id=collection_id,
            target=target,
            args=(job_id, *args),
            light=light,
        ))
        return job_id

    def is_cancelled(self, job_id: int) -> bool:
        return self._is_cancelled(job_id)

    def has_running_job(self, collection_id: str) -> bool:
        """True while a job is working on this collection, as opposed to waiting."""
        with self._lock:
            return collection_id in self._active_collections.values()

    def has_live_job(self, collection_id: str) -> bool:
        """True while a job for this collection is running or waiting for its turn."""
        with self._lock:
            return (collection_id in self._active_collections.values()
                    or any(q.collection_id == collection_id for q in self._queue))

    def is_live(self, job_id: int) -> bool:
        """True while a job is waiting for a slot or running."""
        with self._lock:
            return job_id in self._active_threads or any(q.job_id == job_id for q in self._queue)

    def report_files(self, job_id: int, phase: str, done: int, total: int, detail: str,
                     chunks_done: int = 0, chunks_total: int = 0) -> None:
        """Record and broadcast whole-item progress for a submit_job() job."""
        app_db.update_upload_job(
            job_id, status="running", processed_files=done, phase=phase, phase_detail=detail,
            chunks_processed=chunks_done, chunks_total=chunks_total,
        )
        self._broadcast_event(ProgressEvent(
            job_id=job_id, event_type="file_complete", phase=phase, file_index=done, total_files=total,
            phase_detail=detail, chunks_processed=chunks_done, chunks_total=chunks_total,
            overall_percent=(done / total * 100) if total else 0.0,
        ))

    def report_progress(self, job_id: int, phase: str, percent: float, detail: str,
                        done: int = 0, total: int = 0) -> None:
        """Record and broadcast progress for a job started with submit_job()."""
        app_db.update_upload_job(
            job_id, status="running", phase=phase, phase_progress=int(percent),
            phase_detail=detail, chunks_processed=done, chunks_total=total,
        )
        self._broadcast_event(ProgressEvent(
            job_id=job_id, event_type="phase_progress", phase=phase,
            phase_progress=percent, phase_detail=detail,
            chunks_processed=done, chunks_total=total, overall_percent=percent,
        ))

    def finish_job(self, job_id: int, summary: Dict[str, Any], cancelled: bool = False,
                   processed: Optional[int] = None, message: Optional[str] = None) -> None:
        """Mark a submit_job() job completed (or cancelled) and tell listeners.

        ``processed`` is the final item count for a job that reports one, and
        ``message`` what to say about a cancellation instead of "Cancelled".
        """
        status = "cancelled" if cancelled else "completed"
        if processed is None:
            processed = 0 if cancelled else 1
        app_db.update_upload_job(
            job_id, status=status, processed_files=processed,
            current_file=None, phase=status, result_summary=json.dumps(summary),
            error=(message or "Cancelled") if cancelled else None,
        )
        self._broadcast_event(ProgressEvent(
            job_id=job_id, event_type="job_cancelled" if cancelled else "job_complete",
            phase=status, overall_percent=100.0,
        ))

    def start_local_index(
        self,
        file_paths: List[str],
        collection_id: str = "default",
        copy_to_library: bool = False,
        uploaded_by: Optional[str] = None,
        incremental: bool = False,
        source_decisions: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Optional[int]:
        """Start a background job to index local files.

        Args:
            file_paths: List of absolute paths to index
            collection_id: Target collection ID
            copy_to_library: If True, copy files to library; otherwise index in-place
            uploaded_by: Identity that started the job. Captured here, on the
                request thread, because the worker thread has no request
                context to read it from; recorded on every document row.
            incremental: Hash the files first and leave out those whose
                bytes are already in the collection. Off by default: the
                existing callers expect a job for every call.
            source_decisions: What a copy (a clone) keeps about each of its
                sources, by document id: ``{classification, sensitivity,
                public_url, source_type, source_path}``. Applied as each
                source lands, in this job, so nothing is applied after the
                job says it is done; persisted in the rerun spec, so a job
                a restart interrupted applies them when it runs again.

        Returns:
            Job ID for tracking progress, or None when ``incremental`` found
            nothing new to index (no job is created then).
        """
        if incremental:
            file_paths, unchanged, _ = self._split_unchanged(list(file_paths), collection_id)
            if not file_paths:
                logger.info(
                    f"Local index into '{collection_id}' is up to date: "
                    f"{len(unchanged)} unchanged files, nothing queued"
                )
                return None

        self._check_queue_capacity()

        # Create job record with job_type='index' for local file indexing
        job_id = app_db.create_upload_job(collection_id, len(file_paths), job_type="index")
        audit.record("document.index_job", actor=uploaded_by, collection_id=collection_id,
                     target=str(job_id),
                     detail={"kind": "local", "files": len(file_paths),
                             "copy_to_library": copy_to_library,
                             "sample": [Path(p).name for p in file_paths[:10]]})

        self._save_rerun_spec(job_id, "local", collection_id, list(file_paths), uploaded_by,
                              copy_to_library=bool(copy_to_library),
                              source_decisions=source_decisions or None)
        # Queued, not started: the dispatcher runs it as soon as this
        # collection is free and a slot is open.
        self._submit(_QueuedJob(
            job_id=job_id,
            collection_id=collection_id,
            target=self._run_local_index,
            args=(job_id, file_paths, collection_id, copy_to_library, uploaded_by, source_decisions),
            on_cancel=lambda: _remove_staged(collection_id, file_paths),
        ))
        logger.info(f"Submitted local index job {job_id}: {len(file_paths)} files")

        return job_id

    def _run_local_index(
        self,
        job_id: int,
        file_paths: List[str],
        collection_id: str,
        copy_to_library: bool,
        uploaded_by: Optional[str] = None,
        source_decisions: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        """Run local file indexing in background thread."""
        documents_dir = indexer_manager.get_documents_path(collection_id)

        def make_work(raw_path: str) -> _BulkFileWork:
            source_path = Path(raw_path)

            def stage() -> Path:
                return source_path

            if _is_staged(collection_id, source_path):
                def finalize(indexer, doc_metadata):
                    _install_staged(indexer, doc_metadata.document_id, source_path, documents_dir)

                return _BulkFileWork(display_name=source_path.name, stage=stage, finalize=finalize,
                                     size_bytes=_size_of(source_path), staged_source=source_path,
                                     item_key=raw_path)

            if copy_to_library:
                copied = {}

                def stage_copy() -> Path:
                    final_path = _claim_stored_path(documents_dir, source_path.name)
                    copied["path"] = final_path
                    shutil.copy2(str(source_path), str(final_path))
                    return final_path

                def remove_copy():
                    # A file that failed or was cancelled left its copy in the
                    # library with no source for it, and each retry added
                    # another under name_1, name_2 and so on.
                    path = copied.pop("path", None)
                    if path is not None:
                        path.unlink(missing_ok=True)

                def finalize(indexer, doc_metadata):
                    # A copy (a clone) keeps what was decided about each of
                    # its sources: applied here, as the source lands, inside
                    # this job - before it reports itself done.
                    collection_service.apply_source_decision(
                        collection_id, indexer, doc_metadata.document_id, source_decisions)

                return _BulkFileWork(display_name=source_path.name, stage=stage_copy, cleanup=remove_copy,
                                     finalize=finalize, size_bytes=_size_of(source_path),
                                     item_key=raw_path)

            def finalize(indexer, doc_metadata):
                indexer.vector_store.metadata_store.update_document_source(
                    doc_metadata.document_id,
                    source_path=str(source_path.absolute()),
                    source_type="local_reference",
                )

            return _BulkFileWork(display_name=source_path.name, stage=stage, finalize=finalize,
                                 size_bytes=_size_of(source_path), item_key=raw_path)

        logger.info(
            f"Starting local index job {job_id}: {len(file_paths)} files, copy={copy_to_library}"
        )
        works = [make_work(fp) for fp in file_paths]
        try:
            self._process_bulk_job(job_id, works, collection_id, uploaded_by=uploaded_by)
        finally:
            # A failed upload stays for its Retry; the rest are done with.
            _remove_staged(collection_id, [fp for fp, work in zip(file_paths, works) if not work.keep_for_retry])


    def start_link_index(
        self,
        urls: List[str],
        collection_id: str = "default",
        uploaded_by: Optional[str] = None,
    ) -> int:
        """Start a background job that fetches and indexes the content behind links.

        Each URL is fetched from an extraction worker (so several download
        at once), saved into the collection's documents directory under a
        name that says where it came from, and indexed exactly like an
        uploaded file of that type. The document keeps the URL as its
        source_path with source_type='url'.

        Args:
            urls: Links already passed through link_fetcher.validate_link
            collection_id: Target collection ID
            uploaded_by: Identity that started the job (see start_local_index)
        """
        self._check_queue_capacity()
        job_id = app_db.create_upload_job(collection_id, len(urls), job_type="index")
        audit.record("document.index_job", actor=uploaded_by, collection_id=collection_id,
                     target=str(job_id),
                     detail={"kind": "link", "files": len(urls), "sample": urls[:10]})
        self._save_rerun_spec(job_id, "link", collection_id, list(urls), uploaded_by)
        self._submit(_QueuedJob(
            job_id=job_id,
            collection_id=collection_id,
            target=self._run_link_index,
            args=(job_id, urls, collection_id, uploaded_by),
        ))
        logger.info(f"Submitted link index job {job_id}: {len(urls)} links")
        return job_id

    def _run_link_index(
        self,
        job_id: int,
        urls: List[str],
        collection_id: str,
        uploaded_by: Optional[str] = None,
    ):
        """Run link fetching + indexing in the background thread."""
        documents_dir = indexer_manager.get_documents_path(collection_id)
        documents_dir.mkdir(parents=True, exist_ok=True)

        def make_work(url: str) -> _BulkFileWork:
            saved: Dict[str, Path] = {}
            work = _BulkFileWork(display_name=url, stage=lambda: None, item_key=url)

            def stage() -> Path:
                fetched = fetch_link(url)
                # The size is only known once the body is in hand, so the
                # storage cap is taken here rather than before staging; a
                # refusal releases nothing because nothing was written yet.
                work.held_bytes += storage_quota.take(
                    collection_id, len(fetched.body), fetched.filename
                )
                # A link added before keeps its name, even if its page's title
                # changed. governance.retire_older_versions retires what it replaces.
                store = indexer_manager.get_indexer(collection_id).vector_store.metadata_store
                suffix = Path(fetched.filename).suffix
                current = next((row["filename"] for row in store.find_documents_by_source(url, "url")
                                if Path(row["filename"]).suffix == suffix), None)
                final_path = (new_staged_path(collection_id, current) if current
                              else _claim_stored_path(documents_dir, fetched.filename))
                final_path.write_bytes(fetched.body)
                saved["path"] = final_path
                return final_path

            def finalize(indexer, doc_metadata):
                if _is_staged(collection_id, saved["path"]):
                    _install_staged(indexer, doc_metadata.document_id, saved["path"], documents_dir)
                indexer.vector_store.metadata_store.update_document_source(
                    doc_metadata.document_id, source_path=url, source_type="url",
                )
                doc_metadata.source_path = url
                doc_metadata.source_type = "url"

            def cleanup():
                path = saved.pop("path", None)
                if path is None:
                    return
                if _is_staged(collection_id, path):
                    shutil.rmtree(path.parent, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)

            work.stage = stage
            work.finalize = finalize
            work.cleanup = cleanup
            return work

        logger.info(f"Starting link index job {job_id}: {len(urls)} links")
        works = [make_work(url) for url in urls]
        self._process_bulk_job(job_id, works, collection_id, uploaded_by=uploaded_by)

    def start_text_index(
        self,
        document: pasted_text.PastedDocument,
        collection_id: str = "default",
        uploaded_by: Optional[str] = None,
    ) -> int:
        """Start a background job that indexes text typed or pasted into the app.

        The note arrives already assembled by services.pasted_text (a clean
        HTML file named after its title). It is saved into the collection's
        documents directory and indexed exactly like an uploaded .html, and
        the document is marked source_type='text' so the Sources panel shows
        it as a note rather than a file somebody uploaded. One job per note:
        a paste is a single document, but the job queue is what gives it
        progress, cancellation and its place behind a running folder index.
        """
        self._check_queue_capacity()
        job_id = app_db.create_upload_job(collection_id, 1, job_type="index")
        audit.record("document.index_job", actor=uploaded_by, collection_id=collection_id,
                     target=str(job_id),
                     detail={"kind": "text", "files": 1, "title": document.title,
                             "chars": document.chars})
        self._submit(_QueuedJob(
            job_id=job_id,
            collection_id=collection_id,
            target=self._run_text_index,
            args=(job_id, document, collection_id, uploaded_by),
        ))
        logger.info(f"Submitted text index job {job_id}: {document.filename!r}, {document.chars} chars")
        return job_id

    def _run_text_index(
        self,
        job_id: int,
        document: pasted_text.PastedDocument,
        collection_id: str,
        uploaded_by: Optional[str] = None,
    ):
        """Save the note and run it through the bulk pipeline."""
        documents_dir = indexer_manager.get_documents_path(collection_id)
        documents_dir.mkdir(parents=True, exist_ok=True)
        saved: Dict[str, Path] = {}
        work = _BulkFileWork(display_name=document.title, stage=lambda: None,
                             size_bytes=len(document.body))

        def stage() -> Path:
            # The pipeline has already held size_bytes against the storage cap.
            final_path = _claim_stored_path(documents_dir, document.filename)
            final_path.write_bytes(document.body)
            saved["path"] = final_path
            return final_path

        def finalize(indexer, doc_metadata):
            indexer.vector_store.metadata_store.update_document_source(
                doc_metadata.document_id, source_path=None, source_type=pasted_text.SOURCE_TYPE,
            )
            doc_metadata.source_path = None
            doc_metadata.source_type = pasted_text.SOURCE_TYPE

        def cleanup():
            path = saved.pop("path", None)
            if path is not None:
                path.unlink(missing_ok=True)

        work.stage = stage
        work.finalize = finalize
        work.cleanup = cleanup
        logger.info(f"Starting text index job {job_id}: {document.filename!r}")
        self._process_bulk_job(job_id, [work], collection_id, uploaded_by=uploaded_by)

    # Folder-synced documents carry this source_type so a later sync of the
    # same folder can tell its own documents apart from uploads and from
    # in-place local references that happen to live under the same path.
    FOLDER_SYNC_SOURCE_TYPE = "folder_sync"

    # Default exclude patterns for common non-code directories, build
    # output, caches, lockfiles, binaries, archives and fonts. SVG is out
    # too: generated SVGs run to megabytes; a picture uploaded on its own
    # still goes through the image path.
    DEFAULT_REPO_EXCLUDES = [
        '**/node_modules/**', '**/.git/**', '**/__pycache__/**',
        '**/venv/**', '**/.venv/**', '**/dist/**', '**/build/**',
        '**/*.pyc', '**/.DS_Store', '**/Thumbs.db',
        # IDE and framework output
        '**/.idea/**', '**/.vscode/**', '**/.next/**', '**/.nuxt/**',
        '**/.svelte-kit/**', '**/coverage/**', '**/target/**', '**/bin/**',
        '**/obj/**', '**/.terraform/**', '**/.tox/**', '**/.mypy_cache/**',
        '**/.pytest_cache/**', '**/.ruff_cache/**',
        # Generated / lock files
        '**/*.min.js', '**/*.min.css', '**/*.map', '**/*.lock',
        '**/package-lock.json', '**/yarn.lock', '**/pnpm-lock.yaml',
        '**/Cargo.lock', '**/poetry.lock',
        # Binaries and archives
        '**/*.pyo', '**/*.so', '**/*.dll', '**/*.dylib', '**/*.exe', '**/*.o',
        '**/*.a', '**/*.class', '**/*.jar', '**/*.war', '**/*.zip', '**/*.tar',
        '**/*.gz', '**/*.7z', '**/*.rar',
        # Fonts and icons
        '**/*.woff', '**/*.woff2', '**/*.ttf', '**/*.eot', '**/*.ico', '**/*.svg',
    ]

    # Files larger than this are left out of a folder scan: they are not
    # source code, and extracting them would stall the job.
    SCAN_MAX_FILE_BYTES = 25 * 1024 * 1024

    @staticmethod
    def _scan_folder(
        repo: Path,
        recursive: bool = True,
        file_extensions: Optional[List[str]] = None,
        exclude_patterns: Optional[List[str]] = None,
    ) -> "FolderScan":
        """Walk a folder and return the files a repo index would pick up.

        Without an explicit ``file_extensions`` filter, files the extractor
        cannot index (judged by name: suffix or well-known basename) and
        files over 25 MiB are skipped and counted in
        ``FolderScan.skipped_unsupported`` rather than queued to fail.
        Symlinks pointing outside the folder are never followed.
        """
        import os
        import fnmatch
        from services.document_extractor import is_supported_file

        excludes = (exclude_patterns or []) + UploadService.DEFAULT_REPO_EXCLUDES
        extensions = {e.lower() for e in (file_extensions or [])}
        root_resolved = repo.resolve()
        max_bytes = UploadService.SCAN_MAX_FILE_BYTES

        def should_exclude(path: Path, is_dir: bool = False) -> bool:
            # `**/x/**` patterns need a slash before and after `x`, which a
            # top-level entry's relative path lacks: test it with those too.
            rel = path.relative_to(repo).as_posix()
            candidates = [rel, '/' + rel]
            if is_dir:
                candidates += [rel + '/', '/' + rel + '/']
            return any(
                fnmatch.fnmatch(candidate, pattern)
                for pattern in excludes for candidate in candidates
            )

        def should_include(path: Path) -> bool:
            if extensions:
                return path.suffix.lower() in extensions
            return True  # Include all if no filter

        def inside_root(path: Path) -> bool:
            """A symlink that resolves outside the folder is not part of it."""
            if not path.is_symlink():
                return True
            try:
                return path.resolve().is_relative_to(root_resolved)
            except OSError:
                return False

        skipped_unsupported = 0

        def admit(fp: Path) -> Optional[bool]:
            """True to index, False to count as skipped, None to ignore."""
            nonlocal skipped_unsupported
            if should_exclude(fp) or not should_include(fp):
                return None
            if not inside_root(fp):
                return None
            if extensions:
                return True  # the caller asked for these by name
            if not is_supported_file(fp):
                skipped_unsupported += 1
                return False
            try:
                if fp.stat().st_size > max_bytes:
                    skipped_unsupported += 1
                    return False
            except OSError:
                return None
            return True

        files: List[str] = []
        # A git work tree is listed by git itself: .gitignore is honoured and
        # nothing is guessed from directory names. Anything that is not a
        # readable repository falls through to the plain walk below.
        tracked = git_source.list_files(repo, recursive) if git_source.is_worktree(repo) else None
        if tracked is not None:
            for rel in tracked:
                fp = repo / rel
                if fp.is_file() and admit(fp):
                    files.append(str(fp))
            return FolderScan(files=files, skipped_unsupported=skipped_unsupported)
        if recursive:
            for root, dirs, names in os.walk(repo):
                dirs[:] = [
                    d for d in dirs
                    if not should_exclude(Path(root) / d, is_dir=True) and inside_root(Path(root) / d)
                ]
                for f in names:
                    fp = Path(root) / f
                    if admit(fp):
                        files.append(str(fp))
        else:
            for fp in repo.iterdir():
                if fp.is_file() and admit(fp):
                    files.append(str(fp))
        return FolderScan(files=files, skipped_unsupported=skipped_unsupported)

    @staticmethod
    def _hash_files(file_paths: List[str]) -> Dict[str, str]:
        """``{path: sha256}`` for every readable file, streamed in blocks.

        The same hash the indexer admits documents by, so a match here means
        the exact bytes are already in the index. Unreadable files are left
        out and go through the job, which reports the failure properly.
        """
        from services.governance import content_hash_of

        hashes: Dict[str, str] = {}
        for fp in file_paths:
            try:
                hashes[fp] = content_hash_of(Path(fp))
            except OSError as e:
                logger.warning(f"Could not hash {fp}: {e}")
        return hashes

    @staticmethod
    def _split_unchanged(
        file_paths: List[str], collection_id: str
    ) -> Tuple[List[str], List[str], Dict[str, str]]:
        """Partition files into (to_index, unchanged, hashes) against a collection.

        A file is unchanged when a document with its content hash is already
        in the collection, whatever name or path it was added under, and is
        not about to be deleted: delete everything and add it all back is an
        ordinary thing to do, and the second step must not be skipped because
        the first is still queued.
        """
        from services import removal_jobs

        hashes = UploadService._hash_files(file_paths)
        store = indexer_manager.get_indexer(collection_id).vector_store.metadata_store
        existing = removal_jobs.without_pending_removals(
            collection_id, store.get_document_ids_by_content_hashes(hashes.values())
        )
        to_index: List[str] = []
        unchanged: List[str] = []
        for fp in file_paths:
            if hashes.get(fp) in existing:
                unchanged.append(fp)
            else:
                to_index.append(fp)
        return to_index, unchanged, hashes

    def _queue_repo_job(
        self,
        files_to_index: List[str],
        repo_path: str,
        collection_id: str,
        uploaded_by: Optional[str],
        audit_detail: Dict[str, Any],
        all_pictures: bool = False,
        replaces: Optional[Dict[str, str]] = None,
    ) -> int:
        """Create the job row for a folder index and put it on the queue.

        ``replaces`` (a sync) maps a file's resolved path to the id of the old
        document it replaces. The old rows stay indexed until the job has put
        their governance on the new documents and retires them, so the
        collection never loses its marking — not while the job waits, not if
        it is cancelled, and not across a restart (the map travels on the
        job's rerun spec).
        """
        self._check_queue_capacity()
        job_id = app_db.create_upload_job(collection_id, len(files_to_index), job_type="index")
        audit.record("document.index_job", actor=uploaded_by, collection_id=collection_id,
                     target=str(job_id), detail={"kind": "repo", "path": repo_path, **audit_detail})
        self._save_rerun_spec(job_id, "repo", collection_id, list(files_to_index), uploaded_by,
                              repo_path=str(repo_path), all_pictures=bool(all_pictures),
                              replaces=dict(replaces or {}))
        self._submit(_QueuedJob(
            job_id=job_id,
            collection_id=collection_id,
            target=self._run_repo_index,
            args=(job_id, files_to_index, repo_path, collection_id, uploaded_by,
                  bool(all_pictures), dict(replaces or {})),
        ))
        logger.info(
            f"Submitted repo index job {job_id}: {len(files_to_index)} files from {repo_path}"
        )
        return job_id

    # ── Sync memory ──────────────────────────────────────────────────────

    @staticmethod
    def _sync_memory_key(collection_id: str) -> str:
        return f"sync_folders:{collection_id}"

    def list_sync_folders(self, collection_id: str) -> List[Dict[str, Any]]:
        """Folders that were indexed or synced into a collection, newest first.

        Each entry carries the path, the options it was synced with and the
        counts from the last run, so the UI can offer "Sync again" without
        the person finding the folder a second time.
        """
        remembered = app_db.get_config(self._sync_memory_key(collection_id), {}) or {}
        if not isinstance(remembered, dict):
            return []
        entries = [dict(v, path=k) for k, v in remembered.items() if isinstance(v, dict)]
        entries.sort(key=lambda e: e.get("last_synced_at") or "", reverse=True)
        return entries

    def _remember_sync(self, collection_id: str, root: Path, **fields: Any) -> Dict[str, Any]:
        remembered = app_db.get_config(self._sync_memory_key(collection_id), {}) or {}
        if not isinstance(remembered, dict):
            remembered = {}
        # Keep what a sync does not decide itself (watch settings, git
        # remote, last error) from the previous entry.
        previous = remembered.get(str(root))
        entry = dict(previous) if isinstance(previous, dict) else {}
        entry.update({"last_synced_at": utcnow().isoformat(), **fields})
        remembered[str(root)] = entry
        app_db.set_config(self._sync_memory_key(collection_id), remembered)
        return dict(entry, path=str(root))

    def update_sync_folder(self, collection_id: str, path: str, **fields: Any) -> Optional[Dict[str, Any]]:
        """Change remembered settings of a folder (watch on/off, interval, last error).

        None when the folder is not remembered for this collection.
        """
        key = self._sync_memory_key(collection_id)
        remembered = app_db.get_config(key, {}) or {}
        root = str(Path(path).resolve())
        if not isinstance(remembered, dict) or not isinstance(remembered.get(root), dict):
            return None
        remembered[root].update(fields)
        app_db.set_config(key, remembered)
        return dict(remembered[root], path=root)

    def forget_sync_folder(self, collection_id: str, path: str) -> bool:
        """Drop a remembered folder. Documents are untouched."""
        key = self._sync_memory_key(collection_id)
        remembered = app_db.get_config(key, {}) or {}
        root = str(Path(path).resolve())
        if not isinstance(remembered, dict) or root not in remembered:
            return False
        remembered.pop(root)
        app_db.set_config(key, remembered)
        return True

    # ── Repo / folder indexing ───────────────────────────────────────────

    def start_repo_index(
        self,
        repo_path: str,
        collection_id: str = "default",
        recursive: bool = True,
        file_extensions: Optional[List[str]] = None,
        exclude_patterns: Optional[List[str]] = None,
        uploaded_by: Optional[str] = None,
        incremental: bool = True,
    ) -> "RepoIndexResult":
        """Start a background job to index a repository/folder.

        Args:
            repo_path: Path to the repository/folder to index
            collection_id: Target collection ID
            recursive: Whether to scan subdirectories
            file_extensions: List of extensions to include (e.g., ['.py', '.js'])
            exclude_patterns: Glob patterns to exclude
            incremental: Skip files whose exact bytes are already in the
                collection (looked up by content hash), so re-adding the
                same folder does not re-extract and re-embed everything.

        Returns:
            (job_id, files_found, skipped_unchanged) - the caller needs the
            counts to tell the person what was picked up; the job row carries
            the indexed count too, but not before the response goes out.
            ``job_id`` is None when every file was unchanged: nothing was
            queued and the collection is already up to date. The result
            unpacks as that 3-tuple; its ``skipped_unsupported`` attribute
            is the number of files the scan left out as unindexable.
        """
        repo = Path(repo_path)
        if not repo.exists() or not repo.is_dir():
            raise ValueError(f"Invalid repository path: {repo_path}")

        scan = self._scan_folder(repo, recursive, file_extensions, exclude_patterns)
        files_found = scan.files
        if not files_found:
            if scan.skipped_unsupported:
                raise ValueError(
                    f"No indexable files found in {repo_path} "
                    f"({scan.skipped_unsupported} unsupported or oversized files skipped)"
                )
            raise ValueError(f"No matching files found in {repo_path}")

        if incremental:
            files_to_index, unchanged, _ = self._split_unchanged(files_found, collection_id)
        else:
            files_to_index, unchanged = list(files_found), []

        job_id: Optional[int] = None
        if files_to_index:
            job_id = self._queue_repo_job(
                files_to_index, repo_path, collection_id, uploaded_by,
                {"files": len(files_to_index), "skipped_unchanged": len(unchanged),
                 "skipped_unsupported": scan.skipped_unsupported},
            )
        else:
            logger.info(
                f"Repo index of {repo_path} into '{collection_id}' is up to date: "
                f"{len(unchanged)} unchanged files, nothing queued"
            )

        try:
            self._remember_sync(
                collection_id, repo.resolve(), job_id=job_id,
                files_found=len(files_found), queued=len(files_to_index),
                skipped_unchanged=len(unchanged), replaced_count=0, pruned_count=0,
                skipped_unsupported=scan.skipped_unsupported,
                recursive=recursive, file_extensions=file_extensions,
                exclude_patterns=exclude_patterns, prune_missing=False,
            )
        except Exception as e:  # memory is a convenience; never fail the index over it
            logger.warning(f"Could not remember sync folder {repo_path}: {e}")

        return RepoIndexResult(job_id, len(files_found), len(unchanged),
                               skipped_unsupported=scan.skipped_unsupported)

    def sync_folder(
        self,
        path: str,
        collection_id: str = "default",
        recursive: bool = True,
        file_extensions: Optional[List[str]] = None,
        exclude_patterns: Optional[List[str]] = None,
        prune_missing: bool = False,
        uploaded_by: Optional[str] = None,
        trigger: str = "manual",
        remember: Optional[Dict[str, Any]] = None,
        all_pictures: bool = False,
    ) -> Dict[str, Any]:
        """Bring a collection up to date with a folder on disk.

        Three passes, cheapest first, all decided on the request thread:

        * files whose bytes are already indexed are skipped;
        * a file this folder was synced from before, whose bytes changed, has
          its old document removed before the new one is queued (otherwise
          both versions would answer questions);
        * with ``prune_missing``, documents this folder was synced from whose
          file is gone are removed from the index.

        Only new and changed files go through the indexing job. Returns the
        counts the endpoint reports; ``job_id`` is None when nothing needed
        indexing.

        A folder that is a git work tree is listed by git (``.gitignore``
        honoured) and its HEAD is remembered. Every sync after the first that
        adds, replaces or removes something leaves an event in the Updates
        feed (services/source_changes.py), with the commits since the last
        ``trigger`` records who started it ("manual" or
        "watch"); ``remember`` is extra memory to keep with the folder (a
        managed clone's remote URL, watch settings).
        """
        from services import governance

        repo = Path(path)
        if not repo.exists() or not repo.is_dir():
            raise ValueError(f"Invalid folder path: {path}")
        root = repo.resolve()
        previous_entry = next(
            (e for e in self.list_sync_folders(collection_id) if e.get("path") == str(root)), None
        )
        git_info = git_source.head_info(root)
        # Taken before the scan: anything edited from here on makes the next
        # freshness check say "changed", never the other way round.
        git_fingerprint = git_source.worktree_fingerprint(root, head=git_info["head"]) if git_info else None

        scan = self._scan_folder(root, recursive, file_extensions, exclude_patterns)
        files_found = scan.files
        files_to_index, unchanged, hashes = self._split_unchanged(files_found, collection_id)
        # Hashing resolved nothing, so compare on the resolved path too.
        current_hashes = {str(Path(fp).resolve()): h for fp, h in hashes.items()}

        store = indexer_manager.get_indexer(collection_id).vector_store.metadata_store
        tracked = store.list_documents_under_source_root(
            str(root), source_type=self.FOLDER_SYNC_SOURCE_TYPE
        )

        if prune_missing and tracked and not files_found:
            # A share that is not mounted, or a clone that came up empty,
            # looks exactly like a folder whose every file was deleted. Taking
            # it at its word removed every source synced from the folder,
            # with their review decisions, on a watched folder with nobody
            # asked. Nothing is removed; the person can delete the sources
            # themselves if the files really are gone.
            raise ValueError(
                f"{root} has no files in it right now, so nothing was removed. A folder that is "
                f"unreachable looks the same as one that was emptied. If its {len(tracked)} "
                f"source(s) really are gone, delete them from the list."
            )

        replaced: List[str] = []
        pruned: List[str] = []
        renamed: List[str] = []
        replaced_paths: List[str] = []
        pruned_paths: List[str] = []
        removed_ids: set = set()
        # Changed files are NOT removed here. Their old document stays
        # indexed — with its marking, its label and its hold — until the job
        # has indexed the new version, put those decisions on it, and only
        # then retires the old row (the job's ``finalize``). Removing it at
        # submission left the collection with nothing marked for as long as
        # the job waited, and for good if it was cancelled, the server
        # restarted, or the queue was lost: the boundary held only in the
        # memory of a process that could go away. ``replaces`` maps the
        # file's resolved path to the old document id, and is kept on the
        # job's rerun spec so even a rerun after a restart retires the
        # right row.
        replaces: Dict[str, str] = {}
        for doc in tracked:
            doc_id = doc["document_id"]
            if doc_id in removed_ids or doc_id in replaces.values():
                continue
            source_path = doc.get("source_path") or ""
            current = current_hashes.get(source_path)
            if current is not None:
                if current == doc.get("content_hash"):
                    continue  # still the same bytes
                replaces[str(Path(source_path).resolve())] = doc_id
                replaced.append(doc.get("filename") or Path(source_path).name)
                replaced_paths.append(source_path)
                continue
            elif prune_missing and not Path(source_path).exists():
                # A rename: the bytes are still in the scan, under a new name.
                # The document follows its file (same id, same governance,
                # same review decisions) instead of being pruned here and
                # re-indexed as an unmarked stranger on the next sync.
                new_path = next((fp for fp in sorted(current_hashes)
                                 if current_hashes[fp] == doc.get("content_hash")), None)
                if new_path is not None:
                    try:
                        store.update_document_source(doc_id, source_path=new_path,
                                                     source_type=self.FOLDER_SYNC_SOURCE_TYPE)
                        renamed.append(f"{Path(source_path).name} -> {Path(new_path).name}")
                        audit.record("document.sync_rename", actor=uploaded_by,
                                     collection_id=collection_id, document_id=doc_id,
                                     detail={"from": source_path, "to": new_path})
                    except Exception as e:  # noqa: BLE001 - the sync can still prune it
                        logger.warning(f"Could not follow {doc.get('filename')} to {new_path}: {e}")
                    else:
                        continue
            else:
                continue  # excluded by the filters this time, or prune is off
            # Only a pruned source is removed at submission: its file is gone,
            # nothing is about to replace it, and nothing is marked by it that
            # any queued work could carry.
            try:
                governance.remove_document(
                    collection_id, doc_id, actor=uploaded_by, action="document.sync_prune", save=False,
                )
            except KeyError:
                continue  # already gone
            removed_ids.add(doc_id)
            pruned.append(doc.get("filename") or Path(source_path).name)
            pruned_paths.append(source_path)
        if removed_ids:
            # Once for the whole sync: it rewrites the entire vector index.
            indexer_manager.get_indexer(collection_id).save_index()

        job_id: Optional[int] = None
        if files_to_index:
            job_id = self._queue_repo_job(
                files_to_index, str(root), collection_id, uploaded_by,
                {"files": len(files_to_index), "skipped_unchanged": len(unchanged),
                 "skipped_unsupported": scan.skipped_unsupported,
                 "replaced": len(replaced), "pruned": len(pruned), "sync": True},
                all_pictures=all_pictures,
                replaces=replaces,
            )

        audit.record("document.sync_folder", actor=uploaded_by, collection_id=collection_id,
                     target=str(root),
                     detail={"files_found": len(files_found), "queued": len(files_to_index),
                             "skipped_unchanged": len(unchanged),
                             "skipped_unsupported": scan.skipped_unsupported,
                             "replaced": len(replaced), "pruned": len(pruned),
                             "renamed": len(renamed),
                             "prune_missing": prune_missing,
                             "job_id": job_id})

        remembered: Dict[str, Any] = {}
        try:
            remembered = self._remember_sync(
                collection_id, root, job_id=job_id,
                files_found=len(files_found), queued=len(files_to_index),
                skipped_unchanged=len(unchanged), replaced_count=len(replaced),
                pruned_count=len(pruned), skipped_unsupported=scan.skipped_unsupported,
                recursive=recursive,
                file_extensions=file_extensions, exclude_patterns=exclude_patterns,
                prune_missing=prune_missing,
                git=bool(git_info),
                git_head=git_info["head"] if git_info else None,
                git_branch=git_info["branch"] if git_info else None,
                git_fingerprint=git_fingerprint,
                last_checked_at=utcnow().isoformat(), last_error=None,
                # A managed clone now holds what the remote had: a probe that
                # found the remote ahead is answered by this sync.
                **({"upstream_head": git_info["head"]} if git_info and (
                    (remember or {}).get("git_url") or (previous_entry or {}).get("git_url")) else {}),
                **(remember or {}),
            )
        except Exception as e:
            logger.warning(f"Could not remember sync folder {root}: {e}")

        # The Updates feed. The first sync of a folder is the initial import,
        # not news, so it records nothing.
        if previous_entry is not None:
            try:
                def rel(p: str) -> str:
                    try:
                        return Path(p).resolve().relative_to(root).as_posix()
                    except ValueError:
                        return Path(p).name

                replaced_set = set(replaced_paths)
                added_names = [rel(fp) for fp in files_to_index
                               if str(Path(fp).resolve()) not in replaced_set]
                label = (git_source.display_name(remembered.get("git_url") or "")
                         if remembered.get("git_url") else root.name) or root.name
                source_changes.record(
                    collection_id, source=str(root), label=label,
                    added=added_names, changed=[rel(p) for p in replaced_paths],
                    removed=[rel(p) for p in pruned_paths],
                    commits=git_source.commits_between(
                        root, previous_entry.get("git_head"), git_info["head"]) if git_info else [],
                    head=git_info["head"] if git_info else None,
                    previous_head=previous_entry.get("git_head"),
                    branch=git_info["branch"] if git_info else None,
                    trigger=trigger,
                )
            except Exception as e:  # noqa: BLE001 - the sync itself succeeded
                logger.warning(f"Could not record change event for {root}: {e}")

        logger.info(
            f"Folder sync {root} -> '{collection_id}': {len(files_to_index)} queued, "
            f"{len(unchanged)} unchanged, {len(replaced)} replaced, {len(pruned)} pruned"
        )
        return {
            "status": "queued" if job_id is not None else "up_to_date",
            "job_id": job_id,
            "path": str(root),
            "files_found": len(files_found),
            "queued": len(files_to_index),
            "skipped_unchanged": len(unchanged),
            "skipped_unsupported": scan.skipped_unsupported,
            "replaced": replaced,
            "replaced_count": len(replaced),
            "pruned": pruned,
            "pruned_count": len(pruned),
            "renamed": renamed,
            "renamed_count": len(renamed),
            "last_synced_at": remembered.get("last_synced_at"),
        }

    def _run_repo_index(
        self,
        job_id: int,
        file_paths: List[str],
        repo_path: str,
        collection_id: str,
        uploaded_by: Optional[str] = None,
        all_pictures: bool = False,
        replaces: Optional[Dict[str, str]] = None,
    ):
        """Run repository indexing in background thread.

        Pictures are sorted first: one a document in the folder points at
        goes to the vision model with that line as context, any other does
        not (services/picture_references.py). ``all_pictures`` sends every
        picture, as a folder index did before.

        ``replaces`` is a sync's map of resolved path -> the old document id
        the file replaces; ``finalize`` carries the old row's governance to
        the new document and then retires the old row.
        """
        from services import picture_references

        self._run_repo_index_inner(
            job_id, file_paths, repo_path, collection_id, uploaded_by,
            all_pictures=all_pictures, replaces=replaces or {},
        )

    def _run_repo_index_inner(
        self,
        job_id: int,
        file_paths: List[str],
        repo_path: str,
        collection_id: str,
        uploaded_by: Optional[str] = None,
        all_pictures: bool = False,
        replaces: Optional[Dict[str, str]] = None,
    ):
        from services import picture_references

        documents_dir = indexer_manager.get_documents_path(collection_id)
        repo = Path(repo_path)
        source_type = self.FOLDER_SYNC_SOURCE_TYPE
        picture_hints: Dict[str, Any] = {}
        if not all_pictures and any(picture_references.is_picture(fp) for fp in file_paths):
            try:
                # The whole folder, not only what this job indexes: a README
                # that has not changed still points at the picture that has.
                everything = self._scan_folder(repo).files if repo.is_dir() else list(file_paths)
                picture_hints = picture_references.hints_for(repo, file_paths, everything)
            except Exception as e:  # noqa: BLE001 - without hints every picture is asked about, as before
                logger.warning(f"Could not work out which pictures {repo_path} refers to: {e}")

        def make_work(source_path: Path) -> _BulkFileWork:
            # Create safe filename preserving relative path structure
            try:
                rel_path = source_path.relative_to(repo)
                safe_filename = str(rel_path).replace('/', '_').replace('\\', '_')
            except ValueError:
                safe_filename = source_path.name
            saved: Dict[str, Path] = {}
            # Where the bytes came from, so a later sync of the same folder
            # can find this document again when the file changes or goes away.
            original = str(source_path.resolve())

            def stage() -> Path:
                saved["path"] = _claim_stored_path(documents_dir, safe_filename)
                shutil.copy2(str(source_path), str(saved["path"]))
                return saved["path"]

            def finalize(indexer, doc_metadata):
                indexer.vector_store.metadata_store.update_document_source(
                    doc_metadata.document_id, source_path=original, source_type=source_type,
                )
                doc_metadata.source_path = original
                doc_metadata.source_type = source_type
                # A sync replacing an older version of this file: the old row
                # is still indexed (it was deliberately kept so the collection
                # never lost its marking while this job waited). Its
                # governance is carried to the new document first, and only
                # then is the old row retired — so no moment exists in which
                # the file's decisions are on neither row.
                old_id = (replaces or {}).get(original)
                if old_id and old_id != doc_metadata.document_id:
                    from services import governance

                    store = indexer.vector_store.metadata_store
                    old_row = store.get_document_info(old_id)
                    if old_row is not None:
                        fields: Dict[str, Any] = {}
                        if old_row.get("classification"):
                            fields["classification"] = old_row["classification"]
                        if old_row.get("sensitivity"):
                            fields["sensitivity"] = old_row["sensitivity"]
                        if old_row.get("policy_status") == "quarantined":
                            fields["policy_status"] = "quarantined"
                            fields["policy_flags"] = old_row.get("policy_flags")
                        if fields:
                            store.set_document_governance(doc_metadata.document_id, **fields)
                        if fields.get("policy_status") == "quarantined":
                            audit.record("document.quarantined", actor=uploaded_by,
                                         collection_id=collection_id,
                                         document_id=doc_metadata.document_id,
                                         detail={"filename": doc_metadata.filename,
                                                 "replaces": old_id})
                        try:
                            governance.remove_document(
                                collection_id, old_id, actor=uploaded_by,
                                action="document.sync_replace", save=False,
                            )
                        except KeyError:
                            pass  # an earlier job already retired it
                        except Exception as e:  # noqa: BLE001 - the new version is indexed
                            logger.warning(f"Could not retire the previous version of "
                                           f"{doc_metadata.filename}: {e}")
                        # The staged copy took a suffixed name (the previous
                        # version's file was still in the library when it was
                        # claimed). With that file now gone, the replacement
                        # takes over the plain name its source always had.
                        staged = saved.get("path")
                        old_name = old_row.get("filename")
                        if staged is not None and old_name and staged.name != old_name \
                                and not (documents_dir / old_name).exists():
                            try:
                                staged.rename(documents_dir / old_name)
                                store.set_document_filename(doc_metadata.document_id, old_name)
                                doc_metadata.filename = old_name
                            except OSError as e:
                                logger.warning(f"Kept {staged.name}: could not take over "
                                               f"{old_name} ({e})")

            def cleanup():
                # Clean up copied file
                try:
                    path = saved.pop("path", None)
                    if path is not None:
                        path.unlink(missing_ok=True)
                except Exception:
                    pass

            return _BulkFileWork(display_name=safe_filename, stage=stage, finalize=finalize,
                                 cleanup=cleanup, size_bytes=_size_of(source_path),
                                 picture_hint=picture_hints.get(picture_references.key(source_path)),
                                 item_key=str(source_path))

        logger.info(
            f"Starting repo index job {job_id}: {len(file_paths)} files from {repo_path}"
        )
        works = [make_work(Path(fp)) for fp in file_paths]
        self._process_bulk_job(job_id, works, collection_id, uploaded_by=uploaded_by)

    def _make_file_progress_callback(
        self,
        job_id: int,
        filename: str,
        idx: int,
        total_files: int,
        write_job: Callable[..., None],
    ):
        """Per-file phase-weighted progress callback for the single-file path."""
        phase_weights = {"extracting": 0.2, "chunking": 0.1, "embedding": 0.6, "saving": 0.1}
        phase_starts = {"extracting": 0, "chunking": 0.2, "embedding": 0.3, "saving": 0.9}

        def progress_callback(
            phase: str,
            progress: int,
            detail: str = None,
            chunks_done: int = 0,
            chunks_total: int = 0,
        ):
            file_progress = phase_starts.get(phase, 0) + (
                phase_weights.get(phase, 0) * progress / 100
            )
            overall = ((idx - 1) + file_progress) / total_files * 100

            write_job(
                phase=phase,
                phase_progress=progress,
                phase_detail=detail,
                chunks_processed=chunks_done,
                chunks_total=chunks_total,
            )
            self._broadcast_event(ProgressEvent(
                job_id=job_id,
                event_type="phase_progress",
                phase=phase,
                current_file=filename,
                file_index=idx,
                total_files=total_files,
                phase_progress=progress,
                phase_detail=detail,
                chunks_processed=chunks_done,
                chunks_total=chunks_total,
                overall_percent=overall,
            ))

        return progress_callback

    def _process_bulk_job(self, job_id: int, works: List[_BulkFileWork], collection_id: str,
                          uploaded_by: Optional[str] = None):
        """Shared bulk pipeline behind local-index and repo-index jobs.

        Extraction/chunking runs in a small worker pool while chunks accumulate
        across files; each flush embeds one large batch (so EMBED_BATCH_SIZE
        batches actually fill, the encode lock still taken per internal batch)
        and persists chunk rows, BM25 entries, FAISS vectors, and document rows
        as single batched writes. Files are consumed and reported strictly in
        submission order, so per-file progress events and the processed_files
        counter behave like the old one-file-at-a-time loop.
        """
        from services import governance, picture_references, upload_failures

        results = {
            "documents_processed": 0,
            "total_pages": 0,
            "total_chunks": 0,
            "document_ids": [],
            "failed_files": [],
            # Files read without trouble that hold nothing to search (an icon,
            # an empty file): counted by kind, with a few names of each, and
            # kept out of failed_files, which is for what went wrong.
            "nothing_to_index": {"count": 0, "kinds": {}, "examples": {}},
        }
        total_files = len(works)
        resolved = 0  # files fully persisted or failed
        # SSE events stay per-file, but the upload_jobs row (read by the
        # polling endpoint) only needs a few writes per second. Throttled
        # updates are merged rather than dropped: dropping them outright
        # meant a job whose last few writes all landed inside one window
        # kept reporting a file it had long since finished.
        last_db_write = 0.0
        deferred: Dict[str, Any] = {}

        def write_job(force: bool = False, **fields):
            nonlocal last_db_write
            deferred.update(fields)
            now = time.monotonic()
            if force or now - last_db_write >= 0.5:
                app_db.update_upload_job(job_id, **deferred)
                deferred.clear()
                last_db_write = now

        try:
            app_db.update_upload_job(job_id, status="running")
            # A job started some other way than through a route (a watched
            # folder's sync) meets the same rule the routes apply.
            from services.reindex_service import REINDEXING_REFUSAL, is_reindexing
            if is_reindexing(collection_id):
                raise RuntimeError(REINDEXING_REFUSAL)
            indexer = indexer_manager.get_indexer(collection_id)
            # One clear job error up front beats fetching and extracting every
            # file only to fail each at the embedding step. A model that is
            # merely out of reach is no reason to stop: the files index for
            # keyword search and get their vectors when it is back.
            try:
                ensure_embedding_ready(indexer.embedding_service)
            except EmbeddingDimensionMismatch:
                raise
            except EmbeddingUnavailable as e:
                logger.warning(f"Job {job_id}: indexing for keyword search only: {e}")

            def skip_file(idx: int, work: _BulkFileWork, error: "upload_failures.NothingToIndex"):
                """Close out a file that holds nothing to search. Not a failure."""
                nonlocal resolved
                resolved += 1
                storage_quota.release(collection_id, work.held_bytes)
                work.held_bytes = 0
                kind = "empty" if error.kind == "no_text" and work.size_bytes == 0 else error.kind
                nothing = results["nothing_to_index"]
                nothing["count"] += 1
                nothing["kinds"][kind] = nothing["kinds"].get(kind, 0) + 1
                names = nothing["examples"].setdefault(kind, [])
                if len(names) < _NOTHING_EXAMPLES:
                    names.append(work.display_name)
                logger.info(f"Nothing to index in {work.display_name} (job {job_id}): {kind}")
                if work.cleanup:
                    try:
                        work.cleanup()
                    except Exception as cleanup_error:
                        logger.warning(f"Cleanup failed for {work.display_name}: {cleanup_error}")
                write_job(processed_files=resolved)
                if work.item_key:
                    self.checkpoint_item(job_id, work.item_key)
                self._broadcast_event(ProgressEvent(
                    job_id=job_id,
                    event_type="file_skipped",
                    phase=UploadPhase.COMPLETED.value,
                    current_file=work.display_name,
                    file_index=idx,
                    total_files=total_files,
                    overall_percent=(resolved / total_files) * 100,
                ))

            def fail_file(idx: int, work: _BulkFileWork, error: Exception):
                nonlocal resolved
                if isinstance(error, upload_failures.NothingToIndex):
                    skip_file(idx, work, error)
                    return
                resolved += 1
                storage_quota.release(collection_id, work.held_bytes)
                work.held_bytes = 0
                logger.error(
                    f"Failed to index {work.display_name} (job {job_id}, collection "
                    f"'{collection_id}', {type(error).__name__}): {error}"
                )
                # D1: the reason and the next step beside the raw error.
                entry = {"error": str(error), **upload_failures.explain(work.display_name, error)}
                if (work.staged_source is not None and work.staged_source.exists()
                        and upload_failures.retryable(error)):
                    # An opaque handle (staging folder and name), never a path.
                    entry["retry"] = f"{work.staged_source.parent.name}/{work.staged_source.name}"
                    work.keep_for_retry = True
                error_code = getattr(error, "code", None)
                if error_code:
                    entry["code"] = error_code
                results["failed_files"].append(entry)
                if work.cleanup:
                    try:
                        work.cleanup()
                    except Exception as cleanup_error:
                        logger.warning(
                            f"Cleanup failed for {work.display_name}: {cleanup_error}"
                        )
                write_job(processed_files=resolved)
                self._broadcast_event(ProgressEvent(
                    job_id=job_id,
                    event_type="file_error",
                    phase=UploadPhase.FAILED.value,
                    current_file=work.display_name,
                    file_index=idx,
                    total_files=total_files,
                    error=str(error),
                ))

            def complete_file(idx: int, work: _BulkFileWork, doc_metadata):
                nonlocal resolved
                # The row is committed: it now counts through SUM(file_size).
                storage_quota.release(collection_id, work.held_bytes)
                work.held_bytes = 0
                try:
                    with collection_write_lock(collection_id):
                        if work.finalize:
                            work.finalize(indexer, doc_metadata)
                        collection_service.add_document(collection_id, doc_metadata.document_id)
                        governance.retire_older_versions(
                            collection_id, indexer, doc_metadata.document_id, actor=uploaded_by,
                        )
                except Exception as e:
                    fail_file(idx, work, e)
                    return
                resolved += 1
                results["documents_processed"] += 1
                results["total_pages"] += doc_metadata.total_pages
                results["total_chunks"] += doc_metadata.total_chunks
                results["document_ids"].append(doc_metadata.document_id)
                write_job(processed_files=resolved, phase=UploadPhase.COMPLETED.value)
                if work.item_key:
                    self.checkpoint_item(job_id, work.item_key)
                self._broadcast_event(ProgressEvent(
                    job_id=job_id,
                    event_type="file_complete",
                    phase=UploadPhase.COMPLETED.value,
                    current_file=work.display_name,
                    file_index=idx,
                    total_files=total_files,
                    overall_percent=(resolved / total_files) * 100,
                    chunks_total=doc_metadata.total_chunks,
                ))
                logger.info(
                    f"Indexed {work.display_name}: {doc_metadata.total_pages} pages, "
                    f"{doc_metadata.total_chunks} chunks"
                )

            def cleanup_one(work: _BulkFileWork):
                """Release quota reservation and remove any staged copy for one file."""
                held = work.held_bytes
                if held:
                    work.held_bytes = 0
                    storage_quota.release(collection_id, held)
                if work.cleanup:
                    try:
                        work.cleanup()
                    except Exception as cleanup_error:
                        logger.warning(
                            f"Cleanup failed for {work.display_name}: {cleanup_error}"
                        )

            def discard(entries):
                """Give back the staged copies of files that will not be indexed."""
                for entry in entries:
                    cleanup_one(entry[1])

            chunks_since_save = 0
            last_save_at = time.monotonic()

            def maybe_checkpoint(added_chunks: int):
                """Periodically flush FAISS to disk during large jobs so a crash
                or OOM never loses hours of already-committed SQLite chunks."""
                nonlocal chunks_since_save, last_save_at
                chunks_since_save += max(0, int(added_chunks))
                if results["documents_processed"] <= 0:
                    return
                now = time.monotonic()
                if chunks_since_save >= CHECKPOINT_CHUNKS or now - last_save_at >= CHECKPOINT_SECONDS:
                    try:
                        indexer.save_index()
                        chunks_since_save = 0
                        last_save_at = now
                    except Exception as checkpoint_error:
                        logger.warning(
                            f"Checkpoint save failed mid-job {job_id}: {checkpoint_error}"
                        )

            def finish_cancelled():
                """Close the job out as cancelled (or interrupted on shutdown).
                Indexed files are kept and flushed to disk."""
                if results["documents_processed"] > 0:
                    # Keep the on-disk FAISS index consistent with the chunk
                    # rows already committed to SQLite.
                    indexer.save_index()
                if self._is_stalled(job_id):
                    # Stall watchdog already failed the job and freed its slot;
                    # do not overwrite the stall status or error.
                    return
                if self._is_shutdown_stop(job_id):
                    logger.info(
                        f"Job {job_id} paused for server shutdown after "
                        f"{results['documents_processed']}/{total_files} files"
                    )
                    app_db.update_upload_job(
                        job_id,
                        status="failed",
                        processed_files=resolved,
                        current_file=None,
                        error=INTERRUPTED_REASON,
                        result_summary=json.dumps(results),
                    )
                    self._broadcast_event(ProgressEvent(
                        job_id=job_id,
                        event_type="job_error",
                        phase=UploadPhase.FAILED.value,
                        error=INTERRUPTED_REASON,
                    ))
                    return
                logger.info(
                    f"Job {job_id} cancelled by user after "
                    f"{results['documents_processed']}/{total_files} files"
                )
                app_db.update_upload_job(
                    job_id,
                    status="cancelled",
                    processed_files=resolved,
                    current_file=None,
                    error=(
                        f"Cancelled after indexing {results['documents_processed']} "
                        f"of {total_files} file(s)"
                    ),
                    result_summary=json.dumps(results),
                )
                self._broadcast_event(ProgressEvent(
                    job_id=job_id,
                    event_type="job_cancelled",
                    phase="cancelled",
                    error="Cancelled by user",
                ))

            def persist_batch(batch):
                """Embed + persist a list of (idx, work, prepared) in one pass."""
                if not batch:
                    return
                if self._is_cancelled(job_id):
                    # Embedding a batch is the long pole and cannot be
                    # interrupted once started, so the check belongs here:
                    # refusing to start another batch is what makes Cancel
                    # take effect on a job whose files all extracted early.
                    discard(batch)
                    return
                chunks_total = sum(len(p.chunks) for _, _, p in batch)
                resolved_before = resolved
                detail = (
                    f"Embedding {chunks_total} chunks from {len(batch)} files"
                    if len(batch) > 1 else f"Embedding {chunks_total} chunks"
                )
                last_idx, last_work, _ = batch[-1]

                def embed_progress(done: int, total: int):
                    percent = min(100, int(done / total * 100)) if total else 100
                    write_job(
                        phase=UploadPhase.EMBEDDING.value,
                        phase_progress=percent,
                        phase_detail=detail,
                        chunks_processed=done,
                        chunks_total=total,
                    )
                    self._broadcast_event(ProgressEvent(
                        job_id=job_id,
                        event_type="phase_progress",
                        phase=UploadPhase.EMBEDDING.value,
                        current_file=last_work.display_name,
                        file_index=last_idx,
                        total_files=total_files,
                        phase_progress=percent,
                        phase_detail=detail,
                        chunks_processed=done,
                        chunks_total=total,
                        overall_percent=(
                            (resolved_before + (done / total) * len(batch))
                            / total_files * 100
                        ) if total else 0,
                    ))

                try:
                    metas = indexer.index_prepared_documents(
                        [p for _, _, p in batch],
                        progress_callback=embed_progress,
                    )
                except Exception as e:
                    # One poisoned file must not sink its whole batch: retry
                    # each file alone so only the real culprit(s) fail.
                    # Re-persisting a chunk_id is idempotent (INSERT OR
                    # REPLACE + stale-vector eviction), so a partially
                    # persisted batch is safe to retry.
                    logger.warning(
                        f"Bulk batch of {len(batch)} files failed ({e}); retrying per file"
                    )
                    added_chunks = 0
                    for i, (idx, work, prep) in enumerate(batch):
                        if self._is_cancelled(job_id):
                            discard(batch[i:])
                            break
                        try:
                            meta = indexer.index_prepared_documents([prep])[0]
                            complete_file(idx, work, meta)
                            added_chunks += meta.total_chunks
                        except Exception as file_error:
                            fail_file(idx, work, file_error)
                    if added_chunks:
                        maybe_checkpoint(added_chunks)
                    return

                added_chunks = 0
                for (idx, work, _), meta in zip(batch, metas):
                    complete_file(idx, work, meta)
                    added_chunks += meta.total_chunks
                maybe_checkpoint(added_chunks)

            # document id -> the first file of this job with those bytes
            claimed: Dict[str, str] = {}
            twins_lock = threading.Lock()
            documents_dir = indexer_manager.get_documents_path(collection_id)

            batcher = ChunkBatcher(settings.bulk_flush_chunks)
            max_workers = max(1, settings.bulk_extract_workers)
            executor = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix=f"extract-job-{job_id}",
            )

            def stage_and_prepare(work: _BulkFileWork):
                # Storage cap first: a refused file is never copied or read.
                work.held_bytes = storage_quota.take(
                    collection_id, work.size_bytes, work.display_name
                )
                index_path = work.stage()
                if work.staged_source is not None:
                    # A browser upload whose bytes are already a source here
                    # under another name, or are another file of this job.
                    document_id = governance.content_hash_of(index_path)[:16]
                    with twins_lock:
                        first = claimed.setdefault(document_id, work.display_name)
                    if first != work.display_name:
                        raise upload_failures.DuplicateSource(work.display_name, first)
                    twin = governance.twin_under_another_name(
                        indexer.vector_store.metadata_store, documents_dir, document_id, index_path.name)
                    if twin:
                        raise upload_failures.DuplicateSource(work.display_name, governance.twin_name(twin))
                with picture_references.using(work.picture_hint):
                    return index_path, indexer.prepare_document(
                        index_path, index_path.name,
                        collection_id=collection_id, uploaded_by=uploaded_by,
                    )

            def drain_cancelled_futures(entries):
                """Clean up in-flight extraction futures within a bounded window.

                Futures that are still running past the deadline get a done
                callback so their staged copies and quota reservations are
                still reclaimed the moment the worker returns.
                """
                executor.shutdown(wait=False, cancel_futures=True)
                deadline = time.monotonic() + CANCEL_DRAIN_SECONDS
                for _idx, work, future in entries:
                    if future.cancel():
                        cleanup_one(work)
                        continue
                    remaining = max(0.0, deadline - time.monotonic())
                    try:
                        future.result(timeout=remaining)
                    except FutureTimeout:
                        future.add_done_callback(lambda _f, w=work: cleanup_one(w))
                        continue
                    except Exception:
                        pass
                    cleanup_one(work)

            work_iter = iter(enumerate(works, 1))
            pending = deque()

            def submit_next():
                try:
                    idx, work = next(work_iter)
                except StopIteration:
                    return
                pending.append((idx, work, executor.submit(stage_and_prepare, work)))

            try:
                # Bounded lookahead: a 75k-file job never holds more than a
                # window of extracted chunks waiting in futures.
                for _ in range(max_workers * 2):
                    submit_next()

                while pending:
                    if self._is_cancelled(job_id):
                        drain_cancelled_futures(list(pending))
                        discard(batcher.drain())
                        finish_cancelled()
                        return

                    idx, work, future = pending.popleft()
                    submit_next()

                    self._broadcast_event(ProgressEvent(
                        job_id=job_id,
                        event_type="file_start",
                        phase=UploadPhase.EXTRACTING.value,
                        current_file=work.display_name,
                        file_index=idx,
                        total_files=total_files,
                        overall_percent=(resolved / total_files) * 100,
                    ))
                    write_job(
                        current_file=work.display_name,
                        processed_files=resolved,
                        phase=UploadPhase.EXTRACTING.value,
                    )
                    logger.info(f"Indexing ({idx}/{total_files}): {work.display_name}")

                    cancelled_while_waiting = False
                    try:
                        while True:
                            try:
                                index_path, prepared = future.result(timeout=FUTURE_POLL_SECONDS)
                                break
                            except FutureTimeout:
                                if self._is_cancelled(job_id):
                                    cancelled_while_waiting = True
                                    break
                    except Exception as e:
                        fail_file(idx, work, e)
                        continue

                    if cancelled_while_waiting:
                        pending.appendleft((idx, work, future))
                        drain_cancelled_futures(list(pending))
                        discard(batcher.drain())
                        finish_cancelled()
                        return

                    if prepared is None:
                        # Tabular file (structured-only path): flush what's
                        # pending first so completion events stay ordered,
                        # then index it through the single-file path.
                        persist_batch(batcher.drain())
                        if self._is_cancelled(job_id):
                            pending.appendleft((idx, work, future))
                            drain_cancelled_futures(list(pending))
                            finish_cancelled()
                            return
                        try:
                            doc_metadata = indexer.index_document_with_progress(
                                index_path,
                                index_path.name,
                                progress_callback=self._make_file_progress_callback(
                                    job_id, work.display_name, idx, total_files, write_job
                                ),
                                collection_id=collection_id,
                                uploaded_by=uploaded_by,
                            )
                        except Exception as e:
                            fail_file(idx, work, e)
                            continue
                        complete_file(idx, work, doc_metadata)
                        maybe_checkpoint(doc_metadata.total_chunks)
                        continue

                    persist_batch(batcher.add((idx, work, prepared), len(prepared.chunks)))

                persist_batch(batcher.drain())
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

            if self._is_cancelled(job_id):
                # Extraction can finish well ahead of embedding, so a job
                # cancelled late lands here rather than in the loop above.
                finish_cancelled()
                return

            if results["documents_processed"] > 0:
                indexer.save_index()

            if self._is_stalled(job_id):
                return

            # A4: the new papers' records are read next, as a Library job of
            # their own, queued before this job reads as complete so the
            # Library finds it when it refreshes. Nothing it does can change
            # how this job ends.
            from services.research import auto as library_auto
            library_auto.analyze_after_index(collection_id, results["document_ids"], created_by=uploaded_by)

            app_db.update_upload_job(
                job_id,
                status="completed",
                processed_files=total_files,
                current_file=None,
                phase=UploadPhase.COMPLETED.value,
                result_summary=json.dumps(results),
            )
            self._broadcast_event(ProgressEvent(
                job_id=job_id,
                event_type="job_complete",
                phase=UploadPhase.COMPLETED.value,
                total_files=total_files,
                overall_percent=100.0,
            ))
            logger.info(
                f"Bulk index job {job_id} completed: "
                f"{results['documents_processed']}/{total_files} files, "
                f"{len(results['failed_files'])} failed, "
                f"{results['nothing_to_index']['count']} with nothing to index"
            )

        except Exception as e:
            logger.error(
                f"Bulk index job {job_id} failed (collection '{collection_id}', "
                f"{type(e).__name__}): {e}"
            )
            error_code = getattr(e, "code", None)
            if error_code:
                results["error_code"] = error_code
            # Best effort: keep the on-disk FAISS index consistent with the
            # chunk rows already committed to SQLite before the crash.
            if results["documents_processed"] > 0:
                try:
                    indexer.save_index()
                except Exception as save_error:
                    logger.error(f"Could not save index after job failure: {save_error}")
            if not self._is_stalled(job_id):
                ops_counters.incr("jobs_failed", "index")
                app_db.update_upload_job(
                    job_id,
                    status="failed",
                    phase=UploadPhase.FAILED.value,
                    error=str(e),
                    result_summary=json.dumps(results),
                )
                self._broadcast_event(ProgressEvent(
                    job_id=job_id,
                    event_type="job_error",
                    phase=UploadPhase.FAILED.value,
                    error=str(e),
                ))

        finally:
            # Files staged but never committed (cancellation, or a crash
            # mid-batch) still hold bytes against the collection's cap.
            # Nothing else gives them back, and a leaked reservation makes
            # the collection look full until the process restarts.
            for work in works:
                if work.held_bytes:
                    storage_quota.release(collection_id, work.held_bytes)
                    work.held_bytes = 0
            # The job's thread slot is released by _run_job, which owns it
            # for the whole run including the parts outside this pipeline.


# Global instance
upload_service = UploadService()
