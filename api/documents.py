"""Document upload, indexing, and management endpoints."""

import logging
import json
import asyncio
import os
import tempfile
import time
from typing import Any, Dict, List, Optional
from pathlib import Path
import shutil

from fastapi import Form, HTTPException, Query, Response, UploadFile, File, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

import config
from services.document_extractor import (
    is_supported_file, is_supported_upload, unsupported_reason,
)
from services import pii_detector, upload_failures
from services.prompt_injection_detector import apply_suppressions
from services.custom_file_types import registry as custom_types
from services.collection_locks import collection_write_lock
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from models.schemas import (
    UploadResponse,
    UploadJobResponse,
    DocumentListResponse,
    DocumentMetadata,
    DocumentChunksResponse,
    DocumentChunkView,
    RepoUploadRequest,
    RepoUploadResponse,
    SyncFolderRequest,
    SyncGitRequest,
    SyncWatchRequest,
    SyncFolderResponse,
    SyncFolderRecord,
    SyncFoldersResponse,
)
from services.upload_service import new_staged_path, upload_service
from services.safe_names import safe_upload_name
from services.form_field_extractor import (
    extract_form_fields,
    estimate_form_likelihood,
    is_form_like_text,
)
from services import audit, data_controls, figures, git_source, governance, local_roots, page_preview, pasted_text, source_changes, source_watcher, storage_quota
from services.content_policy import BlockedContentError, ContentRejectedError
from services.storage_quota import StorageLimitExceeded
from services.link_fetcher import LinkError, LinkRefused, link_indexing_available, validate_link

from fastapi import APIRouter, Request
from api.deps import (
    get_indexer,
    require_admin,
    require_collection_access,
)
from middleware.upload_limit import max_upload_file_bytes, too_large_message
from middleware.user_context import get_request_user

logger = logging.getLogger(__name__)

router = APIRouter()


def _require_write(collection_id: str) -> None:
    """Reject callers whose access to the collection is read-only (or absent).

    Read access is enforced by get_indexer for every endpoint; the mutating
    endpoints (upload, index, delete) additionally require write access.
    """
    require_collection_access(collection_id, get_request_user(), write=True)


def _require_ingest(collection_id: str) -> None:
    """Write access plus the acceptable-use acknowledgement.

    Every path that adds sources — upload, staged upload, repo index, local
    index — comes through here, so the AUP gate has exactly one place to
    live. Deletion deliberately does not: refusing the policy must not
    trap someone's existing documents in the index.
    """
    _require_write(collection_id)
    governance.require_aup(get_request_user())
    _refuse_while_reindexing(collection_id)


def _refuse_while_reindexing(collection_id: str) -> None:
    """A full re-index rebuilds the collection in a second copy of its index
    and swaps it in at the end. A source added or removed meanwhile is not in
    that copy: an upload that answered 201 was gone when the re-index
    finished, with its file left on disk. Bulk delete always refused; every
    other way of changing the sources does now."""
    from services.reindex_service import REINDEXING_REFUSAL, is_reindexing

    if is_reindexing(collection_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=REINDEXING_REFUSAL)


# The action an unrestricted server path needs an operator for (see below).
_ANY_SERVER_PATH = "add a folder on the server as a source while LOCAL_SOURCE_ROOTS is unset"


def _require_allowed_path(path: str) -> None:
    """LOCAL_SOURCE_ROOTS, checked before anything touches the disk, so a refusal
    says nothing about whether the path exists.

    Unset, the limit allows any path the server can read. That suits one
    person's own machine, where ``require_admin`` is a no-op. On a shared
    deployment it would let any writer index the server's own files (its
    ``.env``, another tenant's data) and then search them, so there it is an
    operator's call until LOCAL_SOURCE_ROOTS says which folders are fair game.
    """
    if not local_roots.allowed(path):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=local_roots.REFUSAL)
    if not local_roots.restricted():
        require_admin(_ANY_SERVER_PATH)


def _may_read_any_server_path() -> bool:
    """Whether this caller may name a server path outside the collection's own
    staging folder while LOCAL_SOURCE_ROOTS is unset (see above)."""
    try:
        require_admin(_ANY_SERVER_PATH)
        return True
    except HTTPException:
        return False


def _is_policy_refusal(error: Exception) -> bool:
    return isinstance(error, (BlockedContentError, ContentRejectedError))


def _is_unreadable_file(error: Exception) -> bool:
    """The file itself cannot be read: damaged, not the format its name says,
    or over a parsing limit. The caller's problem, so never a 500."""
    from services.extract_sandbox import ExtractionLimitExceeded
    from services.format_readers import ArchiveLimitError
    from services.pra.readers.base import PraFormatError

    return isinstance(error, (PraFormatError, ArchiveLimitError, ExtractionLimitExceeded))


def _upload_size(file: UploadFile) -> int:
    """Bytes of an upload before it is written anywhere.

    Starlette records the size once the body is spooled; a streamed body
    can leave it None, so fall back to seeking the spool.
    """
    size = getattr(file, "size", None)
    if isinstance(size, int) and size >= 0:
        return size
    try:
        spool = file.file
        pos = spool.tell()
        spool.seek(0, 2)
        end = spool.tell()
        spool.seek(pos)
        return max(0, end - pos)
    except Exception:
        return 0


class UploadTooLarge(ValueError):
    """One uploaded file over MAX_UPLOAD_FILE_MB."""


def _check_upload_file_size(file: UploadFile) -> None:
    """MAX_UPLOAD_FILE_MB for each file, before it is staged.

    middleware/upload_limit.py has already answered 413 to a request declared
    larger than one file may be; this catches a file inside a request that
    passed that check.
    """
    limit = max_upload_file_bytes()
    if limit and _upload_size(file) > limit:
        raise UploadTooLarge(too_large_message(limit))


def _content_disposition(disposition: str, filename: str) -> str:
    """A header value that survives any filename.

    HTTP headers are Latin-1; a filename with an em dash or accented letter
    (every page named after its <title>, plenty of uploads) used to make the
    response fail with a 500. The ASCII form is the fallback older clients
    read; filename* carries the real name per RFC 5987.
    """
    from urllib.parse import quote
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").replace('"', "").replace("\\", "")
    ascii_name = ascii_name.strip() or "document"
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def _storage_error(error: StorageLimitExceeded) -> HTTPException:
    """The per-collection cap answers 413 with the numbers the UI needs; a
    disk short of MIN_FREE_DISK_MB answers 507."""
    return HTTPException(status_code=error.status_code, detail=error.to_detail())


def _upload_collection(in_url: Optional[str], in_form: Optional[str]) -> str:
    """The collection an upload is for, from the URL or from the form beside the files.

    Only the URL was read, while the browser sent it in the form. Every file
    added from a browser to a collection other than Default was therefore
    staged under Default, and its index job, finding a path outside its own
    staging folder, recorded a reference to that temporary copy instead of
    storing the file. Both places are read now, and they must agree.
    """
    # A caller inside the server passes one of them and leaves the other at
    # its FastAPI default, which is not a string.
    in_url = in_url.strip() if isinstance(in_url, str) else ""
    in_form = in_form.strip() if isinstance(in_form, str) else ""
    if in_url and in_form and in_url != in_form:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"collection_id: the address says '{in_url}' and the form says '{in_form}'. Send one.",
        )
    return in_url or in_form or "default"


def _unsupported_message(filename: str) -> str:
    """Why a file was refused: the specific reason, plus any admin-registered types."""
    reason = unsupported_reason(filename)
    custom = custom_types.extensions()
    if custom:
        reason += f" Custom types registered here: {', '.join(sorted(custom))}."
    return reason


@router.post(
    "/documents/upload",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and index documents (PDF, TXT, DOCX, CSV)",
    tags=["documents"],
)
def upload_documents(  # sync: extraction+embedding run in FastAPI's threadpool, not on the event loop
    files: List[UploadFile] = File(...),
    collection_id: Optional[str] = Query(None),
    collection_id_field: Optional[str] = Form(None, alias="collection_id"),
    metadata: Optional[str] = Form(None),
) -> UploadResponse:
    """
    Upload one or more documents and automatically index their contents.

    Supported formats: PDF, TXT, DOCX, CSV

    Args:
        files: List of files to upload
        collection_id: Collection to add documents to (default: "default")

    Returns metadata about the indexed documents including page and chunk counts.
    """
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No files provided",
        )

    # Get indexer for the collection
    collection_id = _upload_collection(collection_id, collection_id_field)
    _require_ingest(collection_id)
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        )

    # Validate optional custom metadata JSON up front so a bad payload fails fast
    from services.custom_metadata import normalize_metadata_payload, parse_metadata_json
    try:
        upload_metadata = parse_metadata_json(metadata)
        if upload_metadata:
            normalize_metadata_payload(upload_metadata)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # Get document directory for this collection
    document_dir = indexer_manager.get_documents_path(collection_id)

    # Validate all files have supported extensions and safe names
    for file in files:
        if not file.filename:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Every uploaded file must have a filename",
            )
        if not is_supported_upload(file.filename, file.file):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File {file.filename} has unsupported type. {_unsupported_message(file.filename)}",
            )

    indexed_docs = []
    failed_docs = []
    policy_refusals = 0
    storage_refusals = 0
    unreadable_files = 0
    plainly_said = 0
    total_pages = 0
    total_chunks = 0
    uploaded_by = get_request_user()

    for file in files:
        try:
          _check_upload_file_size(file)
          # The cap is checked before a single byte lands in the collection,
          # and the reservation holds until the row is committed so parallel
          # uploads into one collection cannot jointly overshoot it.
          with storage_quota.reserve(collection_id, _upload_size(file), file.filename):
            # Save uploaded file to collection's document directory
            # Preserve relative path context by replacing separators with underscores
            # This handles folder uploads where file.filename may be "src/utils/helper.py"
            # Converting to "src_utils_helper.py" prevents collisions and preserves context
            # (services/safe_names.py: also drives, devices and over-long names.)
            safe_filename = safe_upload_name(file.filename)
            # Indexed from a private folder, and only then moved to its name: a
            # re-upload that fails must leave the version already there.
            with collection_write_lock(collection_id), tempfile.TemporaryDirectory(
                dir=document_dir.parent, prefix=".upload-", ignore_cleanup_errors=True,
            ) as staging:
                staged = Path(staging) / safe_filename
                with open(staged, "wb") as f:
                    shutil.copyfileobj(file.file, f)

                # The same bytes under another name are already a source here.
                store = indexer.vector_store.metadata_store
                document_id = governance.content_hash_of(staged)[:16]
                twin = governance.twin_under_another_name(store, document_dir, document_id, safe_filename)
                if twin:
                    raise upload_failures.DuplicateSource(safe_filename, governance.twin_name(twin))
                was_here = store.get_document_info(document_id) is not None

                # Index the document
                doc_metadata = indexer.index_document(
                    staged, safe_filename,
                    collection_id=collection_id, uploaded_by=uploaded_by,
                )
                try:
                    os.replace(staged, document_dir / safe_filename)

                    # Register document with collection
                    collection_service.add_document(collection_id, doc_metadata.document_id)
                    if upload_metadata:
                        store.set_document_metadata(doc_metadata.document_id, upload_metadata, merge=True)
                    governance.retire_older_versions(collection_id, indexer, doc_metadata.document_id, actor=uploaded_by)
                except Exception:
                    # Indexed, but its file could not be put in place (a
                    # locked file on Windows, a busy database). Left as it
                    # was, the source was listed and searchable with no file,
                    # and its missing file stopped every later re-index.
                    if not was_here:
                        try:
                            indexer.delete_document(doc_metadata.document_id)
                            collection_service.remove_document(collection_id, doc_metadata.document_id)
                            indexer.save_index()
                        except Exception as undo:  # noqa: BLE001
                            logger.error(f"Could not undo the half-added {safe_filename}: {undo}")
                    raise
            logger.info(f"Saved uploaded file: {safe_filename} to collection {collection_id}")

            indexed_docs.append(doc_metadata.document_id)
            total_pages += doc_metadata.total_pages
            total_chunks += doc_metadata.total_chunks

        except Exception as e:
            if isinstance(e, (StorageLimitExceeded, UploadTooLarge)):
                storage_refusals += 1
                logger.warning(f"Refused {file.filename}: {e}")
            elif _is_policy_refusal(e):
                policy_refusals += 1
                logger.warning(f"Refused {file.filename}: {e}")
            elif _is_unreadable_file(e):
                unreadable_files += 1
                logger.warning(f"Could not read {file.filename}: {e}")
            elif upload_failures.callers_problem(e, file.filename):
                # An empty file, a damaged one, a name too long to store, a
                # duplicate: about the file, not the server. These answered
                # 500 with the raw error, which can name a server path.
                plainly_said += 1
                logger.warning(f"Could not add {file.filename}: {e}")
            else:
                logger.error(f"Failed to index {file.filename}: {e}")
            # D1: the reason and the next step, not only the raw error.
            failed_docs.append({"error": str(e), **upload_failures.explain(file.filename, e)})
            # Continue processing remaining files

    # Persist the index if any documents were successfully indexed
    if indexed_docs:
        indexer.save_index()
        audit.record("document.upload", collection_id=collection_id,
                     detail={"files": [f.filename for f in files][:50],
                             "document_ids": indexed_docs[:50],
                             "indexed": len(indexed_docs), "failed": len(failed_docs)})
        # A4: read the new papers' records in the background (no model).
        from services.research import auto as library_auto
        library_auto.analyze_after_index(collection_id, indexed_docs, created_by=uploaded_by)

    # Build response message
    if failed_docs and not indexed_docs:
        # All files failed. A policy or storage refusal is the caller's
        # problem, not the server's, so it reports as 422/413 rather than 500.
        error_details = "; ".join([f"{f['filename']}: {f['error']}" for f in failed_docs])
        if storage_refusals == len(failed_docs):
            raise HTTPException(
                status_code=413,
                detail=error_details,
            )
        callers = policy_refusals + storage_refusals + unreadable_files + plainly_said == len(failed_docs)
        if callers and plainly_said:
            # The reason and the next step for each file. The raw error, which
            # can name a server path, stays in the log.
            said = "; ".join(f"{f['filename']}: {f['reason']} {f['fix']}" for f in failed_docs[:5])
            more = f" (and {len(failed_docs) - 5} more)" if len(failed_docs) > 5 else ""
            detail = (said if len(failed_docs) == 1
                      else f"None of the {len(failed_docs)} files could be added. {said}{more}")
        else:
            # A policy refusal or a reader's own verdict is written for the
            # person who uploaded the file, so it is passed on as it is.
            detail = f"All files failed to index. Errors: {error_details}"
        raise HTTPException(
            status_code=422 if callers else status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=detail,
        )

    if failed_docs:
        # Partial success
        failed_names = [f"{f['filename']} ({f['reason']})" for f in failed_docs]
        message = f"Indexed {len(indexed_docs)} document(s) to collection '{collection_id}'. Failed: {'; '.join(failed_names)}"
    else:
        # Full success
        message = f"Successfully indexed {len(indexed_docs)} document(s) to collection '{collection_id}'"
    if indexed_docs and indexer.vector_store.vectors_pending:
        message += ". Searchable by keyword for now: no embedding model is available yet"

    return UploadResponse(
        message=message,
        documents_processed=len(indexed_docs),
        total_pages=total_pages,
        total_chunks=total_chunks,
        document_ids=indexed_docs,
        failed=[{k: f[k] for k in ("filename", "reason", "fix")} for f in failed_docs],
    )


