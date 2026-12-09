"""Re-indexing service for batch document processing.

Handles:
- Background re-indexing of all documents (global or per-collection)
- Progress tracking
- Configuration snapshot for consistent indexing
- Support for both uploaded files and local file references
"""

import json
import os
import logging
import asyncio
import re
import threading
import time
from pathlib import Path
from typing import Optional, List, Callable, Dict, Any, Tuple
from services.app_database import app_db
from services.collection_locks import collection_write_lock
from services.document_extractor import DocumentExtractor, is_supported_filename
from services.chunker import TextChunker
from services.embedder import create_embedding_service, describe_embedding, ensure_embedding_ready
from services.vector_store import VectorStore
from services.metadata_store import MetadataStore
from services.indexing.indexer import DocumentIndexer
from config import settings

logger = logging.getLogger(__name__)

_EXTENSION_RE = re.compile(r"^\.[a-z0-9][a-z0-9_+\-]{0,19}$")
MAX_REINDEX_EXTENSIONS = 20
# Periodic FAISS checkpoints during full re-index so a mid-run crash never
# leaves SQLite populated with zero vectors on disk.
REINDEX_CHECKPOINT_DOCS = 50
REINDEX_CHECKPOINT_SECONDS = 30.0
# Spreadsheets are indexed into the table store, not as chunks, so they only
# come back through a full re-index of the collection.
_TABULAR_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx", ".xlsm", ".xls"})


def normalize_reindex_extensions(extensions: Any) -> List[str]:
    """Validated, lower-cased, dotted, de-duplicated extensions for a scoped re-index.

    Raises ValueError (the API turns it into a 400) for an empty list, a
    malformed extension, a spreadsheet type, or an extension the server does
    not currently read. The last case matters: a re-index drops the old entry
    and extracts again, and a type that was deleted or disabled can no longer
    be extracted, so re-indexing it would remove the files from the collection.
    Indexed files of a deleted type stay searchable exactly as they are.
    """
    if not isinstance(extensions, (list, tuple)) or not extensions:
        raise ValueError("Name at least one extension to re-index, for example .acme")
    wanted: List[str] = []
    for raw in extensions:
        if not isinstance(raw, str):
            raise ValueError("Extensions must be text such as .acme")
        ext = raw.strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        if not _EXTENSION_RE.match(ext):
            raise ValueError(
                f"'{raw}' is not a usable extension: use a dot followed by letters or digits, such as .acme")
        if ext in _TABULAR_EXTENSIONS:
            raise ValueError(
                f"{ext} files are rebuilt by re-indexing the whole collection, not by extension")
        if not is_supported_filename(f"x{ext}"):
            raise ValueError(
                f"{ext} is not a supported file type right now (the type may have been deleted "
                f"or switched off), so re-indexing those files would remove them from the "
                f"collection. They stay searchable as they are; register {ext} again to re-index them.")
        if ext not in wanted:
            wanted.append(ext)
    if len(wanted) > MAX_REINDEX_EXTENSIONS:
        raise ValueError(f"Re-index at most {MAX_REINDEX_EXTENSIONS} extensions at a time")
    return wanted


def is_reindexing(collection_id: str) -> bool:
    """True while a re-index job that touches this collection is active."""
    job = app_db.get_active_reindex_job()
    if not job:
        return False
    try:
        snapshot = json.loads(job.get("config_snapshot") or "{}")
    except (TypeError, ValueError):
        return True  # cannot tell which collection; assume this one
    target = snapshot.get("collection_id")
    return target is None or target == collection_id


def _refuse_while_removing(collection_id: str) -> None:
    """A re-index reads the document list, so a delete job behind it would
    lose its work to a save it cannot see, or bring deleted sources back."""
    from services.removal_jobs import is_removing

    if is_removing(collection_id):
        raise RuntimeError(
            "Sources in this collection are being deleted. Re-index once that has finished."
        )


def _decisions_before(metadata_store: MetadataStore) -> Dict[str, Dict[str, Any]]:
    """Each document's row as it stands, read before a full re-index empties the table.

    The rebuild writes every row afresh. Without this, an administrator's
    hold was lifted (a quarantined document came back servable), labels and
    classification markings were dropped, and who added each source, and
    when, was forgotten.
    """
    return {
        row["document_id"]: (metadata_store.get_document_info(row["document_id"]) or {})
        for row in metadata_store.list_documents()
    }


def _restore_decisions(metadata_store: MetadataStore, document_id: str, prior: Dict[str, Any]) -> None:
    """Put a document's earlier decisions and attribution back on its rebuilt row."""
    if not prior:
        return
    from types import SimpleNamespace

    from services.sqlite_utils import sqlite_connect

    fresh = metadata_store.get_document_info(document_id) or {}
    ReindexService._carry_over_review(
        metadata_store, SimpleNamespace(document_id=document_id, policy_status=fresh.get("policy_status")), prior)
    if prior.get("written_by"):
        metadata_store.set_document_writer(document_id, prior["written_by"])
    kept = {name: prior[name] for name in ("uploaded_by", "upload_timestamp") if prior.get(name)}
    if kept:
        with sqlite_connect(metadata_store.db_path) as conn:
            conn.execute(
                f"UPDATE documents SET {', '.join(f'{name} = ?' for name in kept)} WHERE document_id = ?",
                (*kept.values(), document_id))
            conn.commit()


# What a full re-index is in the middle of, kept beside the index it is
# rebuilding. The rebuild empties the index first and reads its list of
# sources from that same index, so a server that stopped part-way (a deploy,
# a power cut, the memory limit) came back listing only the sources it had
# reached. The rest stayed on disk with nothing pointing at them, and running
# the re-index again rebuilt only what was listed. With this file the next
# run finishes the work, decisions included.
REINDEX_PENDING = "reindex-pending.json"
# Beside it while the collection was local only when the rebuild began: its
# markings are among the rows being rebuilt (data_controls.holds_local_only).
REINDEX_LOCAL_ONLY = "reindex-local-only"


MISSING_STRATEGIES = frozenset({"stored_text", "skip", "fail"})


def _resolve_document_path(doc: Dict[str, Any], documents_dir: Path) -> Tuple[Optional[Path], Path]:
    """Locate a document's file on disk, trying both its recorded source_path
    and the collection's documents directory before declaring it missing.

    Returns ``(found_path_or_None, expected_path)``.
    """
    from services.governance import document_file

    filename = doc.get("filename") or ""
    source_type = doc.get("source_type") or "upload"
    source_path = doc.get("source_path")
    stored = document_file(documents_dir, {"filename": filename})

    if source_type == "local_reference" and source_path:
        primary = Path(source_path)
        if primary.exists():
            return primary, primary
        if stored.exists():
            return stored, primary
        return None, primary

    if stored.exists():
        return stored, stored

    # Folder-synced or moved files may still exist at their original source_path.
    if source_path and source_type != "url" and not str(source_path).startswith(("http://", "https://")):
        alt = Path(source_path)
        if alt.exists():
            return alt, stored

    return None, stored