@router.post(
    "/documents/upload-staged",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Stage uploads for background indexing (save only, no indexing)",
    tags=["documents"],
)
def stage_uploads(  # sync: disk writes run in FastAPI's threadpool
    files: List[UploadFile] = File(...),
    collection_id: Optional[str] = Query(None),
    collection_id_field: Optional[str] = Form(None, alias="collection_id"),
) -> dict:
    """
    Save uploaded files into the collection's staging folder WITHOUT indexing
    them, and return their paths.

    This is the transfer half of background uploads: the browser streams
    batches here (fast — no embedding in the request), then submits ONE
    /documents/index-local-async job over the returned paths. The browser
    only has to stay open for the transfer; indexing continues server-side.

    Filename handling matches /documents/upload (folder paths flattened,
    traversal neutralized). Each file waits in a folder of its own under its
    real name; the job moves it into the library once it is indexed, replacing
    any earlier version, so a failed or refused file changes nothing.
    """
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No files provided",
        )
    collection_id = _upload_collection(collection_id, collection_id_field)
    _require_ingest(collection_id)
    try:
        get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    # Staging is the transfer half of a background upload: refuse the batch
    # before writing it rather than accepting files the index job would then
    # have to reject one by one (that job re-checks per file regardless).
    try:
        storage_quota.check(collection_id, sum(_upload_size(f) for f in files))
    except StorageLimitExceeded as e:
        raise _storage_error(e)

    staged = []
    failed = []
    for file in files:
        if not file.filename:
            failed.append({"filename": "", "error": "missing filename"})
            continue
        if not is_supported_upload(file.filename, file.file):
            message = _unsupported_message(file.filename)
            failed.append({"error": message, **upload_failures.explain(file.filename, f"unsupported: {message}")})
            continue
        try:
            _check_upload_file_size(file)
        except UploadTooLarge as e:
            failed.append({"error": str(e), **upload_failures.explain(file.filename, e)})
            continue
        file_path = None
        try:
            safe_filename = safe_upload_name(file.filename)
            file_path = new_staged_path(collection_id, safe_filename)
            if file_path.resolve().parent.parent != collection_service.get_staging_path(collection_id).resolve():
                raise ValueError("The file has no usable name.")
            with open(file_path, "wb") as f:
                shutil.copyfileobj(file.file, f)
            staged.append({"filename": safe_filename, "path": str(file_path)})
        except Exception as e:
            if file_path is not None:
                shutil.rmtree(file_path.parent, ignore_errors=True)
            logger.error(f"Failed to stage {file.filename}: {e}")
            # The reason in plain words: the raw error can name a server path.
            said = upload_failures.explain(file.filename, e)
            failed.append({"error": said["reason"], **said})

    return {"staged": staged, "failed": failed, "collection_id": collection_id}


def _may_see_job(collection_id: Optional[str]) -> bool:
    """Whether the caller may see jobs that work on this collection.

    The same read gate as the collection itself. A job tied to no collection
    is an operator's (require_admin, a no-op on a one-person install).
    """
    if not collection_id:
        try:
            require_admin("see a job that belongs to no collection")
        except HTTPException:
            return False
        return True
    from services.sharing_service import sharing_service

    return sharing_service.check_collection_access(collection_id, get_request_user()) is not None


def _require_job_access(job: Optional[dict], job_id: int, write: bool = False) -> dict:
    """Return the job, or 404 when it is unknown or the caller may not see it.

    Job ids are sequential, so a job in someone else's private collection
    answers exactly like a missing one. ``write`` is for cancelling, a
    contributor's act: a read-only share may watch the job but gets 403.
    """
    if not job or not _may_see_job(job.get("collection_id")):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload job {job_id} not found",
        )
    if write and job.get("collection_id"):
        require_collection_access(job["collection_id"], get_request_user(), write=True)
    return job


def _visible_jobs(jobs: List[dict]) -> List[dict]:
    """Drop the jobs whose collection the caller may not see."""
    allowed: Dict[Optional[str], bool] = {}
    visible = []
    for job in jobs:
        cid = job.get("collection_id")
        if cid not in allowed:
            allowed[cid] = _may_see_job(cid)
        if allowed[cid]:
            visible.append(job)
    return visible


def _job_row_to_response(job: dict, with_summary: bool = False) -> UploadJobResponse:
    """One shape for a job row, wherever it is listed.

    The active-jobs list used to build its own dict and leave out job_type,
    so every restored local-index job came back after a page refresh
    labelled "Upload".
    """
    total = job.get("total_files") or 0
    processed = job.get("processed_files") or 0
    status_value = job.get("status")
    if status_value == "completed":
        progress = 100.0
    elif total > 0:
        progress = round((processed / total) * 100, 1)
    else:
        progress = 0.0

    summary = None
    if with_summary and job.get("result_summary"):
        try:
            summary = json.loads(job["result_summary"])
        except (json.JSONDecodeError, TypeError):
            summary = None

    return UploadJobResponse(
        job_id=job["id"],
        collection_id=job["collection_id"],
        status=status_value,
        total_files=total,
        processed_files=processed,
        current_file=job.get("current_file"),
        progress_percent=progress,
        error=job.get("error"),
        result_summary=summary,
        started_at=job.get("started_at"),
        completed_at=job.get("completed_at"),
        phase=job.get("phase"),
        phase_progress=job.get("phase_progress"),
        phase_detail=job.get("phase_detail"),
        chunks_processed=job.get("chunks_processed"),
        chunks_total=job.get("chunks_total"),
        job_type=job.get("job_type") or "upload",
        queue_position=upload_service.queue_position(job["id"]),
        cancel_requested=upload_service.cancel_requested(job["id"]),
        can_rerun=upload_service.can_rerun(job),
    )


@router.get(
    "/documents/upload/{job_id}/status",
    response_model=UploadJobResponse,
    summary="Get upload job status",
    tags=["documents"],
)
def get_upload_status(job_id: int) -> UploadJobResponse:
    """
    Get the status of a background upload job.

    Poll this endpoint every 1-2 seconds while status is 'pending' or 'running'.

    Args:
        job_id: The job ID returned from /documents/upload-async

    Returns:
        Current job status including progress percentage
    """
    job_status = _require_job_access(upload_service.get_job_status(job_id), job_id)

    return UploadJobResponse(
        job_id=job_status["job_id"],
        collection_id=job_status["collection_id"],
        status=job_status["status"],
        total_files=job_status["total_files"],
        processed_files=job_status["processed_files"],
        current_file=job_status["current_file"],
        progress_percent=job_status["progress_percent"],
        error=job_status["error"],
        result_summary=job_status["result_summary"],
        started_at=job_status["started_at"],
        completed_at=job_status["completed_at"],
        # v4.0: Granular progress
        phase=job_status.get("phase"),
        phase_progress=job_status.get("phase_progress"),
        phase_detail=job_status.get("phase_detail"),
        chunks_processed=job_status.get("chunks_processed"),
        chunks_total=job_status.get("chunks_total"),
        job_type=job_status.get("job_type", "upload"),
        queue_position=job_status.get("queue_position"),
        cancel_requested=job_status.get("cancel_requested", False),
        can_rerun=job_status.get("can_rerun", False),
    )


@router.get(
    "/documents/upload/active",
    response_model=List[UploadJobResponse],
    summary="Get all active upload jobs",
    tags=["documents"],
)
def get_active_upload_jobs() -> List[UploadJobResponse]:
    """
    Get all active (pending/running) upload jobs.

    Use this endpoint on page load to restore the notification bell state.

    Returns:
        List of active upload jobs in collections the caller can see
    """
    from services.app_database import app_db

    return [_job_row_to_response(job) for job in _visible_jobs(app_db.get_all_active_upload_jobs())]