def inspect_collection_reindex(metadata_store: MetadataStore, documents_dir: Path) -> Dict[str, Any]:
    """Pre-flight check describing how each source in a collection can be re-indexed.

    Distinguishes sources whose files are on disk, missing files whose extracted
    passages are still in metadata.db (rebuildable without the original file),
    and truly unrecoverable sources (missing file AND zero stored passages).
    """
    doc_list = metadata_store.list_documents()
    on_disk = 0
    missing_with_text = 0
    missing_no_text = 0
    missing_examples: List[str] = []
    unrecoverable_examples: List[str] = []

    for doc in doc_list:
        doc_id = doc.get("document_id")
        filename = doc.get("filename") or doc_id or "unknown"
        found, _expected = _resolve_document_path(doc, documents_dir)
        if found is not None:
            on_disk += 1
            continue
        has_chunks = False
        if doc_id and hasattr(metadata_store, "get_chunks_by_document"):
            try:
                has_chunks = bool(metadata_store.get_chunks_by_document(doc_id))
            except Exception:  # noqa: BLE001
                has_chunks = False
        if has_chunks:
            missing_with_text += 1
            if len(missing_examples) < 8:
                missing_examples.append(filename)
        else:
            missing_no_text += 1
            if len(unrecoverable_examples) < 8:
                unrecoverable_examples.append(filename)
            if len(missing_examples) < 8:
                missing_examples.append(filename)

    return {
        "total_sources": len(doc_list),
        "on_disk": on_disk,
        "missing_files": missing_with_text + missing_no_text,
        "missing_with_text": missing_with_text,
        "missing_no_text": missing_no_text,
        "missing_examples": missing_examples,
        "unrecoverable_examples": unrecoverable_examples,
        "can_reindex_from_text": missing_with_text > 0,
    }


def _write_pending(indexes_dir: Path, document_list: List[Dict[str, Any]],
                   decisions: Dict[str, Dict[str, Any]], local_only: bool) -> None:
    if local_only:
        (indexes_dir / REINDEX_LOCAL_ONLY).write_text("", encoding="utf-8")
    serialized_docs = []
    for doc in document_list:
        entry = {**doc, "path": str(doc["path"]) if doc.get("path") is not None else None}
        serialized_docs.append(entry)
    payload = {
        "documents": serialized_docs,
        "decisions": decisions,
        "local_only": bool(local_only),
    }
    tmp = indexes_dir / (REINDEX_PENDING + ".tmp")
    tmp.write_text(json.dumps(payload, default=str), encoding="utf-8")
    os.replace(tmp, indexes_dir / REINDEX_PENDING)


def _read_pending(indexes_dir: Path) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], bool]:
    """What an interrupted re-index of this collection had still to do: (documents, decisions, local only)."""
    try:
        payload = json.loads((indexes_dir / REINDEX_PENDING).read_text(encoding="utf-8"))
        documents = []
        for doc in payload.get("documents") or []:
            if not isinstance(doc, dict):
                continue
            if doc.get("path"):
                documents.append({**doc, "path": Path(doc["path"])})
            elif doc.get("stored_fallback") and doc.get("stored_chunks"):
                documents.append({**doc, "path": None})
        decisions = {k: v for k, v in (payload.get("decisions") or {}).items() if isinstance(v, dict)}
        return documents, decisions, bool(payload.get("local_only")) or (indexes_dir / REINDEX_LOCAL_ONLY).exists()
    except FileNotFoundError:
        return [], {}, (indexes_dir / REINDEX_LOCAL_ONLY).exists()
    except (OSError, ValueError, AttributeError, TypeError) as e:
        logger.error(f"Could not read {indexes_dir / REINDEX_PENDING}: {e}")
        return [], {}, True


def _clear_pending(indexes_dir: Path) -> None:
    for name in (REINDEX_PENDING, REINDEX_LOCAL_ONLY):
        try:
            (indexes_dir / name).unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"Could not remove {indexes_dir / name}: {e}")


def _refuse_while_adding(collection_id: str) -> None:
    """A re-index swaps the collection's index for a rebuilt one when it ends.

    A job still adding sources holds the old one: the rest of its files then
    failed against a closed index, and what it had added after the re-index
    read its list was wiped.
    """
    from services.upload_service import upload_service

    if upload_service.has_live_job(collection_id):
        raise RuntimeError(
            "Sources are still being added to this collection. Re-index once that job has finished."
        )


REINDEXING_REFUSAL = ("This collection is being re-indexed. Add or remove its sources once that has "
                      "finished; the jobs list shows how far it is.")


def _safe_supersede_marks(store) -> list:
    """Owners' 'replaced by' marks, read before a reindex rebuilds the table.
    A reindex must not fail because of this bookkeeping."""
    try:
        return store.list_supersede_marks()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not read 'replaced by' marks before reindex: {e}")
        return []


def _safe_restore_supersede_marks(store, marks: list) -> None:
    if not marks:
        return
    try:
        restored = store.restore_supersede_marks(marks)
        logger.info(f"Restored {restored}/{len(marks)} 'replaced by' marks after reindex")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not restore 'replaced by' marks after reindex: {e}")


def _restore_source(metadata_store: MetadataStore, document_id: str, doc_info: Dict[str, Any]) -> None:
    """Give a re-indexed document back the source type and path it had.

    Indexing writes a fresh row typed 'upload'. Every other type says
    something the app relies on: a pasted note ('text'), a link ('url'), a
    synced file a later sync must find again ('folder_sync'), an agent's
    note an agent may replace ('agent_note'), a file read in place
    ('local_reference').
    """
    source_type = doc_info.get("source_type") or "upload"
    if source_type == "upload":
        return
    metadata_store.update_document_source(
        document_id=document_id, source_path=doc_info.get("source_path"), source_type=source_type,
    )