@router.get(
    "/documents/jobs",
    response_model=List[UploadJobResponse],
    summary="Recent indexing jobs, finished ones included",
    tags=["documents"],
)
def list_recent_jobs(limit: int = 20, collection_id: Optional[str] = None) -> List[UploadJobResponse]:
    """
    Recent indexing jobs in every state, newest first.

    The active-jobs endpoint only restores work in flight. This one is what
    lets a person find out, after a refresh or a day later, that four files
    in last night's folder add never made it in - the per-file failures ride
    along in each job's result_summary.

    Args:
        limit: How many jobs to return (1-200, default 20)
        collection_id: Restrict to one collection (404 if the caller cannot
            see it)

    Returns:
        Jobs newest first, each with its result summary parsed. Without a
        collection_id, only jobs in collections the caller can see.
    """
    from services.app_database import app_db

    if collection_id:
        require_collection_access(collection_id, get_request_user())
        jobs = app_db.get_recent_upload_jobs(limit=limit, collection_id=collection_id)
    else:
        # Filter a wider window so other people's jobs do not crowd out the
        # caller's own.
        wanted = max(1, min(int(limit or 20), 200))
        jobs = _visible_jobs(app_db.get_recent_upload_jobs(limit=200))[:wanted]
    return [_job_row_to_response(job, with_summary=True) for job in jobs]


@router.get(
    "/documents/upload/{job_id}/stream",
    summary="Stream real-time upload progress via SSE",
    tags=["documents"],
)
async def stream_upload_progress(job_id: int):
    """
    Stream real-time progress updates for an upload job via Server-Sent Events (SSE).

    This endpoint provides instant updates without polling. Connect using EventSource
    in JavaScript to receive progress events as they happen.

    Event types:
    - file_start: A new file is starting to process
    - phase_progress: Progress within a phase (extracting, chunking, embedding, saving)
    - file_complete: A file finished processing
    - file_error: A file failed to process
    - job_complete: All files processed successfully
    - job_error: Job failed with error
    - job_cancelled: Job was cancelled by user

    Example JavaScript:
    ```javascript
    const eventSource = new EventSource(`/documents/upload/${jobId}/stream`);
    eventSource.addEventListener('phase_progress', (e) => {
        const data = JSON.parse(e.data);
        console.log(`${data.phase}: ${data.phase_progress}%`);
    });
    eventSource.addEventListener('job_complete', () => {
        eventSource.close();
    });
    ```

    Args:
        job_id: The job ID returned from /documents/upload-async

    Returns:
        SSE stream of progress events
    """
    import queue

    # Access first, so a stream nobody may watch is never subscribed to.
    _require_job_access(upload_service.get_job_status(job_id), job_id)

    # Subscribe before reading the status. The other way round, a job that
    # finished between the two looked unfinished and its last event was never
    # seen, leaving this stream (and the browser's connection) open for good.
    event_queue = upload_service.subscribe_to_events(job_id)

    # Check job exists
    job_status = upload_service.get_job_status(job_id)
    if not job_status:
        upload_service.unsubscribe_from_events(job_id, event_queue)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload job {job_id} not found",
        )

    async def event_generator():
        """Generate SSE events from the queue."""
        try:
            # Send initial status
            initial_data = {
                "job_id": job_id,
                "event_type": "connected",
                "phase": job_status.get("phase") or "pending",
                "overall_percent": job_status.get("progress_percent", 0),
                "current_file": job_status.get("current_file"),
                "file_index": job_status.get("processed_files", 0),
                "total_files": job_status.get("total_files", 0),
            }
            yield f"event: connected\ndata: {json.dumps(initial_data)}\n\n"

            # If job is already complete, send final event and close
            terminal_event = {"completed": "job_complete", "failed": "job_error",
                              "cancelled": "job_cancelled"}.get(job_status["status"])
            if terminal_event:
                final_data = {
                    "job_id": job_id,
                    "event_type": terminal_event,
                    "phase": job_status["status"],
                }
                yield f"event: {terminal_event}\ndata: {json.dumps(final_data)}\n\n"
                return

            # Stream events from the queue.
            #
            # Polled without blocking rather than waited on in a worker
            # thread: the old version parked a threadpool thread for up to
            # 30 seconds per open stream, so a handful of browsers watching
            # jobs could starve the pool that also serves uploads.
            idle_since = time.monotonic()
            while True:
                try:
                    event = event_queue.get_nowait()
                except queue.Empty:
                    if time.monotonic() - idle_since >= 20:
                        idle_since = time.monotonic()
                        yield ": keepalive\n\n"
                    await asyncio.sleep(0.25)
                    continue

                idle_since = time.monotonic()
                yield event.to_sse()

                # Check for terminal events
                if event.event_type in ("job_complete", "job_error", "job_cancelled"):
                    break

        except asyncio.CancelledError:
            # Client disconnected
            pass
        finally:
            # Unsubscribe from events
            upload_service.unsubscribe_from_events(job_id, event_queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable nginx buffering
        },
    )


@router.post(
    "/documents/upload/{job_id}/rerun",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run a job again that a restart, a stall or a cancel stopped",
    tags=["documents"],
)
def rerun_upload_job(job_id: int):
    """Start a new job for what ``job_id`` did not finish: files already
    indexed are skipped. 404 for an unknown job or one the caller cannot
    see, 403 for a read-only share, 409 when there is nothing to run again.
    """
    job = _require_job_access(upload_service.get_job_status(job_id), job_id, write=True)
    _require_ingest(job["collection_id"])
    # Reading a server folder again is the same call as naming it: an
    # operator's while LOCAL_SOURCE_ROOTS is unset.
    for path in upload_service.server_paths_of(job_id):
        _require_allowed_path(path)
    try:
        new_id = upload_service.rerun_job(job_id)
    except (ValueError, RuntimeError) as e:  # nothing left, or the waiting list is full
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    fresh = upload_service.get_job_status(new_id) or {}
    return {
        "job_id": new_id,
        "rerun_of": job_id,
        "status": fresh.get("status", "pending"),
        "collection_id": fresh.get("collection_id", job["collection_id"]),
        "total_files": fresh.get("total_files", 0),
        "processed_files": fresh.get("processed_files", 0),
        "job_type": fresh.get("job_type", job.get("job_type", "index")),
        "queue_position": fresh.get("queue_position"),
    }


@router.post(
    "/documents/upload/{job_id}/cancel",
    summary="Cancel a running upload job",
    tags=["documents"],
)
def cancel_upload_job(job_id: int):
    """
    Request cancellation of a running upload job.

    The job will be marked as cancelled after the current file finishes processing.
    Already-indexed files will remain in the collection.

    Args:
        job_id: The job ID to cancel

    Returns:
        Cancellation status. 404 for an unknown job or one in a collection
        the caller cannot see, 403 for a read-only share, 409 when it has
        already finished.
    """
    # Check job exists, the caller may change its collection, and it is active
    job_status = _require_job_access(upload_service.get_job_status(job_id), job_id, write=True)

    if job_status["status"] not in ("pending", "running"):
        # The job exists but is already finished: a state conflict, not a
        # malformed request.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job {job_id} is not active (status: {job_status['status']})",
        )

    # A queued job is dropped outright; a running one is asked to stop and
    # does so at the next file boundary; anything else is an orphan row.
    outcome = upload_service.cancel_job(job_id)

    if outcome == "cancelled":
        return {
            "message": f"Job {job_id} cancelled before it started",
            "job_id": job_id,
            "status": "cancelled",
        }

    if outcome == "cancelling":
        return {
            "message": "Stopping after the file being indexed right now",
            "job_id": job_id,
            "status": "cancelling",
        }

    # Thread not in active list - try force cancellation for orphaned jobs
    logger.warning(f"Job {job_id} thread not found, attempting force cancellation")
    if upload_service.cancel_job(job_id, force=True) == "cancelled":
        return {
            "message": f"Job {job_id} force-cancelled (thread was not active)",
            "job_id": job_id,
            "status": "cancelled",
        }

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=f"Failed to cancel job {job_id}",
    )


@router.post(
    "/documents/upload-repo",
    response_model=RepoUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload and index a code repository or folder (async)",
    tags=["documents"],
)
def upload_repository(  # sync: extraction+embedding run in FastAPI's threadpool, not on the event loop
    request: RepoUploadRequest,
    response: Response,
) -> RepoUploadResponse:
    """
    Scan a local repository or folder and start indexing in the background.

    This endpoint returns immediately with a job_id. Use GET /upload-jobs/{job_id}
    to track progress.

    Indexing is incremental: files whose exact bytes are already in the
    collection are skipped (``skipped_unchanged``). When every file is
    unchanged no job is created and the response is 200 with
    ``status: "up_to_date"`` and ``job_id: null``.

    **Supported file types:**
    - Documents: PDF, TXT, DOCX, CSV, MD, JSON
    - Code: Python, JavaScript, TypeScript, C#, Java, Go, Rust, C/C++, PHP, Ruby, Swift, Kotlin, Scala
    - Legacy: Pascal/Delphi, Modula-2, Assembly

    **Code-aware chunking:**
    Code files are intelligently chunked to preserve symbol boundaries
    (procedures, functions, classes, records, etc.) for better RAG performance.

    Args:
        request: Repository upload configuration including:
            - path: Local filesystem path to scan
            - collection_id: Target collection (default: "default")
            - recursive: Whether to scan subdirectories (default: True)
            - file_extensions: List of extensions to include (optional)
            - exclude_patterns: Glob patterns to exclude

    Returns:
        Response with job_id for tracking progress
    """
    # Verify collection exists and the caller can write to it - before any
    # filesystem probing, so an unauthorised caller learns nothing about
    # which paths exist on the server.
    _require_ingest(request.collection_id)
    try:
        get_indexer(request.collection_id)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        )

    _require_allowed_path(request.path)
    repo_path = Path(request.path)

    if not repo_path.exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path does not exist: {request.path}",
        )

    if not repo_path.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path is not a directory: {request.path}",
        )

    # Build file extensions list from include_patterns or use defaults
    file_extensions = None
    if request.include_patterns:
        # Convert glob patterns like "*.py" to extensions like ".py"
        file_extensions = []
        for pattern in request.include_patterns:
            if pattern.startswith("*."):
                file_extensions.append("." + pattern[2:].lower())
    elif hasattr(request, 'file_extensions') and request.file_extensions:
        file_extensions = request.file_extensions

    try:
        # Start background job
        scan = upload_service.start_repo_index(
            repo_path=request.path,
            collection_id=request.collection_id,
            recursive=request.recursive,
            file_extensions=file_extensions,
            exclude_patterns=request.exclude_patterns,
            uploaded_by=get_request_user(),
        )
        job_id, files_found, skipped_unchanged = scan
        skipped_unsupported = getattr(scan, "skipped_unsupported", 0)
        unsupported_note = f"; {skipped_unsupported} unsupported file(s) skipped" if skipped_unsupported else ""

        if job_id is None:
            # Every file is already in the collection: nothing to wait for,
            # so no 202 and no job to poll.
            response.status_code = status.HTTP_200_OK
            return RepoUploadResponse(
                message=(
                    f"Already up to date: all {skipped_unchanged} file(s) are in the collection{unsupported_note}."
                ),
                status="up_to_date",
                job_id=None,
                files_found=files_found,
                skipped_unchanged=skipped_unchanged,
                skipped_unsupported=skipped_unsupported,
            )

        # The count matters to the caller: the UI used to read files_indexed
        # off this response, get the 0 that was always there, and tell the
        # person their folder had added nothing while the job ran fine.
        to_index = files_found - skipped_unchanged
        unchanged_note = f" ({skipped_unchanged} unchanged, skipped{unsupported_note})" if skipped_unchanged else (f" ({skipped_unsupported} unsupported file(s) skipped)" if skipped_unsupported else "")
        queued_behind = upload_service.queue_position(job_id)
        if queued_behind:
            message = (
                f"{to_index} file(s) to index{unchanged_note}. Queued behind "
                f"{queued_behind} other job(s); indexing starts automatically."
            )
        else:
            message = f"Indexing {to_index} file(s) in the background{unchanged_note}."

        return RepoUploadResponse(
            message=message,
            status="queued",
            job_id=job_id,
            files_found=files_found,
            skipped_unchanged=skipped_unchanged,
            skipped_unsupported=skipped_unsupported,
        )

    except ValueError as e:
        # Nothing matched - a dead end for the caller, not a started job.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except RuntimeError as e:
        # The waiting list is full
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )

@router.post(
    "/documents/sync-folder",
    response_model=SyncFolderResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Sync a folder into a collection (incremental, optional prune)",
    tags=["documents"],
)
def sync_folder(  # sync: hashing and pruning run in FastAPI's threadpool, not on the event loop
    request: SyncFolderRequest,
    response: Response,
) -> SyncFolderResponse:
    """
    Bring a collection up to date with a folder on disk.

    Files whose bytes are already indexed are skipped; a file that changed
    since the last sync has its old document replaced; with
    ``prune_missing`` documents whose file has disappeared from the folder
    are removed. Only new and changed files go through a background job.

    A path that is a managed clone (added through ``/documents/sync-git``)
    is fetched from its remote first, so "Sync" on a repository means
    "get the latest commits, then index what changed"; a clone lost with
    the data directory is made again. Files deleted upstream are always
    pruned from a clone.

    Returns 202 with ``status: "queued"`` and a ``job_id`` when something
    was queued, or 200 with ``status: "up_to_date"`` (``job_id: null``)
    when nothing needed indexing — pruning may still have happened, see
    ``pruned``.
    """
    # Same gate as /documents/upload-repo: write access plus the AUP, and
    # the collection must exist. Pruning deletes documents, which the
    # write gate already covers.
    _require_ingest(request.collection_id)
    try:
        get_indexer(request.collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    prune_missing = request.prune_missing
    remembered_entry = _remembered_source(request.collection_id, request.path)
    if remembered_entry and remembered_entry.get("git_url"):
        _refresh_managed_clone(remembered_entry)
        prune_missing = True
    else:
        # A clone lives under DATA_DIR/repos by this server's own doing, so only
        # a path someone named has to be inside LOCAL_SOURCE_ROOTS.
        _require_allowed_path(request.path)

    folder = Path(request.path)
    if not folder.exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path does not exist: {request.path}",
        )
    if not folder.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path is not a directory: {request.path}",
        )

    file_extensions = None
    if request.file_extensions:
        file_extensions = [
            e.lower() if e.startswith(".") else "." + e.lower()
            for e in request.file_extensions
        ]

    remember = {}
    if request.watch is not None:
        remember["watch"] = request.watch
        remember["watch_owner"] = get_request_user()
    if request.interval_minutes:
        remember["interval_minutes"] = request.interval_minutes
    if request.git_pull is not None:
        remember["git_pull"] = request.git_pull

    should_pull = (
        request.git_pull
        if request.git_pull is not None
        else bool(remembered_entry and remembered_entry.get("git_pull"))
    )
    if not (remembered_entry and remembered_entry.get("git_url")) and should_pull and git_source.is_worktree(folder):
        try:
            pull_result = git_source.pull_local_worktree(folder)
        except git_source.GitRefused as e:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
        except git_source.GitError as e:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not pull the repository: {e}",
            )
        remember["last_pull_note"] = pull_result.get("reason")

    try:
        outcome = upload_service.sync_folder(
            path=request.path,
            collection_id=request.collection_id,
            recursive=request.recursive,
            file_extensions=file_extensions,
            exclude_patterns=request.exclude_patterns,
            prune_missing=prune_missing,
            uploaded_by=get_request_user(),
            remember=remember or None,
            all_pictures=request.all_pictures,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except RuntimeError as e:
        # The waiting list is full
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))

    return _sync_response(outcome, response)


def _remembered_source(collection_id: str, path: str) -> Optional[dict]:
    """The sync memory entry for ``path`` in this collection, if any."""
    try:
        root = str(Path(path).resolve())
    except OSError:
        return None
    return next((e for e in upload_service.list_sync_folders(collection_id) if e.get("path") == root), None)


def _refresh_managed_clone(entry: dict) -> Path:
    """Fetch a managed clone's remote (cloning again when the directory is
    gone), translating git's refusals and failures into HTTP errors."""
    if not git_source.git_available():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="git is not installed on this server")
    try:
        info = git_source.validate_remote(entry["git_url"], entry.get("git_ref") or None)
        return git_source.ensure_clone(info["url"], info["branch"])
    except git_source.GitRefused as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except git_source.GitError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"Could not fetch the repository: {e}")


def _sync_response(outcome: dict, response: Response) -> SyncFolderResponse:
    parts = []
    if outcome["queued"]:
        parts.append(f"indexing {outcome['queued']} new or changed file(s)")
    if outcome["skipped_unchanged"]:
        parts.append(f"{outcome['skipped_unchanged']} unchanged")
    if outcome["replaced_count"]:
        parts.append(f"{outcome['replaced_count']} replaced")
    if outcome["pruned_count"]:
        parts.append(f"{outcome['pruned_count']} removed")
    if outcome["job_id"] is None:
        response.status_code = status.HTTP_200_OK
        message = "Up to date" + (f": {', '.join(parts)}." if parts else ".")
    else:
        message = ", ".join(parts).capitalize() + "."

    return SyncFolderResponse(message=message, **outcome)


@router.post(
    "/documents/sync-git",
    response_model=SyncFolderResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Index a remote git repository (shallow clone, optionally watched)",
    tags=["documents"],
)
def sync_git(request: SyncGitRequest, response: Response) -> SyncFolderResponse:
    """
    Clone (or refresh) a remote repository under the server's data directory
    and sync it into a collection exactly like a folder: only new and
    changed files are indexed, and files deleted upstream are removed. With
    ``watch`` the remote is checked on a schedule and every change lands in
    the collection's Updates feed.

    The address must pass the deployment's git policy (``GIT_ALLOWED_HOSTS``;
    refused outright in offline mode unless the host is allowlisted) and may
    not carry credentials.
    """
    _require_ingest(request.collection_id)
    try:
        get_indexer(request.collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    if not git_source.git_available():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="git is not installed on this server")
    try:
        info = git_source.validate_remote(request.url, request.branch)
        clone = git_source.ensure_clone(info["url"], info["branch"])
    except git_source.GitRefused as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except git_source.GitError as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Could not fetch the repository: {e}")

    file_extensions = None
    if request.file_extensions:
        file_extensions = [e.lower() if e.startswith(".") else "." + e.lower() for e in request.file_extensions]
    remember = {"git_url": info["url"], "git_ref": info["branch"],
                "watch": request.watch, "watch_owner": get_request_user()}
    if request.interval_minutes:
        remember["interval_minutes"] = request.interval_minutes
    try:
        outcome = upload_service.sync_folder(
            path=str(clone), collection_id=request.collection_id, recursive=True,
            file_extensions=file_extensions, exclude_patterns=request.exclude_patterns,
            prune_missing=True, uploaded_by=get_request_user(), remember=remember,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    return _sync_response(outcome, response)


@router.post(
    "/documents/sync-folders/watch",
    response_model=SyncFolderRecord,
    summary="Turn automatic updating of a source on or off",
    tags=["documents"],
)
def watch_sync_folder(request: SyncWatchRequest) -> SyncFolderRecord:
    """Start or stop watching a remembered folder or git source."""
    _require_ingest(request.collection_id)
    fields = {"watch": request.watch, "watch_owner": get_request_user(), "last_error": None}
    if request.interval_minutes:
        fields["interval_minutes"] = request.interval_minutes
    if request.git_pull is not None:
        fields["git_pull"] = request.git_pull
        fields["last_pull_note"] = None
    entry = upload_service.update_sync_folder(request.collection_id, request.path, **fields)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That source is not in this collection")
    return _sync_record(entry)


@router.get(
    "/documents/changes",
    summary="Updates feed: what changed in this collection's sources",
    tags=["documents"],
)
def list_changes(
    collection_id: str = "default",
    since: int = 0,
    limit: int = 50,
    include_impact: bool = True,
) -> dict:
    """Source changes after event id ``since`` (oldest first). ``latest_id`` is
    the newest id in the collection; compare it with what you last saw to
    know whether anything is new without fetching the events. When
    ``include_impact`` is true, each event whose changed or removed files are
    referenced elsewhere carries an ``affects`` summary."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    payload = source_changes.list_events(collection_id, since_id=max(0, since), limit=limit)
    if include_impact and payload.get("events"):
        from services import document_connections

        try:
            payload["events"] = document_connections.attach_change_impact(
                collection_id, indexer, payload["events"]
            )
        except Exception as e:  # noqa: BLE001 - impact is extra; never break the feed
            logger.debug("Could not attach change impact for %s: %s", collection_id, e)
    return payload


def _sync_record(entry: dict) -> SyncFolderRecord:
    known = {k: v for k, v in entry.items() if k in SyncFolderRecord.model_fields}
    known["exists"] = Path(entry["path"]).is_dir()
    if entry.get("git_url"):
        known["label"] = git_source.display_name(entry["git_url"])
    try:
        known.update(source_watcher.freshness(entry))
    except Exception as e:  # noqa: BLE001 - the listing must never fail over a freshness probe
        logger.warning(f"Could not judge freshness of {entry.get('path')}: {e}")
    return SyncFolderRecord(**known)


@router.get(
    "/documents/sync-folders",
    response_model=SyncFoldersResponse,
    summary="Folders previously synced or indexed into a collection",
    tags=["documents"],
)
def list_sync_folders(collection_id: str = "default") -> SyncFoldersResponse:
    """The folders a collection was synced from, newest first, with the
    options and counts of each one's last run — what a "Sync again"
    button needs. ``exists`` is false for a folder that has since gone."""
    try:
        get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    folders = [_sync_record(entry) for entry in upload_service.list_sync_folders(collection_id)]
    return SyncFoldersResponse(
        collection_id=collection_id,
        folders=folders,
        local_source_roots=local_roots.configured(),
        default_watch_minutes=int(config.settings.source_watch_default_minutes),
    )


# A folder drop sends every path in one request, so this is a ceiling on
# the body rather than a batch size (links have MAX_LINKS_PER_REQUEST).
MAX_LOCAL_FILES_PER_REQUEST = 10000


class RetryFailedRequest(BaseModel):
    """Failed browser uploads to index again, by the ``retry`` handle their
    failure carried (U2)."""
    collection_id: str = "default"
    items: List[str] = Field(..., min_length=1, max_length=MAX_LOCAL_FILES_PER_REQUEST)


class IndexLocalAsyncRequest(BaseModel):
    """Request body for async local file indexing."""
    file_paths: List[str] = Field(..., max_length=MAX_LOCAL_FILES_PER_REQUEST)
    collection_id: str = "default"
    copy_to_library: bool = False


@router.post(
    "/documents/retry-failed",
    response_model=UploadJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Index again browser uploads that failed (U2)",
    tags=["documents"],
)
def retry_failed_uploads(request: RetryFailedRequest) -> UploadJobResponse:
    """Re-queue failed browser uploads by the ``retry`` handle each failure
    carried. The file is still in the collection's staging folder until the
    stale-upload sweep removes it; a handle whose file is gone answers 410,
    since the file must then be added again."""
    _require_ingest(request.collection_id)
    staging = collection_service.get_staging_path(request.collection_id).resolve()
    paths: List[str] = []
    for handle in request.items:
        parts = [p for p in str(handle).replace("\\", "/").split("/") if p]
        if len(parts) != 2 or any(p in (".", "..") for p in parts):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail="items: each one is a retry handle from a failed upload")
        path = (staging / parts[0] / parts[1]).resolve()
        if path.parent.parent != staging or not path.is_file():
            raise HTTPException(status_code=status.HTTP_410_GONE,
                                detail=f"{parts[1]} is no longer on the server. Add it again.")
        paths.append(str(path))
    return index_local_files_async(IndexLocalAsyncRequest(file_paths=paths, collection_id=request.collection_id))


@router.post(
    "/documents/index-local-async",
    response_model=UploadJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Index local files in background",
    tags=["documents"],
)
def index_local_files_async(request: IndexLocalAsyncRequest) -> UploadJobResponse:
    """
    Start a background job to index local files.

    This is useful for indexing multiple files or large files without
    blocking the UI. Progress can be tracked via /documents/upload-status/{job_id}.

    Args:
        request: Contains list of file paths, collection_id, and copy_to_library flag

    Returns:
        UploadJobResponse with job_id for tracking progress
    """
    # Gate before touching the filesystem, so the path checks below cannot
    # be used to probe the server by someone who may not ingest here.
    _require_ingest(request.collection_id)

    # Sort the batch rather than refusing it. One unreadable path used to
    # abort the whole submission, which on a folder drop of thousands of
    # files meant none of them were indexed and the person was told only
    # about the first bad one.
    valid_paths = []
    skipped: List[dict] = []
    # A browser upload arrives as a path too: staged into this collection's own
    # staging folder by /documents/upload-staged, which no limit should stop.
    # Any other path must be inside LOCAL_SOURCE_ROOTS, or, while that is unset,
    # come from someone who may read the whole server (_require_allowed_path).
    staging = collection_service.get_staging_path(request.collection_id)
    unlimited = (not local_roots.restricted()) and _may_read_any_server_path()
    refusal = local_roots.REFUSAL if local_roots.restricted() else (
        "Only an admin may add files from elsewhere on the server while LOCAL_SOURCE_ROOTS is unset."
    )
    for file_path in request.file_paths:
        path = Path(file_path)
        # Before anything that touches the disk, so this cannot probe what exists.
        permitted = (
            unlimited
            or local_roots.inside(file_path, staging)
            or (local_roots.restricted() and local_roots.allowed(file_path))
        )
        if not permitted:
            skipped.append({"filename": path.name or file_path, "error": refusal})
            continue
        if not path.exists():
            skipped.append({"filename": path.name or file_path, "error": "file not found"})
            continue
        if not path.is_file():
            skipped.append({"filename": path.name or file_path, "error": "not a file"})
            continue
        if not is_supported_file(path):
            skipped.append({
                "filename": path.name,
                "error": _unsupported_message(path.name),
            })
            continue
        valid_paths.append(file_path)

    # The reason and the next step beside each raw error, as for a failed file.
    skipped = [{**s, **upload_failures.explain(s["filename"], s["error"])} for s in skipped]

    if not valid_paths:
        detail = "No files could be indexed"
        if skipped:
            shown = "; ".join(f"{s['filename']}: {s['error']}" for s in skipped[:5])
            more = f" (and {len(skipped) - 5} more)" if len(skipped) > 5 else ""
            detail = f"{detail} - {shown}{more}"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )

    try:
        storage_quota.check(
            request.collection_id,
            sum(Path(fp).stat().st_size for fp in valid_paths),
        )
    except StorageLimitExceeded as e:
        raise _storage_error(e)
    try:
        job_id = upload_service.start_local_index(
            file_paths=valid_paths,
            collection_id=request.collection_id,
            copy_to_library=request.copy_to_library,
            uploaded_by=get_request_user(),
        )

        return UploadJobResponse(
            job_id=job_id,
            collection_id=request.collection_id,
            status="pending",
            total_files=len(valid_paths),
            processed_files=0,
            progress_percent=0.0,
            job_type="index",
            queue_position=upload_service.queue_position(job_id),
            skipped_files=skipped,
        )

    except RuntimeError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )
    except Exception as e:
        logger.error(f"Failed to start local index job: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start indexing: {str(e)}",
        )

class IndexLinksRequest(BaseModel):
    """Request body for indexing the content behind links."""
    urls: List[str]
    collection_id: str = "default"


MAX_LINKS_PER_REQUEST = 50


@router.post(
    "/documents/index-links",
    response_model=UploadJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Fetch and index the content behind links in the background",
    tags=["documents"],
)
async def index_links_async(request: IndexLinksRequest) -> UploadJobResponse:
    """
    Start a background job that fetches each link and indexes what it finds.

    A web page is saved as HTML and sectioned by heading; a link straight
    to a PDF, Office file, text, Markdown, JSON, CSV, or image is saved as
    that file type. Each document keeps the link as its source_path
    (source_type='url'). Progress is tracked like any other index job via
    /documents/upload/{job_id}/status.

    Links are validated before the job starts: malformed URLs and hosts
    that resolve to private or local addresses are listed in skipped_files
    rather than failing the request. The whole request is refused when
    link indexing is unavailable (OFFLINE_MODE or LINK_INDEXING_ENABLED=false).
    """
    if not link_indexing_available():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Link indexing is unavailable in offline mode"
                if config.settings.offline_mode else "Link indexing is disabled on this server"
            ),
        )

    # Blank lines from a pasted list are noise, not errors.
    submitted = [u.strip() for u in request.urls if u and u.strip()]
    if not submitted:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No links provided")
    if len(submitted) > MAX_LINKS_PER_REQUEST:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"At most {MAX_LINKS_PER_REQUEST} links per request",
        )

    _require_ingest(request.collection_id)
    try:
        get_indexer(request.collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    valid_urls: List[str] = []
    skipped: List[dict] = []
    seen = set()
    # Validation resolves DNS; keep it off the event loop.
    for raw in submitted:
        try:
            url = await asyncio.to_thread(validate_link, raw)
        except (LinkError, LinkRefused) as e:
            skipped.append({"filename": raw, "error": str(e)})
            continue
        if url in seen:
            continue
        seen.add(url)
        valid_urls.append(url)

    if not valid_urls:
        shown = "; ".join(f"{s['filename']}: {s['error']}" for s in skipped[:5])
        more = f" (and {len(skipped) - 5} more)" if len(skipped) > 5 else ""
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No links could be indexed - {shown}{more}",
        )

    try:
        job_id = upload_service.start_link_index(
            urls=valid_urls,
            collection_id=request.collection_id,
            uploaded_by=get_request_user(),
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to start link index job: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start indexing: {str(e)}",
        )

    return UploadJobResponse(
        job_id=job_id,
        collection_id=request.collection_id,
        status="pending",
        total_files=len(valid_urls),
        processed_files=0,
        progress_percent=0.0,
        job_type="index",
        queue_position=upload_service.queue_position(job_id),
        skipped_files=skipped,
    )


class PastedTextRequest(BaseModel):
    """Text typed or pasted into the Sources panel's editor."""
    title: Optional[str] = Field(None, description="Name for the note; the first line of the text when blank")
    html: Optional[str] = Field(None, description="The editor's markup; cleaned to headings, lists, emphasis, links and tables")
    text: Optional[str] = Field(
        None, max_length=pasted_text.MAX_TEXT_CHARS * 2,
        description="Plain text, used when html is empty; blank lines separate paragraphs",
    )
    collection_id: str = "default"


@router.post(
    "/documents/text",
    response_model=UploadJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Add typed or pasted text as a source",
    tags=["documents"],
)
def index_pasted_text(request: PastedTextRequest) -> UploadJobResponse:
    """
    Save a note written in the app as a document and index it in the background.

    The text is kept as a small HTML file named after its title (headings,
    lists, emphasis, quotes, code, tables and links survive; everything else
    is reduced to text) and indexed like an uploaded .html, so a long note
    is cited by section. The document carries source_type='text'. Progress
    is tracked like any other index job via /documents/upload/{job_id}/status.
    """
    _require_ingest(request.collection_id)
    try:
        get_indexer(request.collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    try:
        document = pasted_text.build_document(request.title, html=request.html, text=request.text)
    except pasted_text.PastedTextError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    try:
        storage_quota.check(request.collection_id, len(document.body), document.filename)
    except StorageLimitExceeded as e:
        raise _storage_error(e)

    try:
        job_id = upload_service.start_text_index(
            document, collection_id=request.collection_id, uploaded_by=get_request_user(),
        )
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.error(f"Failed to start text index job: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start indexing: {str(e)}",
        )

    return UploadJobResponse(
        job_id=job_id,
        collection_id=request.collection_id,
        status="pending",
        total_files=1,
        processed_files=0,
        progress_percent=0.0,
        job_type="index",
        current_file=document.title,
        queue_position=upload_service.queue_position(job_id),
    )


def _document_row_for_export(d: dict) -> dict:
    return {
        "document_id": d.get("document_id"),
        "filename": d.get("filename"),
        "file_type": d.get("source_format"),
        "bytes": d.get("file_size"),
        "pages": d.get("num_pages", 0),
        "chunks": d.get("num_chunks", 0),
        "uploaded": d.get("upload_timestamp") or "",
        "source_type": d.get("source_type") or "upload",
        "source_path": d.get("source_path") or "",
        "sensitivity": d.get("sensitivity_effective") or d.get("sensitivity") or "",
        "classification": d.get("classification") or "",
    }


_EXPORT_FIELDS = ["document_id", "filename", "file_type", "bytes", "pages", "chunks",
                  "uploaded", "source_type", "source_path", "sensitivity", "classification"]
_EXPORT_PAGE = 1000
_EXPORT_MEDIA_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "jsonl": "application/x-ndjson",
    "txt": "text/plain; charset=utf-8",
}


def _export_filename(collection_id: str, ext: str) -> str:
    # Collection ids are random, so name the download after the collection.
    # ASCII only: this goes into a header as-is.
    name = (collection_service.get_collection(collection_id) or {}).get("name") or collection_id
    slug = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "-" for c in name).strip("-")
    return f"documents-{slug or collection_id}.{ext}"


@router.get(
    "/documents/stats",
    summary="Exact statistics for a collection",
    tags=["documents"],
)
def documents_stats(collection_id: str = "default") -> dict:
    """Totals, storage, upload range and per-extension/kind/sensitivity
    breakdowns, computed in SQL over every servable document. `held_documents`
    counts the quarantined ones those numbers leave out, so a reader can square
    them with the source list, which still shows held documents."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    return {
        "collection_id": collection_id,
        **indexer.collection_stats(),
        "held_documents": indexer.vector_store.metadata_store.count_held_documents(),
    }


@router.get(
    "/documents/export",
    summary="Download the complete file list of a collection (CSV, JSON Lines or plain names)",
    tags=["documents"],
)
def export_documents(
    collection_id: str = "default",
    format: str = "csv",
    q: str = "",
    file_type: str = "",
    sort: str = "name",
) -> StreamingResponse:
    """Stream every matching file's metadata, however many there are.

    The list is produced page by page, so memory stays flat for a collection of
    tens of thousands of documents. `format` is `csv` (default), `jsonl` or
    `txt` (one file name per line);
    `q` filters by filename substring and `file_type` by extension or family
    (docs, code, data, media, other). Quarantined documents are not listed.
    """
    import csv
    import io

    from services import file_kinds
    from services.csv_safety import safe_dict_row

    fmt = (format or "csv").lower()
    if fmt not in _EXPORT_MEDIA_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="format must be 'csv', 'jsonl' or 'txt'")
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    present = (indexer.vector_store.metadata_store.count_documents_by_key()
               if (file_type or "").strip().lower() == "other" else ())
    keys = file_kinds.keys_for_file_type(file_type, present)
    try:
        indexer.find_documents(limit=0, q=q, keys=keys, sort=sort)   # validates sort
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    def generate():
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=_EXPORT_FIELDS)
        if fmt == "csv":
            writer.writeheader()
            yield "\ufeff" + buf.getvalue()      # BOM: Excel opens UTF-8 names correctly
        offset = 0
        while True:
            rows, total = indexer.find_documents(
                limit=_EXPORT_PAGE, offset=offset, q=q, keys=keys, sort=sort)
            if not rows:
                break
            collection = collection_service.get_collection(collection_id)
            rows = [{**d, "sensitivity_effective": governance.effective_sensitivity(collection, d.get("sensitivity"))}
                    for d in rows]
            if fmt == "csv":
                buf.seek(0); buf.truncate()
                for d in rows:
                    # Spreadsheet formula injection: a filename is attacker-controlled.
                    writer.writerow(safe_dict_row(_document_row_for_export(d)))
                yield buf.getvalue()
            elif fmt == "txt":
                # A filename with a line break in it must stay one line of the list.
                yield "".join(" ".join((d.get("filename") or "").splitlines()) + "\n" for d in rows)
            else:
                yield "".join(json.dumps(_document_row_for_export(d), ensure_ascii=False) + "\n"
                              for d in rows)
            offset += len(rows)
            if offset >= total:
                break

    audit.record("documents.export", collection_id=collection_id, detail={"format": fmt})
    return StreamingResponse(
        generate(), media_type=_EXPORT_MEDIA_TYPES[fmt],
        headers={"Content-Disposition": f'attachment; filename="{_export_filename(collection_id, fmt)}"'},
    )


@router.get(
    "/documents/facets",
    summary="List filterable facets (source formats, custom metadata keys/values, documents)",
    tags=["documents"],
)
def get_document_facets(
    collection_id: str = "default",
    profile: Optional[str] = Query(
        None,
        description="Optional static export profile name for custom schema metadata",
    ),
):
    """Return available filter facets and field coverage for a collection."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    return {
        "collection_id": collection_id,
        **indexer.vector_store.metadata_store.get_filter_facets(profile=profile),
    }