class ReindexService:
    """Manages document re-indexing operations."""

    def __init__(self):
        self.current_job_id: Optional[int] = None
        self.current_collection_id: Optional[str] = None
        self.is_running = False
        self.reload_callback: Optional[Callable[[str], None]] = None  # Takes collection_id
        # asyncio keeps only a weak reference to tasks; hold them until done.
        self._tasks: set = set()
        # Guards check-then-create so concurrent start calls cannot launch two
        # re-indexes at once.
        self._start_lock = threading.Lock()
        # Cooperative cancellation flags keyed by job_id.
        self._cancel_flags: Dict[int, bool] = {}
        self._cancel_lock = threading.Lock()
        # Tracks how many documents were processed before a cancel.
        self._processed_counts: Dict[int, int] = {}
        # job id -> what it is doing inside the current file. Lives here, not
        # on the job row: it changes per embedding batch, means nothing once
        # the job ends, and a large PDF is minutes of work on one progress step.
        self._live: Dict[int, Dict[str, Any]] = {}

    def live_progress(self, job_id: int) -> Dict[str, Any]:
        """Phase and detail of a running job; empty once it has finished."""
        return dict(self._live.get(job_id) or {})

    def _set_live(self, job_id: int, phase: str, detail: Optional[str] = None, progress: int = 0,
                  chunks_done: int = 0, chunks_total: int = 0) -> None:
        self._live[job_id] = {
            "phase": phase, "phase_detail": detail, "phase_progress": progress,
            "chunks_processed": chunks_done, "chunks_total": chunks_total,
        }

    def cancel_requested(self, job_id: int) -> bool:
        with self._cancel_lock:
            return bool(self._cancel_flags.get(job_id))

    def _is_cancelled(self, job_id: int) -> bool:
        with self._cancel_lock:
            return bool(self._cancel_flags.get(job_id))

    def cancel_reindex(self, job_id: Optional[int] = None) -> str:
        """Ask the active re-index job to stop at the next file boundary.

        Returns ``"cancelling"`` if the job is live and will stop cleanly,
        ``"cancelled"`` if an orphaned DB row was closed out directly, or
        ``""`` when no matching active job exists.
        """
        target_id = job_id if job_id is not None else self.current_job_id
        if target_id is None:
            return ""
        with self._cancel_lock:
            if self.is_running and self.current_job_id == target_id:
                self._cancel_flags[target_id] = True
                logger.info(f"Cancellation requested for re-index job {target_id}")
                return "cancelling"
        # Not running in memory: if the DB row is still active (e.g. pending
        # or orphaned), mark it cancelled directly so it cannot block future runs.
        row = app_db.get_reindex_job(target_id)
        if row and row.get("status") in ("pending", "running"):
            with self._cancel_lock:
                self._cancel_flags[target_id] = True
            app_db.update_reindex_job(
                target_id, status="cancelled", current_file=None,
                error="Cancelled before finishing",
            )
            return "cancelled"
        return ""

    def request_shutdown(self) -> None:
        """Ask any running re-index job to stop cleanly at the next file boundary."""
        with self._cancel_lock:
            if self.is_running and self.current_job_id is not None:
                self._cancel_flags[self.current_job_id] = True

    def _reindex_from_stored_chunks(
        self,
        indexer: DocumentIndexer,
        vector_store: VectorStore,
        doc_info: Dict[str, Any],
        decisions: Optional[Dict[str, Dict[str, Any]]],
        report: Callable[[str, int, Optional[str], int, int], None],
    ):
        """Rebuild a source's vectors and keyword entries from its saved passages
        when the original file is not on disk (e.g. bundle imported without
        originals, or moved folder)."""
        from models.schemas import ChunkMetadata, DocumentMetadata
        from services.clock import utcnow

        raw_chunks = doc_info.get("stored_chunks") or []
        if not raw_chunks:
            raise FileNotFoundError("the file is not on disk and has no saved passages to rebuild from")

        stored_doc = doc_info.get("stored_doc") or {}
        document_id = doc_info.get("document_id") or raw_chunks[0]["document_id"]
        filename = doc_info.get("filename") or stored_doc.get("filename") or raw_chunks[0]["filename"]

        valid_fields = set(ChunkMetadata.model_fields)
        chunks = [
            ChunkMetadata(**{k: v for k, v in row.items() if k in valid_fields})
            for row in raw_chunks
        ]
        num_chunks = len(chunks)
        report("embedding", 0, f"Re-embedding {num_chunks} saved passages for {filename}", 0, num_chunks)

        def _embed_progress(done: int, total: int):
            report(
                "embedding",
                min(100, int(done / total * 100)) if total else 100,
                f"Embedded {done}/{total} passages",
                done,
                total,
            )

        embeddings = indexer._embed(
            indexer._texts_to_embed(chunks),
            progress_callback=_embed_progress,
        )
        report(
            "saving", 0,
            f"Saving {num_chunks} passages for {filename}",
            num_chunks, num_chunks,
        )
        vector_store.add_chunks(chunks, embeddings)

        num_pages = int(
            stored_doc.get("num_pages")
            or max((c.page_number for c in chunks), default=1)
        )
        indexed_at = stored_doc.get("upload_timestamp") or utcnow().isoformat()
        source_format = (
            stored_doc.get("source_format")
            or chunks[0].source_format
            or Path(filename).suffix.lower().lstrip(".")
            or "txt"
        )
        extraction_method = stored_doc.get("extraction_method") or chunks[0].extraction_method or "text"
        vector_store.metadata_store.add_document(
            document_id=document_id,
            filename=filename,
            num_pages=num_pages,
            num_chunks=num_chunks,
            upload_timestamp=indexed_at,
            source_format=source_format,
            extraction_method=extraction_method,
            embedding_model=indexer.embedding_service.model_name,
            chunk_size=indexer.text_chunker.chunk_size,
            chunk_overlap=indexer.text_chunker.chunk_overlap,
            injection_warnings=stored_doc.get("injection_warnings"),
            uploaded_by=stored_doc.get("uploaded_by"),
            content_hash=stored_doc.get("content_hash"),
            sensitivity=stored_doc.get("sensitivity"),
            policy_status=stored_doc.get("policy_status") or "clear",
            policy_flags=stored_doc.get("policy_flags"),
            file_size=stored_doc.get("file_size"),
        )
        _restore_source(vector_store.metadata_store, document_id, doc_info)
        _restore_decisions(
            vector_store.metadata_store,
            document_id,
            (decisions or {}).get(document_id) or stored_doc,
        )
        report("saving", 100, f"Saved {num_chunks} passages", num_chunks, num_chunks)
        return DocumentMetadata(
            document_id=document_id,
            filename=filename,
            total_pages=num_pages,
            total_chunks=num_chunks,
            indexed_at=indexed_at,
            source_format=source_format,
            extraction_method=extraction_method,
            embedding_model=indexer.embedding_service.model_name,
            chunk_size=indexer.text_chunker.chunk_size,
            chunk_overlap=indexer.text_chunker.chunk_overlap,
        )

    def _reindex_documents(self, job_id: int, indexer: DocumentIndexer, vector_store: VectorStore,
                           document_list: List[Dict[str, Any]],
                           decisions: Optional[Dict[str, Dict[str, Any]]] = None) -> List[str]:
        """Index these documents again, reporting as it goes. Returns the failures.

        The caller has already cleared the index, so a file that fails here is
        no longer in the collection: the job has to say so, not finish green.
        """
        total_docs = len(document_list)
        failures: List[str] = []
        processed = 0
        docs_since_save = 0
        last_save_at = time.monotonic()

        def report(phase: str, progress: int, detail: Optional[str], chunks_done: int, chunks_total: int) -> None:
            self._set_live(job_id, phase, detail, progress, chunks_done, chunks_total)

        for idx, doc_info in enumerate(document_list, 1):
            if self._is_cancelled(job_id):
                logger.info(f"Re-index job {job_id} stopping at file {idx}/{total_docs} after cancellation")
                break
            doc_path = doc_info.get("path")
            stored_fallback = bool(doc_info.get("stored_fallback"))
            display_name = (
                doc_info.get("filename")
                or (doc_path.name if doc_path is not None else None)
                or doc_info.get("document_id")
                or f"source-{idx}"
            )
            source_type = doc_info.get("source_type", "upload")

            app_db.update_reindex_job(job_id, current_file=display_name, processed_documents=idx - 1)
            if stored_fallback:
                self._set_live(job_id, "embedding", f"Re-embedding saved text for {display_name}")
                logger.info(
                    f"Re-indexing ({idx}/{total_docs}) from stored passages: {display_name} "
                    f"(source_type={source_type})"
                )
            else:
                self._set_live(job_id, "extracting", f"Reading {display_name}")
                logger.info(f"Re-indexing ({idx}/{total_docs}): {display_name} (source_type={source_type})")

            try:
                if stored_fallback:
                    metadata = self._reindex_from_stored_chunks(
                        indexer, vector_store, doc_info, decisions, report
                    )
                else:
                    if doc_path is None or not doc_path.exists():
                        raise FileNotFoundError("the file is no longer there")

                    metadata = indexer.index_document_with_progress(
                        doc_path, doc_path.name, progress_callback=report,
                    )

                    _restore_source(vector_store.metadata_store, metadata.document_id, doc_info)
                    # By the id it had: a file read in place may have changed since.
                    _restore_decisions(vector_store.metadata_store, metadata.document_id,
                                       (decisions or {}).get(doc_info.get("document_id") or metadata.document_id))

                processed += 1
                docs_since_save += 1
                logger.info(
                    f"Indexed {display_name}: "
                    f"{metadata.total_pages} pages, {metadata.total_chunks} chunks"
                )

            except Exception as e:
                logger.error(f"Failed to process {display_name}: {e}")
                failures.append(f"{display_name}: {e}")

            now = time.monotonic()
            if docs_since_save >= REINDEX_CHECKPOINT_DOCS or (
                docs_since_save > 0 and now - last_save_at >= REINDEX_CHECKPOINT_SECONDS
            ):
                try:
                    vector_store.save()
                    docs_since_save = 0
                    last_save_at = now
                except Exception as save_err:
                    logger.warning(f"Re-index job {job_id} checkpoint save failed: {save_err}")

        self._processed_counts[job_id] = processed
        return failures

    @staticmethod
    def _relabel(collection_id: str, model: Optional[str]) -> None:
        if not model:
            return
        from services.collection_service import collection_service
        collection_service.update_collection(collection_id=collection_id, embedding_model=model)
        logger.info(f"Collection {collection_id} now records embedding model {model}")

    def _finish_reindex(self, job_id: int, total_docs: int, failures: List[str]) -> None:
        """Close the job out, naming any file that did not come back."""
        if failures:
            shown = "; ".join(failures[:5]) + (
                f"; and {len(failures) - 5} more" if len(failures) > 5 else "")
            app_db.update_reindex_job(
                job_id, status="failed", processed_documents=total_docs - len(failures), current_file=None,
                error=(f"{len(failures)} of {total_docs} file(s) could not be re-indexed and are "
                       f"no longer searchable: {shown}"),
            )
            return
        app_db.update_reindex_job(
            job_id, status="completed", processed_documents=total_docs, current_file=None
        )

    def _spawn(self, fn: Callable, **kwargs) -> None:
        """Run a blocking job body on a worker thread.

        The job bodies are entirely synchronous - extraction, per-page vision
        OCR over the network, embedding, saving - so running them as a plain
        coroutine froze the event loop for the whole job: every request,
        health checks included, hung until a 400-page PDF finished OCR.
        """
        task = asyncio.create_task(asyncio.to_thread(fn, **kwargs))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def start_collection_reindex(
        self,
        collection_id: str,
        documents_dir: Path,
        indexes_dir: Path,
        embedding_model: str,
        chunk_size: int,
        chunk_overlap: int,
        embedding_dim: int = 384,
        relabel_to: Optional[str] = None,
        missing_strategy: str = "stored_text",
    ) -> int:
        """Start a re-indexing job for a specific collection.

        ``relabel_to`` names a new model for the collection: its record is
        changed only after the index rebuilt with that model is saved (B8).
        ``missing_strategy`` controls how sources whose original files are not
        on disk are handled: ``"stored_text"`` (default — re-embeds saved
        passages from metadata.db), ``"skip"`` (re-embeds saved passages when
        present and skips unrecoverable sources), or ``"fail"`` (abort before
        clearing if any original file is missing).
        """
        if missing_strategy not in MISSING_STRATEGIES:
            raise ValueError(f"Unknown missing_strategy '{missing_strategy}'")
        with self._start_lock:
            # Check if already running
            active_job = app_db.get_active_reindex_job()
            if active_job:
                raise RuntimeError(
                    f"Re-indexing job {active_job['id']} is already running"
                )
            _refuse_while_removing(collection_id)
            _refuse_while_adding(collection_id)

            # Create job record with collection info
            config_snapshot = {
                "collection_id": collection_id,
                "embedding_model": embedding_model,
                "chunk_size": chunk_size,
                "chunk_overlap": chunk_overlap,
                "missing_strategy": missing_strategy,
            }

            job_id = app_db.create_reindex_job(config_snapshot)

        self._spawn(
            self._run_collection_reindex,
            job_id=job_id,
            collection_id=collection_id,
            documents_dir=documents_dir,
            indexes_dir=indexes_dir,
            embedding_model=embedding_model,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            embedding_dim=embedding_dim,
            relabel_to=relabel_to,
            missing_strategy=missing_strategy,
        )

        return job_id

    async def start_extension_reindex(
        self,
        collection_id: str,
        extensions: List[str],
        indexer_provider: Optional[Callable[[str], DocumentIndexer]] = None,
        documents_dir: Optional[Path] = None,
    ) -> int:
        """Start a job that re-indexes only the documents with the given extensions.

        Everything else in the collection is left exactly as it is. The job
        works through the collection's own live indexer (the one uploads and
        deletes use), so nothing it writes can be overwritten by, or overwrite,
        the copy of the index held in memory.

        Args:
            collection_id: Collection to re-index
            extensions: Extensions such as ``['.acme']``; see
                `normalize_reindex_extensions` for what is accepted
            indexer_provider: ``collection_id -> DocumentIndexer``; defaults to
                the indexer manager's
            documents_dir: Where uploaded files live; defaults to the collection's

        Returns:
            Job ID for tracking progress

        Raises:
            ValueError: Nothing to do, or an extension that cannot be re-indexed
            RuntimeError: A re-indexing job is already running, or a delete job
                is at work on this collection
        """
        wanted = normalize_reindex_extensions(extensions)

        with self._start_lock:
            active_job = app_db.get_active_reindex_job()
            if active_job:
                raise RuntimeError(
                    f"Re-indexing job {active_job['id']} is already running"
                )
            _refuse_while_removing(collection_id)
            _refuse_while_adding(collection_id)

            if indexer_provider is None or documents_dir is None:
                from services.indexer_manager import indexer_manager
                indexer_provider = indexer_provider or indexer_manager.get_indexer
                documents_dir = documents_dir or indexer_manager.get_documents_path(collection_id)

            config_snapshot = {
                "collection_id": collection_id,
                "extensions": wanted,
                "scope": "extensions",
            }
            job_id = app_db.create_reindex_job(config_snapshot)

        self._spawn(
            self._run_extension_reindex,
            job_id=job_id,
            collection_id=collection_id,
            documents_dir=documents_dir,
            extensions=wanted,
            indexer_provider=indexer_provider,
        )

        return job_id

    def _run_collection_reindex(
        self,
        job_id: int,
        collection_id: str,
        documents_dir: Path,
        indexes_dir: Path,
        embedding_model: str,
        chunk_size: int,
        chunk_overlap: int,
        embedding_dim: int,
        relabel_to: Optional[str] = None,
        missing_strategy: str = "stored_text",
    ):
        """Run the re-indexing process for a collection in background.

        Args:
            job_id: Job ID for tracking
            collection_id: Collection being reindexed
            documents_dir: Directory with documents
            indexes_dir: Directory for indexes
            embedding_model: Model name
            chunk_size: Characters per chunk
            chunk_overlap: Overlap size
            embedding_dim: Embedding dimensions
        """
        import inspect

        vector_store: Optional[VectorStore] = None
        try:
            self.is_running = True
            self.current_job_id = job_id
            self.current_collection_id = collection_id

            if self._is_cancelled(job_id):
                app_db.update_reindex_job(
                    job_id, status="cancelled", processed_documents=0,
                    current_file=None, error="Cancelled before starting",
                )
                return

            # Update job status
            app_db.update_reindex_job(job_id, status="running")
            self._set_live(job_id, "preparing", "Loading the embedding model")

            # Initialize services with new config
            # Route through the shared factory so a reindex re-embeds with the
            # SAME provider queries use (a hardcoded local EmbeddingService here
            # silently produced mismatched vectors under EMBEDDING_PROVIDER=ollama).
            embedding_service = create_embedding_service(collection_model=embedding_model)
            text_chunker = TextChunker(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap
            )
            document_extractor = DocumentExtractor(
                enable_ocr=settings.enable_ocr,
                ocr_max_pages=settings.ocr_max_pages,
                ocr_max_file_mb=settings.ocr_max_file_mb,
                vision_ocr_provider=settings.vision_ocr_provider,
                vision_ocr_model=settings.vision_ocr_model,
                vision_ocr_api_key=settings.vision_ocr_api_key,
                ollama_base_url=settings.ollama_base_url,
            )

            # Create new vector store in collection's indexes directory
            vector_store = VectorStore(
                index_dir=indexes_dir,
                embedding_dim=embedding_service.embedding_dim,
                # A model change is exactly when the dimension moves; the old
                # index is cleared below anyway.
                discard_mismatched_index=True,
            )
            vector_store.embedding_info = describe_embedding(embedding_service)

            # Delegate all per-document work to DocumentIndexer so CSV/XLSX
            # files get routed through the tabular path (structured SQL
            # tables + row-level chunks) and code files get symbol-aware
            # chunking. Previously this loop reinvented the chunk-embed-add
            # pipeline and silently skipped the tabular branch, leaving
            # csv_schemas empty after a re-index.
            from services import data_controls

            indexer = DocumentIndexer(
                vector_store=vector_store,
                embedding_service=data_controls.guard_embedding(embedding_service, collection_id),
                document_extractor=document_extractor,
                text_chunker=text_chunker,
            )
            indexer.collection_id = collection_id

            # Get list of documents from metadata store (includes local references
            # and, under missing_strategy='stored_text'|'skip', stored-text
            # fallback entries for sources whose original files are not on disk).
            sig_params = inspect.signature(self._get_documents_to_reindex).parameters
            if "allow_stored_fallback" in sig_params:
                document_list = self._get_documents_to_reindex(
                    vector_store.metadata_store,
                    documents_dir,
                    allow_stored_fallback=(missing_strategy in ("stored_text", "skip")),
                    skip_missing=(missing_strategy == "skip"),
                )
            else:
                document_list = self._get_documents_to_reindex(
                    vector_store.metadata_store,
                    documents_dir,
                )

            # What an interrupted re-index had not reached is not in the
            # index any more, so it is not in that list. It is in the record
            # that run left.
            left_documents, left_decisions, left_local_only = _read_pending(indexes_dir)

            def _doc_key(doc: Dict[str, Any]) -> str:
                if doc.get("document_id"):
                    return f"id:{doc['document_id']}"
                return f"path:{doc.get('path') or ''}"

            listed = {_doc_key(doc) for doc in document_list}
            carried = [doc for doc in left_documents if _doc_key(doc) not in listed]
            if carried:
                logger.warning(f"Re-index of {collection_id}: taking up {len(carried)} source(s) an "
                               f"interrupted re-index had not reached")
                document_list.extend(carried)

            total_docs = len(document_list)
            stored_count = sum(1 for doc in document_list if doc.get("stored_fallback"))
            if stored_count:
                logger.info(
                    f"Re-index of {collection_id}: {stored_count}/{total_docs} source(s) will be "
                    f"rebuilt from stored text because their original files are not on disk"
                )
            app_db.update_reindex_job(job_id, total_documents=total_docs)

            if self._is_cancelled(job_id):
                app_db.update_reindex_job(
                    job_id, status="cancelled", processed_documents=0,
                    current_file=None, error="Cancelled before clearing the existing index",
                )
                return

            if total_docs == 0:
                # Nothing to rebuild: an empty collection may take the new
                # model at once, since no vectors carry the old one.
                self._relabel(collection_id, relabel_to)
                if relabel_to and self.reload_callback:
                    try:
                        self.reload_callback(collection_id)
                    except Exception as e:  # noqa: BLE001
                        logger.error(f"Failed to reload indexer for collection {collection_id}: {e}")
                _clear_pending(indexes_dir)
                app_db.update_reindex_job(
                    job_id,
                    status="completed",
                    processed_documents=0
                )
                return

            # Clear existing index AFTER getting the document list
            logger.info(f"Clearing existing index for collection {collection_id} (job {job_id})")
            self._set_live(job_id, "clearing", "Clearing the old index")
            # Owners' "replaced by" calls live in the table clear_index empties;
            # document ids are content hashes, so they can be put back below.
            supersede_marks = _safe_supersede_marks(vector_store.metadata_store)
            # So are the decisions about each document, and the marking that
            # keeps a collection's text on this network.
            # What the index says now wins over what an interrupted run
            # recorded: it holds what that run had already put back.
            decisions = {**left_decisions, **_decisions_before(vector_store.metadata_store)}
            was_local_only = data_controls.holds_local_only(collection_id) or left_local_only
            _write_pending(indexes_dir, document_list, decisions, was_local_only)
            vector_store.clear_index()

            # A full re-index always upgrades the collection to the current
            # indexing recipe (even if an older recipe number was recorded).
            from services.indexing import embedding_text
            if hasattr(vector_store.metadata_store, "set_index_info"):
                embedding_text.write_recipe(vector_store.metadata_store, embedding_text.CURRENT_RECIPE)
            if hasattr(indexer, "_recipe"):
                indexer._recipe = embedding_text.CURRENT_RECIPE

            with data_controls.keeping_local(collection_id, was_local_only):
                failures = self._reindex_documents(job_id, indexer, vector_store, document_list, decisions)

            _safe_restore_supersede_marks(vector_store.metadata_store, supersede_marks)

            # Save the index to disk
            logger.info("Saving re-indexed data to disk...")
            self._set_live(job_id, "saving", "Saving the new index")
            vector_store.save()

            if self._is_cancelled(job_id):
                # Keep REINDEX_PENDING on disk so the next re-index seamlessly
                # picks up the documents not yet reached.
                processed = self._processed_counts.get(job_id, 0)
                if self.reload_callback:
                    try:
                        self.reload_callback(collection_id)
                    except Exception as e:
                        logger.error(f"Failed to reload indexer after cancelled re-index: {e}")
                app_db.update_reindex_job(
                    job_id,
                    status="cancelled",
                    processed_documents=processed,
                    current_file=None,
                    error=(
                        f"Stopped after {processed} of {total_docs} file(s). "
                        f"Run re-index again to finish the rest."
                    ),
                )
                logger.info(f"Re-indexing job {job_id} for collection {collection_id} cancelled at {processed}/{total_docs}")
                return

            # Every source was either put back or named as a failure below.
            _clear_pending(indexes_dir)
            # B8: the new vectors are on disk; only now does the collection's
            # record name the model that made them.
            self._relabel(collection_id, relabel_to)

            # Swap the rebuilt index in before saying the job is over: whoever
            # is watching reloads the moment it does, and must see the new one.
            if self.reload_callback:
                try:
                    self.reload_callback(collection_id)
                    logger.info(f"Collection {collection_id} indexer reloaded successfully")
                except Exception as e:
                    logger.error(f"Failed to reload indexer for collection {collection_id}: {e}")

            self._finish_reindex(job_id, total_docs, failures)
            logger.info(f"Re-indexing job {job_id} for collection {collection_id} finished")

        except Exception as e:
            logger.error(f"Re-indexing job {job_id} failed: {e}")
            app_db.update_reindex_job(
                job_id,
                status="failed",
                error=str(e)
            )

        finally:
            if vector_store is not None:
                try:
                    vector_store.close()
                except Exception as close_err:
                    logger.debug(f"Closing temporary reindex vector store failed: {close_err}")
            self.is_running = False
            self.current_job_id = None
            self.current_collection_id = None
            self._live.pop(job_id, None)
            self._processed_counts.pop(job_id, None)
            with self._cancel_lock:
                self._cancel_flags.pop(job_id, None)

    def _run_extension_reindex(
        self,
        job_id: int,
        collection_id: str,
        documents_dir: Path,
        extensions: List[str],
        indexer_provider: Callable[[str], DocumentIndexer],
    ):
        """Re-index the documents with the given extensions, one at a time.

        Runs against the collection's live indexer. Uploads, deletes and this
        job all write through that one VectorStore, whose lock serialises the
        FAISS index, so the copy in memory is never stale and the final save
        cannot lose an upload that landed while the job ran. (A second
        VectorStore over the same directory, as a full re-index builds, would
        leave the live one holding vectors for rows this job deleted, and
        whichever saved last would win.) There is therefore no reload step.

        Per document: extract, apply the content policy and embed first, and
        only then swap the old chunks for the new ones. A file that fails at
        any of those steps keeps its previous index entry. Review decisions
        (approval, quarantine, injection review, sensitivity) carry over, so a
        re-index cannot release a document an admin is holding.
        """
        try:
            self.is_running = True
            self.current_job_id = job_id
            self.current_collection_id = collection_id

            from services import data_controls

            if self._is_cancelled(job_id):
                app_db.update_reindex_job(
                    job_id, status="cancelled", processed_documents=0,
                    current_file=None, error="Cancelled before starting",
                )
                return

            app_db.update_reindex_job(job_id, status="running")
            self._set_live(job_id, "preparing", "Checking embedding model and sources")

            indexer = indexer_provider(collection_id)
            # A model that cannot embed would fail every file after it was
            # already read; say so once, before anything changes.
            ensure_embedding_ready(indexer.embedding_service)
            metadata_store = indexer.vector_store.metadata_store

            # Raises, before anything is touched, when a listed source file is gone.
            document_list = self._get_documents_to_reindex(
                metadata_store, documents_dir, extensions=extensions, strict=True
            )

            total_docs = len(document_list)
            app_db.update_reindex_job(job_id, total_documents=total_docs)

            if total_docs == 0:
                app_db.update_reindex_job(job_id, status="completed", processed_documents=0)
                return

            logger.info(
                f"Extension re-index {job_id}: {total_docs} document(s) matching "
                f"{', '.join(extensions)} in collection {collection_id}"
            )

            # Owners' "replaced by" marks survive the swaps: each swap rebuilds
            # the document row, which would otherwise drop superseded_by/at/note.
            supersede_marks = _safe_supersede_marks(metadata_store)

            # Fail closed while the swaps run: each swap deletes a document
            # row and writes it again, and a collection held local only by a
            # marking on one of those documents read as open the moment its
            # row went — the rest of its text could go to the outside
            # embedding provider mid-job (data_controls.keeping_local, the
            # same guard the full re-index holds).
            failures: List[str] = []
            processed = 0
            cancelled = False
            with data_controls.keeping_local(collection_id, data_controls.holds_local_only(collection_id)):
                for idx, doc_info in enumerate(document_list, 1):
                    if self._is_cancelled(job_id):
                        cancelled = True
                        break
                    doc_path = doc_info["path"]
                    app_db.update_reindex_job(
                        job_id, current_file=doc_path.name, processed_documents=idx - 1
                    )
                    self._set_live(
                        job_id, "embedding",
                        f"Re-indexing {doc_path.name} ({idx}/{total_docs})",
                        progress=0,
                    )
                    try:
                        with collection_write_lock(collection_id):
                            self.replace_document(indexer, doc_info, collection_id)
                        processed += 1
                        logger.info(f"Re-indexed ({idx}/{total_docs}): {doc_path.name}")
                    except Exception as e:
                        logger.error(f"Failed to re-index {doc_path.name}: {e}")
                        failures.append(f"{doc_path.name}: {e}")

            _safe_restore_supersede_marks(metadata_store, supersede_marks)

            self._set_live(job_id, "saving", "Saving the updated index", progress=100)
            indexer.save_index()

            if cancelled:
                app_db.update_reindex_job(
                    job_id,
                    status="cancelled",
                    processed_documents=processed,
                    current_file=None,
                    error=(
                        f"Stopped after re-indexing {processed} of {total_docs} file(s). "
                        f"Unreached files kept their previous index entries."
                    ),
                )
            elif failures:
                shown = "; ".join(failures[:5]) + (
                    f"; and {len(failures) - 5} more" if len(failures) > 5 else "")
                app_db.update_reindex_job(
                    job_id,
                    status="failed",
                    processed_documents=total_docs - len(failures),
                    current_file=None,
                    error=(f"{len(failures)} of {total_docs} file(s) could not be re-indexed "
                           f"(files that failed before being replaced keep their previous entry): {shown}"),
                )
            else:
                app_db.update_reindex_job(
                    job_id, status="completed", processed_documents=total_docs, current_file=None
                )
            logger.info(f"Extension re-indexing job {job_id} for collection {collection_id} finished")

        except Exception as e:
            logger.error(f"Extension re-indexing job {job_id} failed: {e}")
            app_db.update_reindex_job(job_id, status="failed", error=str(e))

        finally:
            self.is_running = False
            self.current_job_id = None
            self.current_collection_id = None
            self._live.pop(job_id, None)
            with self._cancel_lock:
                self._cancel_flags.pop(job_id, None)

    def replace_document(
        self, indexer: DocumentIndexer, doc_info: Dict[str, Any], collection_id: str
    ) -> Any:
        """Swap one document's chunks for freshly extracted ones; returns the new metadata.

        Reading, the content policy and the embedding model can all refuse the
        new version, and each does so while the old one is still whole. The
        caller holds the collection's write lock.
        """
        metadata_store = indexer.vector_store.metadata_store
        doc_path: Path = doc_info["path"]
        old_id = doc_info.get("document_id")
        prior = metadata_store.get_document_info(old_id) if old_id else None
        uploaded_by = (prior or {}).get("uploaded_by")

        prepared = indexer.prepare_document(
            doc_path, doc_path.name, collection_id=collection_id, uploaded_by=uploaded_by,
        )
        if prepared is None:
            # A table has no chunks to swap: indexing the same bytes rebuilds their
            # tables in place, and changed bytes make new tables beside the old ones.
            new = indexer.index_document(
                doc_path, doc_path.name, collection_id=collection_id, uploaded_by=uploaded_by,
            )
            if old_id and old_id != new.document_id:
                indexer.delete_document(old_id)
        else:
            from services import data_controls

            # Kept from an outside embedding provider: indexed for keyword search,
            # which index_prepared_documents does when it is given no vectors.
            embeddings = None if data_controls.embedding_withheld(collection_id) else (
                indexer.embedding_service.embed_texts(indexer._texts_to_embed(prepared.chunks)))

            # The old entry goes only now that the new one is ready, and the swap
            # holds the index lock so a search never sees the document half-way.
            with indexer.vector_store._index_lock:
                for stale_id in {old_id, prepared.document_id} - {None}:
                    indexer.delete_document(stale_id)
                try:
                    new = indexer.index_prepared_documents([prepared], embeddings=embeddings)[0]
                except Exception as e:
                    raise RuntimeError(
                        f"{e} - the previous version was already removed, so run a full "
                        f"re-index of the collection to bring this file back"
                    ) from e

        _restore_source(metadata_store, new.document_id, doc_info)
        if prior:
            self._carry_over_review(metadata_store, new, prior)
        return new

    @staticmethod
    def _carry_over_review(metadata_store: MetadataStore, prepared: Any, prior: Dict[str, Any]) -> None:
        """Put the earlier human decisions back on a document that was re-added.

        The document row is rebuilt on a swap, which would otherwise reset them:
        a quarantined file would come back servable, an approved one flagged
        again, and a dismissed injection warning would reopen.
        """
        status = prepared.policy_status or "clear"
        flags: Any = ...
        old_status = prior.get("policy_status") or "clear"
        if old_status == "quarantined":
            status, flags = "quarantined", prior.get("policy_flags")
        elif old_status == "approved" and status in ("flagged", "quarantined"):
            status = "approved"
        metadata_store.set_document_governance(
            prepared.document_id,
            sensitivity=prior["sensitivity"] if prior.get("sensitivity") is not None else ...,
            policy_status=status,
            policy_flags=flags,
            injection_review=prior["injection_review"] if prior.get("injection_review") else ...,
            classification=prior["classification"] if prior.get("classification") else ...,
        )
        # Where the source is published is a person's statement, like the
        # review above: a re-read does not change it.
        if prior.get("public_url"):
            metadata_store.set_document_public_url(prepared.document_id, prior["public_url"])

    def _get_documents_to_reindex(
        self,
        metadata_store: MetadataStore,
        documents_dir: Path,
        extensions: list[str] | None = None,
        strict: bool = False,
        allow_stored_fallback: bool = False,
        skip_missing: bool = False,
    ) -> List[Dict[str, Any]]:
        """Get list of documents to reindex from metadata store.

        This includes:
        - Stored copies in documents_dir: uploads, pasted text, links, synced
          files and agent notes, each listed with its own source_type and
          source_path so the re-index can put them back
        - Local references (source_type='local_reference' with source_path)
        - When ``allow_stored_fallback`` is True, sources whose original file
          is missing on disk but whose extracted passages still live in
          metadata.db (re-embedded from stored text instead of failing).
        """
        documents = []
        seen_paths = set()
        seen_doc_ids = set()
        wanted = {e.strip().lower() if e.startswith(".") else f".{e.strip().lower()}"
                  for e in extensions} if extensions else None
        # Files the metadata lists that cannot be read from disk (or rebuilt
        # from stored text when allow_stored_fallback is on).
        missing: List[str] = []

        # Get all documents from metadata store
        # list_documents() returns chunks grouped by document_id, with source info from LEFT JOIN
        try:
            doc_list = metadata_store.list_documents()

            for doc in doc_list:
                doc_id = doc.get("document_id")
                filename = doc.get("filename")

                # list_documents() already joins with documents table, so we have source info
                # If source_type is None, it means there's no document record (orphan chunks)
                source_type = doc.get("source_type") or "upload"
                source_path = doc.get("source_path")

                # Filter by extension if provided
                if wanted is not None:
                    file_ext = Path(filename).suffix.lower()
                    if file_ext not in wanted:
                        continue

                found_path, expected_path = _resolve_document_path(doc, documents_dir)
                if found_path is not None:
                    if str(found_path) not in seen_paths:
                        documents.append({
                            "path": found_path,
                            "document_id": doc_id,
                            "filename": filename,
                            "source_type": source_type,
                            "source_path": source_path,
                        })
                        seen_paths.add(str(found_path))
                        if doc_id:
                            seen_doc_ids.add(doc_id)
                    continue

                if allow_stored_fallback and doc_id and hasattr(metadata_store, "get_chunks_by_document"):
                    try:
                        stored_chunks = metadata_store.get_chunks_by_document(doc_id)
                    except Exception:  # noqa: BLE001
                        stored_chunks = []
                    if stored_chunks:
                        if doc_id not in seen_doc_ids:
                            stored_doc = (
                                metadata_store.get_document_info(doc_id)
                                if hasattr(metadata_store, "get_document_info")
                                else None
                            ) or dict(doc)
                            documents.append({
                                "path": None,
                                "document_id": doc_id,
                                "filename": filename,
                                "source_type": source_type,
                                "source_path": source_path,
                                "stored_fallback": True,
                                "stored_chunks": stored_chunks,
                                "stored_doc": stored_doc,
                            })
                            seen_doc_ids.add(doc_id)
                        continue

                if not skip_missing:
                    missing.append(filename or str(expected_path))

        except Exception as e:
            if strict:
                raise
            logger.warning(f"Failed to get documents from metadata store: {e}")
            # Fallback to scanning documents_dir
            supported_extensions = {
                # Documents
                ".pdf", ".txt", ".docx", ".pptx", ".csv", ".md", ".json", ".jsonl",
                ".tsv", ".xlsx", ".xlsm", ".xls", ".html", ".htm", ".xhtml", ".xht",
                ".rtf", ".odt", ".ods", ".odp", ".epub", ".eml", ".mbox", ".ipynb", ".svg",
                ".rst", ".adoc", ".asciidoc", ".org", ".tex", ".bib", ".log", ".text",
                ".srt", ".vtt",
                # Pascal/Delphi
                ".pas", ".dpr", ".dpk", ".pp", ".inc", ".dfm",
                # Modula-2
                ".mod", ".def", ".mi",
                # Assembly
                ".asm", ".s",
            }
            from services.custom_file_types import registry as custom_types
            supported_extensions |= custom_types.extensions()
            for f in documents_dir.glob("*"):
                if f.is_file() and f.suffix.lower() in supported_extensions:
                    if wanted is not None and f.suffix.lower() not in wanted:
                        continue
                    if str(f) not in seen_paths:
                        documents.append({
                            "path": f,
                            "document_id": None,
                            "filename": f.name,
                            "source_type": "upload",
                            "source_path": None
                        })
                        seen_paths.add(str(f))

        if missing:
            shown = ", ".join(missing[:5]) + (f", and {len(missing) - 5} more" if len(missing) > 5 else "")
            if allow_stored_fallback:
                raise RuntimeError(
                    f"Re-index stopped before changing anything: {len(missing)} source file(s) "
                    f"are not on disk and have no saved text to rebuild from ({shown}). "
                    f"Re-upload them or re-index skipping unavailable sources."
                )
            raise RuntimeError(
                f"Re-index stopped before changing anything: {len(missing)} source file(s) "
                f"could not be found on disk ({shown}). Re-index from saved text to keep them, "
                f"or re-upload the original files."
            )

        logger.info(f"Found {len(documents)} documents to reindex")
        return documents

    async def start_reindex(
        self,
        documents_dir: Path,
        embedding_model: str,
        chunk_size: int,
        chunk_overlap: int,
        embedding_dim: int = 384,
    ) -> int:
        """Start a re-indexing job.

        Args:
            documents_dir: Directory containing documents to index
            embedding_model: Embedding model to use
            chunk_size: Chunk size for text splitting
            chunk_overlap: Overlap between chunks
            embedding_dim: Embedding dimensions

        Returns:
            Job ID for tracking progress

        Raises:
            RuntimeError: If a re-indexing job is already running
        """
        # Check if already running
        active_job = app_db.get_active_reindex_job()
        if active_job:
            raise RuntimeError(
                f"Re-indexing job {active_job['id']} is already running"
            )

        # Create job record
        config_snapshot = {
            "embedding_model": embedding_model,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
        }

        job_id = app_db.create_reindex_job(config_snapshot)

        self._spawn(
            self._run_reindex,
            job_id=job_id,
            documents_dir=documents_dir,
            embedding_model=embedding_model,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            embedding_dim=embedding_dim,
        )

        return job_id

    def _run_reindex(
        self,
        job_id: int,
        documents_dir: Path,
        embedding_model: str,
        chunk_size: int,
        chunk_overlap: int,
        embedding_dim: int,
    ):
        """Run the re-indexing process in background.

        Args:
            job_id: Job ID for tracking
            documents_dir: Directory with documents
            embedding_model: Model name
            chunk_size: Characters per chunk
            chunk_overlap: Overlap size
            embedding_dim: Embedding dimensions
        """
        try:
            self.is_running = True
            self.current_job_id = job_id

            # Update job status
            app_db.update_reindex_job(job_id, status="running")

            # Initialize services with new config
            # Route through the shared factory so a reindex re-embeds with the
            # SAME provider queries use (a hardcoded local EmbeddingService here
            # silently produced mismatched vectors under EMBEDDING_PROVIDER=ollama).
            embedding_service = create_embedding_service(collection_model=embedding_model)
            text_chunker = TextChunker(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap
            )
            document_extractor = DocumentExtractor(
                enable_ocr=settings.enable_ocr,
                ocr_max_pages=settings.ocr_max_pages,
                ocr_max_file_mb=settings.ocr_max_file_mb,
                vision_ocr_provider=settings.vision_ocr_provider,
                vision_ocr_model=settings.vision_ocr_model,
                vision_ocr_api_key=settings.vision_ocr_api_key,
                ollama_base_url=settings.ollama_base_url,
            )

            # Create new vector store
            indexes_dir = documents_dir.parent / "indexes"
            vector_store = VectorStore(
                index_dir=indexes_dir,
                embedding_dim=embedding_service.embedding_dim,
                # A model change is exactly when the dimension moves; the old
                # index is cleared below anyway.
                discard_mismatched_index=True,
            )
            vector_store.embedding_info = describe_embedding(embedding_service)

            from services import data_controls

            indexer = DocumentIndexer(
                vector_store=vector_store,
                embedding_service=data_controls.guard_embedding(embedding_service, collection_id),
                document_extractor=document_extractor,
                text_chunker=text_chunker,
            )
            indexer.collection_id = collection_id

            # Get list of documents from metadata store (includes local references)
            document_list = self._get_documents_to_reindex(
                vector_store.metadata_store,
                documents_dir
            )

            total_docs = len(document_list)
            app_db.update_reindex_job(job_id, total_documents=total_docs)

            if total_docs == 0:
                app_db.update_reindex_job(
                    job_id,
                    status="completed",
                    processed_documents=0
                )
                return

            # Clear existing index AFTER getting the document list
            logger.info(f"Clearing existing index for re-indexing job {job_id}")
            self._set_live(job_id, "clearing", "Clearing the old index")
            # Owners' "replaced by" calls live in the table clear_index empties;
            # document ids are content hashes, so they can be put back below.
            supersede_marks = _safe_supersede_marks(vector_store.metadata_store)
            vector_store.clear_index()

            failures = self._reindex_documents(job_id, indexer, vector_store, document_list)

            _safe_restore_supersede_marks(vector_store.metadata_store, supersede_marks)

            # Save the index to disk
            logger.info("Saving re-indexed data to disk...")
            self._set_live(job_id, "saving", "Saving the new index")
            vector_store.save()

            # Trigger reload callback to refresh the main indexer
            if self.reload_callback:
                try:
                    self.reload_callback()
                    logger.info("Main indexer reloaded successfully")
                except Exception as e:
                    logger.error(f"Failed to reload main indexer: {e}")

            self._finish_reindex(job_id, total_docs, failures)
            logger.info(f"Re-indexing job {job_id} finished")

        except Exception as e:
            logger.error(f"Re-indexing job {job_id} failed: {e}")
            app_db.update_reindex_job(
                job_id,
                status="failed",
                error=str(e)
            )

        finally:
            self.is_running = False
            self.current_job_id = None
            self._live.pop(job_id, None)

    def get_job_status(self, job_id: int) -> Optional[dict]:
        """Get status of a re-indexing job.

        Args:
            job_id: Job ID

        Returns:
            Job details with progress information
        """
        return app_db.get_reindex_job(job_id)

# Global instance
reindex_service = ReindexService()