@router.get(
    "/documents",
    response_model=DocumentListResponse,
    summary="List all indexed documents",
    tags=["documents"],
)
def list_documents(
    collection_id: str = "default",
    limit: int = 0,
    offset: int = 0,
    q: str = "",
    kind: str = "",
    metadata_filter: Optional[str] = Query(None, description="Optional JSON object of custom metadata filters"),
) -> DocumentListResponse:
    """
    List indexed documents with their metadata.

    Args:
        collection_id: Collection to list documents from (default: "default")
        limit: Page size. 0 (the default) returns everything — the
            backwards-compatible behavior for existing callers. Pass a
            positive limit for large collections: pagination happens in SQL
            and the per-document filesystem timestamp fallback is skipped,
            so a page over a 75k-document collection stays fast.
        offset: Page start (only meaningful with limit > 0).
        q: Optional filename substring filter (applies to paged mode; the
            total_documents in the response honors it).

    Returns filename, page count, and chunk count for each document, plus
    total_documents (the full filtered count, not the page size).
    """
    try:
        # Get indexer for the collection
        try:
            indexer = get_indexer(collection_id)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(e),
            )

        # Get document directory for this collection
        document_dir = indexer_manager.get_documents_path(collection_id)
        collection = collection_service.get_collection(collection_id)

        # `kind` narrows a paged list to one family (code / docs / data /
        # media / other); the per-kind totals always describe the whole
        # (substring-filtered) set so the chips keep their numbers.
        from services import file_kinds
        kind = (kind or "").strip().lower()
        keys = None
        kind_counts = None
        if kind and kind != "all":
            if kind == "other":
                known = set()
                for k in file_kinds.KINDS:
                    known |= file_kinds.extensions_for_kind(k)
                key_counts = indexer.vector_store.metadata_store.count_documents_by_key(q=q)
                keys = [k for k in key_counts if k not in known]
            elif kind in file_kinds.KINDS:
                keys = file_kinds.keys_for_kind(kind)
            else:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                                    detail=f"Unknown kind {kind!r}; use one of {', '.join(file_kinds.KINDS)}, other")

        from services.custom_metadata import parse_metadata_json
        meta_filter_obj = None
        if metadata_filter:
            try:
                meta_filter_obj = parse_metadata_json(metadata_filter)
            except ValueError as e:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        meta_allowed_ids: Optional[set] = None
        if meta_filter_obj:
            try:
                meta_allowed_ids = indexer.vector_store.metadata_store.get_filtered_document_ids(
                    metadata=meta_filter_obj
                )
            except ValueError as e:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

        paged = limit > 0
        if meta_allowed_ids is not None:
            all_docs = indexer.list_documents()
            documents = [d for d in all_docs if d.get("document_id") in meta_allowed_ids]
            if q:
                q_low = q.lower()
                documents = [d for d in documents if q_low in (d.get("filename") or "").lower()]
            if keys is not None:
                wanted = set(keys)
                documents = [d for d in documents
                             if file_kinds.kind_key_for_filename(d.get("filename", "")) in wanted]
            total_documents = len(documents)
            if paged:
                documents = documents[offset:offset + limit]
        elif paged:
            documents = indexer.list_documents_page(limit, offset=offset, q=q, keys=keys)
            total_documents = indexer.count_documents(q=q, keys=keys)
            kind_counts = file_kinds.kind_counts(
                indexer.vector_store.metadata_store.count_documents_by_key(q=q)
            )
        else:
            documents = indexer.list_documents()
            if keys is not None:
                wanted = set(keys)
                documents = [d for d in documents
                             if file_kinds.kind_key_for_filename(d.get("filename", "")) in wanted]
            total_documents = len(documents)

        custom_meta_map = indexer.vector_store.metadata_store.get_documents_custom_metadata(
            [d["document_id"] for d in documents]
        )

        # Convert to DocumentMetadata objects
        doc_metadata_list = []
        for doc in documents:
            # Determine file path based on source type
            # Handle None values from database by defaulting to "upload"
            source_type = doc.get("source_type") or "upload"
            source_path = doc.get("source_path")

            if source_type == "local_reference" and source_path:
                # Local reference - use source_path
                doc_path = Path(source_path)
            else:
                # Uploaded file - use documents directory
                doc_path = governance.document_file(document_dir, doc)

            # Get timestamp from file modification time or upload_timestamp
            # Handle None values by defaulting to empty string. The stat()
            # fallback is skipped in paged mode: one filesystem stat per
            # document is exactly the kind of per-row cost pagination exists
            # to avoid, and rows missing upload_timestamp are legacy-rare.
            indexed_at = doc.get("upload_timestamp") or ""
            if not indexed_at and not paged and doc_path.exists():
                from datetime import datetime
                mtime = doc_path.stat().st_mtime
                indexed_at = datetime.fromtimestamp(mtime).isoformat()

            # Handle both field naming conventions (total_pages/num_pages, total_chunks/num_chunks)
            total_pages = doc.get("total_pages") or doc.get("num_pages") or 0
            total_chunks = doc.get("total_chunks") or doc.get("num_chunks") or 0

            doc_metadata = DocumentMetadata(
                document_id=doc["document_id"],
                filename=doc["filename"],
                total_pages=total_pages,
                total_chunks=total_chunks,
                indexed_at=indexed_at,
                source_type=source_type,
                source_path=source_path,
                source_format=doc.get("source_format"),
                injection_warnings=apply_suppressions(doc.get("injection_warnings")),
                injection_review=doc.get("injection_review"),
                uploaded_by=doc.get("uploaded_by"),
                content_hash=doc.get("content_hash"),
                sensitivity=doc.get("sensitivity"),
                sensitivity_effective=governance.effective_sensitivity(collection, doc.get("sensitivity")),
                classification=doc.get("classification"),
                classification_effective=data_controls.effective_classification(
                    collection, doc.get("classification")),
                policy_status=doc.get("policy_status") or "clear",
                policy_flags=doc.get("policy_flags"),
                superseded_by=doc.get("superseded_by"),
                superseded_by_filename=doc.get("superseded_by_filename"),
                superseded_at=doc.get("superseded_at"),
                superseded_note=doc.get("superseded_note"),
                metadata=custom_meta_map.get(doc["document_id"]) or None,
            )
            doc_metadata_list.append(doc_metadata)

        return DocumentListResponse(
            documents=doc_metadata_list,
            total_documents=total_documents,
            kind_counts=kind_counts,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to list documents: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list documents: {str(e)}",
        )


def _resolve_document_file(document_id: str, collection_id: str) -> tuple[dict, Path]:
    """The document's record and the file on disk, for the serving endpoints.

    Collection read access runs inside get_indexer; a quarantined document is
    only served to a reviewer; a local reference is read from where it lives.
    404 for every way the file can be missing.
    """
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

    doc_info = indexer.vector_store.metadata_store.get_document_info(document_id)
    if not doc_info:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} not found",
        )
    governance.assert_document_servable(doc_info)

    if doc_info.get("source_type") == "local_reference" and doc_info.get("source_path"):
        doc_path = Path(doc_info["source_path"])
        if not doc_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Source file no longer exists at: {doc_info['source_path']}. The file may have been moved or deleted.",
            )
    else:
        doc_path = governance.document_file(indexer_manager.get_documents_path(collection_id), doc_info)
        if not doc_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document file not found: {doc_info['filename']}",
            )
    return doc_info, doc_path


@router.get(
    "/documents/{document_id}/preview",
    summary="Picture of a cited page",
    tags=["documents"],
    responses={
        200: {"content": {"image/png": {}, "image/jpeg": {}}, "description": "The page as a thumbnail"},
        304: {"description": "Unchanged since the ETag the client holds"},
        404: {"description": "No such document or page, or a format with no page preview"},
    },
)
async def get_page_preview(
    document_id: str,
    request: Request,
    collection_id: str = "default",
    page: int = Query(1, ge=1, description="Page to draw (1-indexed); ignored for image files"),
    width: int = Query(page_preview.DEFAULT_WIDTH, ge=page_preview.MIN_WIDTH, le=page_preview.MAX_WIDTH,
                       description="Thumbnail width in pixels"),
):
    """A small picture of the page a result or chat source cites.

    PDF pages are rendered on request; image documents are scaled. Formats
    without a faithful page rendering (DOCX, Markdown, spreadsheets, code)
    answer 404, which is how a result's `preview_url` says there is nothing
    to show. The response carries an ETag that changes with the file, so a
    replaced or re-indexed source never shows a stale picture.
    """
    try:
        doc_info, doc_path = _resolve_document_file(document_id, collection_id)
        source_format = doc_info.get("source_format") or Path(doc_info["filename"]).suffix.lstrip(".")
        if not page_preview.supports_preview(source_format):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No page preview for .{source_format} files",
            )
        page_number = page if source_format.lower() in page_preview.PDF_FORMATS else 1
        etag = page_preview.etag_for(doc_path, page_number, width)
        cache_headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
        if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=cache_headers)
        try:
            content, media_type = await asyncio.to_thread(
                page_preview.render_preview, doc_path, source_format, page_number, width
            )
        except page_preview.PreviewUnavailable as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        return Response(content=content, media_type=media_type, headers=cache_headers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to render preview for {document_id} page {page}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to render the page preview",
        )


@router.get(
    "/documents/{document_id}/figures/{figure_number}",
    summary="A figure extracted from the document",
    tags=["documents"],
    responses={
        200: {"content": {"image/png": {}, "image/jpeg": {}, "image/gif": {}, "image/webp": {}},
              "description": "The figure as it was embedded in the document"},
        304: {"description": "Unchanged since the ETag the client holds"},
        404: {"description": "No such document or figure"},
    },
)
def get_document_figure(
    document_id: str,
    figure_number: int,
    request: Request,
    collection_id: str = "default",
):
    """One picture pulled out of a document at index time.

    Results and chat sources list the figures on the page they cite under
    `figures`, each with this URL. Access follows the file itself: a
    quarantined document's figures are 404 to everyone but a reviewer.
    """
    if figure_number < 1:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Figure not found")
    try:
        try:
            indexer = get_indexer(collection_id)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        store = indexer.vector_store.metadata_store
        doc_info = store.get_document_info(document_id)
        if not doc_info:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found")
        governance.assert_document_servable(doc_info)
        row = store.get_figure(document_id, figure_number)
        path = figures.resolve_figure_file(indexer.figures_dir, row) if row else None
        if path is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document {document_id} has no figure {figure_number}",
            )
        etag = figures.etag_for(path)
        cache_headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
        if etag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=cache_headers)
        return FileResponse(path, media_type=figures.media_type(row), headers=cache_headers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to serve figure {figure_number} of {document_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to serve the figure",
        )


@router.get(
    "/documents/{document_id}/pdf",
    summary="Download document file",
    tags=["documents"],
    response_class=FileResponse,
)
def get_pdf(
    document_id: str,
    collection_id: str = "default",
):
    """
    Download the document file for a specific document.

    Args:
        document_id: Document ID
        collection_id: Collection containing the document (default: "default")

    For PDFs, the URL can include #page=N to open at a specific page in the browser.
    """
    try:
        doc_info, doc_path = _resolve_document_file(document_id, collection_id)

        # Determine media type based on file extension
        file_ext = Path(doc_info["filename"]).suffix.lower()
        media_types = {
            '.pdf': 'application/pdf',
            '.txt': 'text/plain',
            '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            '.csv': 'text/csv',
            '.md': 'text/markdown',
            '.json': 'application/json',
            # Saved HTML (uploads and fetched links) is shown as source, not
            # rendered: a fetched page's scripts must never run on this origin.
            '.html': 'text/plain; charset=utf-8',
            '.htm': 'text/plain; charset=utf-8',
            # Code files - serve as plain text for browser preview
            '.pas': 'text/plain',
            '.dpr': 'text/plain',
            '.dpk': 'text/plain',
            '.pp': 'text/plain',
            '.inc': 'text/plain',
            '.dfm': 'text/plain',
            '.mod': 'text/plain',
            '.def': 'text/plain',
            '.mi': 'text/plain',
            '.asm': 'text/plain',
            '.s': 'text/plain',
            # Images - browsers preview these natively
            '.png': 'image/png',
            '.jpg': 'image/jpeg',
            '.jpeg': 'image/jpeg',
            '.webp': 'image/webp',
            '.gif': 'image/gif',
            '.bmp': 'image/bmp',
            '.tif': 'image/tiff',
            '.tiff': 'image/tiff',
        }
        media_type = media_types.get(file_ext, 'application/octet-stream')

        # Files that can be previewed inline in the browser
        inline_extensions = {'.pdf', '.txt', '.md', '.json', '.csv', '.html', '.htm',
                            '.pas', '.dpr', '.dpk', '.pp', '.inc', '.dfm',
                            '.mod', '.def', '.mi', '.asm', '.s',
                            '.png', '.jpg', '.jpeg', '.webp', '.gif'}
        disposition = 'inline' if file_ext in inline_extensions else 'attachment'
        return FileResponse(
            path=doc_path,
            media_type=media_type,
            headers={"Content-Disposition": _content_disposition(disposition, doc_info["filename"])},
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to retrieve PDF: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to retrieve PDF: {str(e)}",
        )


@router.get(
    "/documents/{document_id}/chunks",
    response_model=DocumentChunksResponse,
    summary="List indexed chunks for a document",
    tags=["documents"],
)
def get_document_chunks(
    document_id: str,
    collection_id: str = "default",
    include_fields: bool = True,
    max_chunks: int = 1000,
) -> DocumentChunksResponse:
    """
    Return indexed chunks for a document, with optional OCR field/value extraction.

    Args:
        document_id: Document ID
        collection_id: Collection containing the document
        include_fields: If true, extract key/value fields for OCR/hybrid chunks
        max_chunks: Maximum number of chunks to return (safety limit)
    """
    try:
        # Get indexer for the collection
        try:
            indexer = get_indexer(collection_id)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(e),
            )

        metadata_store = indexer.vector_store.metadata_store
        doc_info = metadata_store.get_document_info(document_id)
        if not doc_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document {document_id} not found",
            )
        governance.assert_document_servable(doc_info)

        all_chunks = metadata_store.get_chunks_by_document(document_id)
        if max_chunks > 0:
            all_chunks = all_chunks[:max_chunks]

        # Entity-graph annotations for the explainability view. Best effort:
        # the table may not be backfilled yet (or a fresh corpus pre-migration),
        # in which case every chunk simply has no annotations.
        entities_by_chunk: Dict[str, List[str]] = {}
        if all_chunks:
            try:
                entities_by_chunk = metadata_store.get_entities_for_chunks(
                    [c["chunk_id"] for c in all_chunks]
                )
            except Exception as e:  # noqa: BLE001 - never fail the listing
                logger.warning(
                    f"Failed to load entity annotations for {document_id}: {e}"
                )
                entities_by_chunk = {}

        # Manual ranking interventions shown inline, so a reviewer can see
        # (and clear) what they pinned. Best effort, like the entities.
        boosts_by_chunk: Dict[str, float] = {}
        if all_chunks:
            try:
                boosts_by_chunk = metadata_store.get_chunk_boosts(
                    [c["chunk_id"] for c in all_chunks]
                )
            except Exception as e:  # noqa: BLE001 - never fail the listing
                logger.warning(
                    f"Failed to load chunk boosts for {document_id}: {e}"
                )
                boosts_by_chunk = {}

        chunk_views: List[DocumentChunkView] = []
        for chunk in all_chunks:
            chunk_method = chunk.get("extraction_method") or doc_info.get("extraction_method")
            extracted_fields = None
            form_score = None
            form_like = None
            field_extraction_applied = None

            if include_fields and chunk_method in {"ocr", "hybrid"}:
                text = chunk.get("text", "")
                form_score = estimate_form_likelihood(text)
                form_like = is_form_like_text(text)
                if form_like:
                    field_extraction_applied = True
                    extracted = extract_form_fields(text)
                    if extracted:
                        extracted_fields = extracted
                else:
                    field_extraction_applied = False

            chunk_views.append(
                DocumentChunkView(
                    chunk_id=chunk["chunk_id"],
                    page_number=chunk["page_number"],
                    chunk_index=chunk["chunk_index"],
                    text=pii_detector.redact_if_enabled(chunk["text"]),
                    source_format=chunk.get("source_format"),
                    extraction_method=chunk_method,
                    language=chunk.get("language"),
                    symbol_name=chunk.get("symbol_name"),
                    symbol_type=chunk.get("symbol_type"),
                    line_start=chunk.get("line_start"),
                    line_end=chunk.get("line_end"),
                    extracted_fields=extracted_fields,
                    form_score=round(form_score, 3) if form_score is not None else None,
                    form_like=form_like,
                    field_extraction_applied=field_extraction_applied,
                    entities=entities_by_chunk.get(chunk["chunk_id"]),
                    boost=boosts_by_chunk.get(chunk["chunk_id"]),
                )
            )

        total_chunks = doc_info.get("num_chunks", len(chunk_views))
        extraction_method = doc_info.get("extraction_method")

        # "Replaced by", for the inspector header. Best effort like the rest.
        replaced_by = None
        try:
            replaced_by = metadata_store.get_supersede_info([document_id]).get(document_id)
        except Exception as e:  # noqa: BLE001 - never fail the listing
            logger.warning(f"Failed to load replacement for {document_id}: {e}")

        return DocumentChunksResponse(
            document_id=document_id,
            filename=doc_info.get("filename", ""),
            extraction_method=extraction_method,
            total_chunks=total_chunks,
            returned_chunks=len(chunk_views),
            chunks=chunk_views,
            superseded_by=({"document_id": replaced_by["document_id"],
                            "filename": replaced_by["filename"]} if replaced_by else None),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to list chunks for document {document_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to list document chunks: {str(e)}",
        )


class ChunkBoostRequest(BaseModel):
    """Body for the manual per-chunk ranking intervention."""

    boost: float = Field(..., ge=-1.0, le=1.0, description="Ranking bias in [-1, 1]")
    note: str = Field("", description="Optional reason shown in the inspector")


@router.post(
    "/documents/{document_id}/chunks/{chunk_id}/boost",
    status_code=status.HTTP_200_OK,
    summary="Set a manual ranking bias for a chunk",
    tags=["documents"],
)
def set_chunk_boost(
    document_id: str,
    chunk_id: str,
    body: ChunkBoostRequest,
    collection_id: str = "default",
):
    """Pin a chunk higher (or lower) in retrieval for queries it matches.

    This is the reviewer-facing counterpart to the chunk inspector: when
    retrieval ranks a passage below where a human expects it, set a positive
    boost; a negative one demotes it. The stored value is clamped to [-1, 1]
    and scaled by ``chunk_boost_weight`` at query time; 0 clears the pin.

    Write-gated the same as any source mutation, and audited like one.
    """
    try:
        _require_write(collection_id)
        try:
            indexer = get_indexer(collection_id)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))

        metadata_store = indexer.vector_store.metadata_store
        doc_info = metadata_store.get_document_info(document_id)
        if not doc_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document {document_id} not found",
            )
        governance.assert_document_servable(doc_info)

        # The chunk must actually belong to this document — otherwise a
        # stray id would silently create an orphan row that never applies.
        chunks = metadata_store.get_chunks_by_document(document_id)
        if not any(c["chunk_id"] == chunk_id for c in chunks):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chunk {chunk_id} not found in document {document_id}",
            )

        metadata_store.set_chunk_boost(chunk_id, body.boost, body.note)
        audit.record(
            "chunk.boost",
            collection_id=collection_id,
            document_id=document_id,
            target=chunk_id,
            detail={"boost": body.boost, "note": body.note or None},
        )
        return {"chunk_id": chunk_id, "boost": body.boost}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to set boost for chunk {chunk_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to set chunk boost: {str(e)}",
        )


class SupersedeRequest(BaseModel):
    """Body for marking a document as replaced by another."""

    replaced_by: str = Field(..., min_length=1, description="document_id of the current version")
    note: Optional[str] = Field(None, max_length=500, description="Optional reason shown with the label")


def _supersede_gates(collection_id: str, *document_ids: str):
    """The gates every supersede write passes, in order: write access, the
    collection (read scope + existence), then each document must exist in
    *this* collection and be servable (a quarantined document never takes
    part, so its name cannot leak through the label). Returns the metadata
    store."""
    _require_write(collection_id)
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    store = indexer.vector_store.metadata_store
    for index, document_id in enumerate(document_ids):
        doc_info = store.get_document_info(document_id)
        if not doc_info:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document {document_id} not found in this collection",
            )
        # The replacement's name is shown next to the old document in search,
        # so it must be readable by everyone: not even an admin may name a
        # held document there.
        governance.assert_document_servable(doc_info, allow_admin=(index == 0))
    return store


@router.get(
    "/documents/supersede-suggestions",
    summary="Likely 'replaced by' pairs (v2/v3, copies, identical text)",
    tags=["documents"],
)
def supersede_suggestions(collection_id: str = "default", limit: int = 50) -> dict:
    """Pairs of documents that look like old and new versions of one file.

    Detected from file names (a version, year or revision token, or a
    "(1)" / "- Copy" suffix) and from identical opening text under different
    bytes. These are suggestions only: nothing is applied until an owner
    confirms one with POST /documents/{id}/supersede. Read access suffices.
    """
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    from services import supersede

    store = indexer.vector_store.metadata_store
    try:
        docs = governance.visible_documents(store.list_documents())
        leading = store.get_leading_text() if len(docs) <= 5000 else {}
        visible = {d["document_id"] for d in docs}
        leading = {k: v for k, v in leading.items() if k in visible}
        found = supersede.suggest_supersessions(docs, leading, limit=max(1, min(limit, 200)))
    except Exception as e:  # noqa: BLE001 - a helper, never a failure
        logger.warning(f"Supersede suggestions failed for {collection_id}: {e}")
        found = []
    return {"collection_id": collection_id, "suggestions": found}


@router.get(
    "/documents/{document_id}/connections",
    summary="Everything in the collection connected to or depending on a source",
    tags=["documents"],
)
def get_document_connections(document_id: str, collection_id: str = "default") -> dict:
    """Return a source's links, citations, replacements, and collection objects
    (tasks, skills, saved answers, coverage questions) that reference it.

    Read access suffices; hidden/quarantined sources return 404 and never
    appear as targets."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    from services import document_connections

    result = document_connections.document_connections(collection_id, indexer, document_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id} not found in this collection",
        )
    return result


@router.post(
    "/documents/{document_id}/supersede",
    status_code=status.HTTP_200_OK,
    summary="Mark a document as replaced by a newer one",
    tags=["documents"],
)
def supersede_document(
    document_id: str,
    body: SupersedeRequest,
    collection_id: str = "default",
):
    """Say that ``replaced_by`` is the current version of this document.

    Search then ranks the older document below equally relevant current text
    and labels its passages with the replacement; it is never hidden, and a
    search can ask for it with ``filters.include_superseded``. Both documents
    must be in this collection; a document cannot replace itself or close a
    loop. Write-gated and audited like any source change.
    """
    try:
        _supersede_gates(collection_id, document_id, body.replaced_by)
        try:
            row = governance.set_document_superseded(
                collection_id, document_id, body.replaced_by, body.note)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except KeyError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail=f"Document {e.args[0]} not found in this collection")
        return row
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to mark {document_id} as superseded: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to mark document as replaced: {str(e)}",
        )


@router.delete(
    "/documents/{document_id}/supersede",
    status_code=status.HTTP_200_OK,
    summary="Clear a document's 'replaced by' mark",
    tags=["documents"],
)
def clear_document_supersede(document_id: str, collection_id: str = "default"):
    """Make the document current again. Idempotent."""
    try:
        _supersede_gates(collection_id, document_id)
        return governance.clear_document_superseded(collection_id, document_id)
    except HTTPException:
        raise
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Document {document_id} not found in this collection")
    except Exception as e:
        logger.error(f"Failed to clear replacement for {document_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to clear the replaced mark: {str(e)}",
        )


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete a document from the index",
    tags=["documents"],
)
def delete_document(  # sync: FAISS rebuild on delete runs in the threadpool
    document_id: str,
    collection_id: str = "default",
):
    """
    Remove a document and all its chunks from the index.

    Args:
        document_id: Document ID to delete
        collection_id: Collection containing the document (default: "default")

    This will delete:
    - The document's metadata from the index
    - All chunks associated with the document
    - For uploaded files: the document file from the collection's documents directory
    - For local references: only the index (original file is NOT deleted)
    """
    try:
        # Get indexer for the collection
        try:
            indexer = get_indexer(collection_id)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(e),
            )

        _require_write(collection_id)
        _refuse_while_reindexing(collection_id)

        # A document held for review looks absent to everyone but an admin,
        # here as in /api/v1: only the reviewer may remove it.
        governance.assert_document_servable(
            indexer.vector_store.metadata_store.get_document_info(document_id))

        # Index, collection tracking, file on disk, answer cache, audit —
        # one implementation shared with the admin "remove and block" action.
        try:
            outcome = governance.remove_document(collection_id, document_id)
        except KeyError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document {document_id} not found",
            )

        return {"message": f"Deleted document {document_id}", **outcome}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to delete document: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete document: {str(e)}",
        )


MAX_BULK_DELETE_DOCUMENTS = 200_000


def _held_from_caller(indexer) -> set:
    """Ids of documents this caller may not remove: the ones held for review,
    unless the caller is an admin (the same rule as assert_document_servable)."""
    from services import data_controls

    hidden = indexer.vector_store.metadata_store.get_hidden_document_ids()
    if not hidden or data_controls.current_outside_consumer():
        return hidden
    try:
        require_admin("remove a document held for review")
    except HTTPException:
        return hidden
    return set()


class BulkDeleteRequest(BaseModel):
    """Body for deleting many sources: name them, or ask for all of them."""
    collection_id: str = "default"
    document_ids: Optional[List[str]] = Field(default=None, max_length=MAX_BULK_DELETE_DOCUMENTS)
    everything: bool = False


@router.post(
    "/documents/bulk-delete",
    summary="Delete many sources, or a whole collection's, in the background",
    tags=["documents"],
)
def bulk_delete_documents(body: BulkDeleteRequest, response: Response) -> dict:  # sync: reads the document list
    """
    Start a job that removes sources from the index and their stored files.

    Far cheaper than calling ``DELETE /documents/{id}`` in a loop, and the
    caller does not have to stay connected. Answers 202 with a job to follow on
    ``/documents/upload/{job_id}/stream`` (or ``/status``); cancelling it stops
    at the next batch and keeps the sources not yet reached. 200 with a null
    ``job_id`` when there was nothing to delete.

    Args:
        body: ``document_ids`` to delete, or ``everything: true``. Unknown ids
            are counted in the job's summary rather than refused, since they
            are what a repeated request would find. Documents held for review
            are left out unless the caller is an admin.
    """
    from services import removal_jobs
    from services.reindex_service import is_reindexing

    collection_id = body.collection_id
    if body.everything == (body.document_ids is not None):
        raise HTTPException(
            status_code=422,
            detail="Send either document_ids or everything: true",
        )
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    _require_write(collection_id)

    # A full re-index writes through a second copy of the index, which would
    # not see these deletions and would save over them.
    if is_reindexing(collection_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This collection is being re-indexed. Delete its sources once that has finished.",
        )

    wanted = None if body.everything else body.document_ids
    held = _held_from_caller(indexer)
    if held:
        # Documents held for review stay for the admin to decide on; to
        # anyone else they look absent, so they are left out silently.
        store = indexer.vector_store.metadata_store
        wanted = [d for d in (store.list_document_ids() if wanted is None else wanted) if d not in held]
    if wanted == [] or (wanted is None and not indexer.count_documents()):
        return {"job_id": None, "collection_id": collection_id, "status": "completed",
                "total_files": 0, "processed_files": 0, "job_type": removal_jobs.JOB_TYPE}

    try:
        job_id = removal_jobs.submit(collection_id, wanted, actor=get_request_user())
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    job = upload_service.get_job_status(job_id)

    response.status_code = status.HTTP_202_ACCEPTED
    return UploadJobResponse(**job).model_dump()


class ReportRequest(BaseModel):
    """Body for reporting a document."""
    reason: str = ""


@router.post(
    "/documents/{document_id}/report",
    summary="Report a document for administrator review",
    tags=["documents"],
)
def report_document(document_id: str, body: ReportRequest, request: Request, collection_id: str = "default"):
    """Anyone who can read a collection may flag one of its documents.

    The report lands in the audit trail and, when email is configured,
    in the admins' inboxes. The document itself is untouched — takedown is
    the admin's decision, in the Admin tab.
    """
    get_indexer(collection_id)  # read access check
    try:
        return governance.report_document(
            collection_id, document_id, body.reason, app_url=str(request.base_url)
        )
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found")


class DocumentGovernanceUpdate(BaseModel):
    """Body for per-document governance changes. A field that is left out is
    left alone."""
    sensitivity: str | None = None   # "" or null clears the override
    classification: str | None = None  # a marking id; "" or null clears it


@router.patch(
    "/documents/{document_id}/governance",
    summary="Set a per-document sensitivity label",
    tags=["documents"],
)
def update_document_governance(document_id: str, body: DocumentGovernanceUpdate, collection_id: str = "default"):
    """Override the collection's sensitivity label for one document.

    Owners and readwrite sharees may relabel; the audit trail records who.
    Policy status (quarantine/approve) is admin-only and lives under
    /api/admin — a user cannot clear their own document's hold.
    """
    get_indexer(collection_id)
    _require_write(collection_id)
    try:
        info = get_indexer(collection_id).vector_store.metadata_store.get_document_info(document_id)
        if info is None:
            raise KeyError(document_id)
        fields = body.model_fields_set
        wanted = None
        # Validate the entire request and its authority before writing either
        # field: a refused classification must not change sensitivity.
        if "sensitivity" in fields:
            governance.normalize_sensitivity(body.sensitivity, allow_none=True)
        if "classification" in fields:
            current = info.get("classification")
            wanted = body.classification or None
            if wanted != (current or None):
                wanted = data_controls.normalize(wanted)
            if data_controls.is_local_only(current) and not data_controls.is_local_only(wanted):
                from middleware.user_context import get_request_user
                require_collection_access(collection_id, get_request_user(), owner=True)
        return governance.update_document_governance(
            collection_id, document_id, **body.model_dump(exclude_unset=True),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found")


class DocumentCustomMetadataUpdate(BaseModel):
    """Body for setting/merging custom key/value metadata on a document."""
    metadata: Dict[str, Any] = Field(default_factory=dict)


class BatchDocumentMetadataUpdate(BaseModel):
    """Body for bulk setting/merging custom metadata across multiple documents."""
    updates: Dict[str, Dict[str, Any]] = Field(
        ..., description="Mapping of document_id -> key/value metadata dict"
    )
    merge: bool = Field(True, description="True merges into existing keys; False replaces all custom metadata")


@router.get(
    "/documents/{document_id}/metadata",
    summary="Get custom key/value metadata for a document",
    tags=["documents"],
)
def get_document_custom_metadata(document_id: str, collection_id: str = "default"):
    """Return custom key/value metadata attached to a document."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    store = indexer.vector_store.metadata_store
    info = store.get_document_info(document_id)
    if not info:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found")
    governance.assert_document_servable(info)
    return {
        "collection_id": collection_id,
        "document_id": document_id,
        "metadata": store.get_document_custom_metadata(document_id),
    }


@router.patch(
    "/documents/{document_id}/metadata",
    summary="Merge custom key/value metadata on a document",
    tags=["documents"],
)
def patch_document_custom_metadata(
    document_id: str,
    body: DocumentCustomMetadataUpdate,
    collection_id: str = "default",
):
    """Merge custom key/value pairs into a document's metadata (null/empty clears a key)."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    _require_write(collection_id)
    try:
        updated = indexer.vector_store.metadata_store.set_document_metadata(
            document_id, body.metadata, merge=True
        )
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    audit.record("document.metadata.update", collection_id=collection_id,
                 detail={"document_id": document_id, "keys": sorted(body.metadata.keys())[:30], "merge": True})
    return {"collection_id": collection_id, "document_id": document_id, "metadata": updated}


@router.put(
    "/documents/{document_id}/metadata",
    summary="Replace all custom key/value metadata on a document",
    tags=["documents"],
)
def put_document_custom_metadata(
    document_id: str,
    body: DocumentCustomMetadataUpdate,
    collection_id: str = "default",
):
    """Replace all custom key/value metadata on a document."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    _require_write(collection_id)
    try:
        updated = indexer.vector_store.metadata_store.set_document_metadata(
            document_id, body.metadata, merge=False
        )
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {document_id} not found")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    audit.record("document.metadata.update", collection_id=collection_id,
                 detail={"document_id": document_id, "keys": sorted(body.metadata.keys())[:30], "merge": False})
    return {"collection_id": collection_id, "document_id": document_id, "metadata": updated}


@router.post(
    "/documents/metadata/batch",
    summary="Bulk update custom key/value metadata across documents",
    tags=["documents"],
)
def batch_update_document_metadata(
    body: BatchDocumentMetadataUpdate,
    collection_id: str = "default",
):
    """Set or merge custom key/value metadata for multiple documents in one transaction."""
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    _require_write(collection_id)
    try:
        updated = indexer.vector_store.metadata_store.bulk_set_document_metadata(
            body.updates, merge=body.merge
        )
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document {e.args[0]} not found")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    audit.record("document.metadata.batch", collection_id=collection_id,
                 detail={"document_count": len(updated), "merge": body.merge})
    return {"collection_id": collection_id, "updated": updated}
