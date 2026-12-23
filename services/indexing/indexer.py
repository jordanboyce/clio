"""Document indexing orchestration service."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, Callable
import logging
import threading
import time
from services.clock import utcnow

from config import DEFAULT_SEMANTIC_WEIGHT, settings
from models.schemas import (
    ChunkMetadata,
    DocumentMetadata,
    AIOptions,
    AIUsage,
    AIUsageDetail,
    SearchMode,
)
from services.document_extractor import DocumentExtractor, is_pra_document
from services.chunker import TextChunker
from services.embedder import (
    EmbeddingDimensionMismatch, EmbeddingService, EmbeddingUnavailable, ensure_embedding_ready,
)
from services.vector_store import VectorStore
from services import audit, content_policy, figure_extractor, figures, stage_timing
from services.prompt_injection_detector import mark_passage as _mark_passage
from services.content_policy import BlockedContentError, ContentRejectedError
from services.governance import content_hash_of
from services.upload_failures import NothingToIndex
from services.supersede import BACKFILL_MARGIN
from services.indexing import embedding_text

logger = logging.getLogger(__name__)

# How long to wait after a failed attempt to add missing vectors.
VECTOR_FILL_RETRY_SECONDS = 60.0

# Type alias for progress callback
# Signature: (phase: str, progress: int, detail: str, chunks_done: int, chunks_total: int)
ProgressCallback = Callable[[str, int, Optional[str], int, int], None]


@dataclass
class PreparedDocument:
    """Extraction/chunking output held in memory until a bulk embed+persist flush.

    Produced by DocumentIndexer.prepare_document, consumed (possibly many files
    at a time) by DocumentIndexer.index_prepared_documents.
    """

    document_id: str
    filename: str
    chunks: List[ChunkMetadata]
    total_pages: int
    source_format: str
    extraction_method: str
    injection_warnings: Optional[dict] = None
    # v3.3 governance: decided at prepare time so the batch persist is a
    # pure write and a rejected file never reaches the embedder.
    uploaded_by: Optional[str] = None
    content_hash: Optional[str] = None
    sensitivity: Optional[str] = None
    policy_status: str = "clear"
    policy_flags: Optional[dict] = None
    # v3.4: bytes of the source file, for the per-collection storage cap.
    file_size: Optional[int] = None
    # v3.9: pictures pulled out of the file, written beside it on persist.
    figures: List[figure_extractor.ExtractedFigure] = field(default_factory=list)
    # v4.0: optional page texts & path for deterministic citation_spans + PDF bboxes.
    page_texts: Optional[dict] = None
    document_path: Optional[Path] = None


class ChunkBatcher:
    """Accumulates items until their combined chunk count reaches a threshold.

    Flush boundaries are document-aligned: a document's chunks are never split
    across flushes, so a batch may exceed the threshold by up to one document.
    """

    def __init__(self, flush_chunks: int):
        self.flush_chunks = max(1, int(flush_chunks))
        self._pending: List[Any] = []
        self._chunk_count = 0

    def __len__(self) -> int:
        return len(self._pending)

    @property
    def chunk_count(self) -> int:
        return self._chunk_count

    def add(self, item: Any, num_chunks: int) -> Optional[List[Any]]:
        """Add an item; returns the accumulated batch once it is due to flush."""
        self._pending.append(item)
        self._chunk_count += num_chunks
        if self._chunk_count >= self.flush_chunks:
            return self.drain()
        return None

    def drain(self) -> List[Any]:
        """Return and clear whatever is pending (possibly empty)."""
        batch = self._pending
        self._pending = []
        self._chunk_count = 0
        return batch


def policy_decision(page_results: dict, page_texts: dict, *,
                    filename: str) -> tuple[str, Optional[dict], Optional[str]]:
    """The content-policy decision for one document's per-page scan, with the
    optional model review: ``(policy_status, policy_flags, suggested_sensitivity)``.
    Shared by ingest and by bundle import, which re-scans what it is handed."""
    if not content_policy.scanning_enabled():
        return "clear", None, None
    llm = content_policy.llm_review(page_texts, filename) if settings.content_policy_llm_review else None
    return content_policy.decide(page_results or {}, llm=llm)


def record_policy_decision(status: str, flags: Optional[dict], *, filename: str, document_id: str,
                           collection_id: str | None, actor: str | None) -> None:
    """Write a non-clear policy decision to the audit trail."""
    if status == "clear":
        return
    audit.record(
        f"document.{status}", actor=actor, collection_id=collection_id,
        document_id=document_id,
        detail={
            "filename": filename,
            "categories": (flags or {}).get("categories"),
            "max_score": (flags or {}).get("max_score"),
            "critical": (flags or {}).get("critical"),
            "llm": ((flags or {}).get("llm") or {}).get("categories"),
        },
    )


def _without_outside_help(method):
    """Run an indexing step so that, for a collection holding local-only data,
    nothing it does calls a service outside this network: no vision model for
    scanned pages or figures, no model review of the content
    (services/data_controls.py). Embedding is kept in by the embedding service
    the collection's indexer is given."""
    import functools
    import inspect

    signature = inspect.signature(method)

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        from services import data_controls

        given = signature.bind_partial(self, *args, **kwargs).arguments
        with data_controls.local_processing(given.get("collection_id") or self.collection_id):
            return method(self, *args, **kwargs)

    return wrapper


def delete_pra_models(index_dir: Path, document_ids: List[str]) -> None:
    """Remove the stored PRA model (services/pra/store.py) of each document that has one."""
    from services.pra import store as pra_store

    for document_id in document_ids:
        try:
            pra_store.delete_model(index_dir, document_id)
        except ValueError:
            pass  # not a document id the store could have written


def pra_source_format(model) -> str:
    """The documents row's source_format for a PRA model: 'pra-mef', 'pra-mard', or 'pra-openpra'."""
    return {
        "open-psa-mef": "pra-mef",
        "saphire-mard": "pra-mard",
        "openpra-json": "pra-openpra",
    }.get(model.source_format, "pra")


class DocumentIndexer:
    """Orchestrates the document indexing pipeline."""

    def __init__(
        self,
        vector_store: VectorStore,
        embedding_service: EmbeddingService,
        document_extractor: DocumentExtractor,
        text_chunker: TextChunker,
        figures_dir: Optional[Path] = None,
    ):
        """
        Initialize the document indexer.

        Args:
            vector_store: Vector store instance
            embedding_service: Embedding service instance
            document_extractor: Document extractor instance (supports PDF, TXT, DOCX, CSV)
            text_chunker: Text chunker instance
            figures_dir: Where extracted figures are stored; defaults to the
                collection's ``figures/`` folder beside its indexes
        """
        self.vector_store = vector_store
        self.embedding_service = embedding_service
        self.document_extractor = document_extractor
        self.text_chunker = text_chunker
        self.figures_dir = figures_dir or figures.figures_root(vector_store.metadata_store)
        # Set by whoever builds an indexer for a collection. Callers that pass
        # no collection_id to an indexing method fall back to it.
        self.collection_id: Optional[str] = None
        self._fill_lock = threading.Lock()
        self._fill_running = False
        self._fill_not_before = 0.0
        self._recipe: Optional[int] = None

    # ── The indexing recipe (B2) ──────────────────────────────────────

    @property
    def index_recipe(self) -> int:
        """How this collection's chunks are cut and embedded
        (services/indexing/embedding_text.py). Read once from the index's own
        record; a collection indexed before recipes existed stays on recipe 1
        until it is re-indexed from empty."""
        if self._recipe is None:
            try:
                # Stored chunks, not vectors: a collection whose vectors were
                # just cleared for a rebuild is not a new collection.
                empty = int(self.vector_store.metadata_store.get_total_chunks()) == 0
            except Exception:  # noqa: BLE001 - a store that cannot say: treat as not empty
                empty = False
            self._recipe = embedding_text.read_recipe(self.vector_store.metadata_store, empty=empty)
        return self._recipe

    def _chunker(self):
        """The chunker for this collection's recipe."""
        chunker = self.text_chunker
        want = self.index_recipe >= embedding_text.HEADED
        if isinstance(chunker, TextChunker) and getattr(chunker, "continuous", False) != want:
            chunker = TextChunker(chunker.chunk_size, chunker.chunk_overlap, continuous=want)
        return chunker

    def _texts_to_embed(self, chunks) -> List[str]:
        return embedding_text.texts_for_embedding(chunks, recipe=self.index_recipe)

    def _rerank_text_getter(self):
        """What the cross-encoder reads for a result: None (the passage, the
        reranker's default) under recipe 1, the embedded text under recipe 2."""
        if self.index_recipe < embedding_text.HEADED:
            return None

        def text(result) -> str:
            return embedding_text.texts_for_embedding(
                [{"text": result.text_snippet, "filename": result.filename}], recipe=self.index_recipe)[0]
        return text

    # ── Working without an embedding model ────────────────────────────

    def _embed(self, texts: List[str], progress_callback=None):
        """Vectors for texts, or None when no embedding model can be reached.

        A locked-down network may never reach a model hub or provider. That
        must not stop anyone adding sources: the chunks are stored and searched
        by keyword, and get their vectors once a model is there. A model that
        does not fit the index is a different thing, and still refuses, because
        the fix is a re-index and not waiting.
        """
        try:
            vectors = self.embedding_service.embed_texts(texts, progress_callback=progress_callback)
        except EmbeddingDimensionMismatch:
            raise
        except EmbeddingUnavailable as e:
            logger.warning(f"No embedding model available; indexing for keyword search only: {e}")
            return None
        self._catch_up_vectors()
        return vectors

    def _catch_up_vectors(self) -> None:
        """Embeddings work: start giving keyword-only chunks their vectors."""
        if not self.vector_store.vectors_pending:
            return
        with self._fill_lock:
            if self._fill_running or time.monotonic() < self._fill_not_before:
                return
            self._fill_running = True
        threading.Thread(target=self._run_vector_fill, name="vector-fill", daemon=True).start()

    def _run_vector_fill(self) -> None:
        try:
            filled = self.fill_missing_vectors()
            logger.info(f"Added vectors to {filled} chunks indexed without an embedding model")
        except Exception as e:  # noqa: BLE001 - keyword search keeps working; tried again later
            logger.warning(f"Could not add the missing vectors yet: {e}")
            self._fill_not_before = time.monotonic() + VECTOR_FILL_RETRY_SECONDS
        finally:
            with self._fill_lock:
                self._fill_running = False

    def fill_missing_vectors(self, batch_size: int = 128) -> int:
        """Embed every chunk that has no vector yet, from its stored text.

        Holds no lock while embedding, so searches and uploads carry on.
        Returns the number of chunks that got a vector.
        """
        store = self.vector_store
        missing = store.chunks_without_vectors()
        filled = 0
        for start in range(0, len(missing), batch_size):
            rows = store.metadata_store.get_chunks_by_rowids(missing[start:start + batch_size])
            row_ids = list(rows)
            if row_ids:
                store.add_vectors(row_ids, self.embedding_service.embed_texts(
                    self._texts_to_embed([rows[r] for r in row_ids])))
                filled += len(row_ids)
        if filled:
            store.save()
        # Anything uploaded keyword-only meanwhile stays pending for next time.
        store.vectors_pending = bool(store.chunks_without_vectors())
        return filled

    def index_document(
        self,
        document_path: Path,
        filename: str,
        collection_id: str | None = None,
        uploaded_by: str | None = None,
    ) -> DocumentMetadata:
        """
        Index a single document (PDF, TXT, DOCX, CSV, MD, or JSON).

        Args:
            document_path: Path to the document file
            filename: Original filename
            collection_id: Collection being indexed into
            uploaded_by: Verified identity adding the document (attribution)

        Returns:
            DocumentMetadata object
        """
        return self.index_document_with_progress(
            document_path, filename,
            progress_callback=None,
            collection_id=collection_id,
            uploaded_by=uploaded_by,
        )

    # ── Governance helpers ────────────────────────────────────────────

    @staticmethod
    def _file_size(document_path: Path) -> Optional[int]:
        """Bytes on disk, or None when the path cannot be stat'ed."""
        try:
            return document_path.stat().st_size
        except OSError:
            return None

    def _extract_figures(self, document_path: Path, source_format: str,
                         page_texts: dict, filename: str) -> List[figure_extractor.ExtractedFigure]:
        """The pictures embedded in the file, described when vision OCR is on.

        Never fails the document: a file whose pictures cannot be read still
        indexes its text.
        """
        if not settings.extract_figures or not figure_extractor.supports_figures(source_format):
            return []
        found = self._figures_in(document_path, source_format, page_texts, filename)
        if not found:
            return []
        engine = None
        get_engine = getattr(self.document_extractor, "_get_vision_ocr_engine", None)
        if callable(get_engine):
            try:
                engine = get_engine()
            except Exception as e:
                logger.warning(f"Vision engine unavailable for figure descriptions: {e}")
        if engine is not None and hasattr(engine, "describe_image_bytes"):
            described = figures.describe_figures(found, engine, filename)
            logger.info(f"Described {described}/{len(found)} figure(s) in {filename}")
        return found

    @staticmethod
    def _figures_in(document_path: Path, source_format: str, page_texts: dict,
                    filename: str) -> List[figure_extractor.ExtractedFigure]:
        """The figures, read in a parse helper (services/extract_sandbox.py).

        A file whose pictures hang the reader or take all the memory loses its
        figures, said in the log, and keeps its text.
        """
        from services import extract_sandbox
        from services.link_fetcher import link_indexing_available

        fetch_remote = link_indexing_available()
        try:
            return extract_sandbox.run(
                "figures", document_path,
                lambda: figure_extractor.extract_figures(document_path, source_format, page_texts,
                                                         fetch_remote=fetch_remote),
                args={"source_format": source_format, "fetch_remote": fetch_remote,
                      "page_texts": {str(k): v for k, v in (page_texts or {}).items()}},
            )
        except Exception as e:  # noqa: BLE001 - figures never fail a document
            logger.warning(f"Figures in {filename} were not kept: {e}")
            return []

    def _admit(self, document_path: Path, filename: str, collection_id: str | None,
               uploaded_by: str | None) -> tuple[str, str]:
        """Hash the file and refuse it if the hash is blocklisted.

        Returns (content_hash, document_id). The document id has always been
        the first 16 hex chars of the sha256; the full hash is what the
        blocklist keys on.
        """
        content_hash = content_hash_of(document_path)
        document_id = content_hash[:16]
        if content_policy.is_hash_blocked(content_hash):
            audit.record("document.blocked", actor=uploaded_by, collection_id=collection_id,
                         document_id=document_id, target=content_hash,
                         detail={"filename": filename})
            raise BlockedContentError(
                f"{filename} matches a file an administrator removed and blocked; it cannot be re-added."
            )
        return content_hash, document_id

    def _apply_policy(
        self,
        page_results: dict,
        page_texts: dict,
        *,
        filename: str,
        document_id: str,
        collection_id: str | None,
        uploaded_by: str | None,
    ) -> tuple[str, Optional[dict], Optional[str]]:
        """Fold the per-page scan into the document's policy decision.

        Records the outcome in the audit trail and raises
        ContentRejectedError under CONTENT_POLICY_ACTION=reject so the file
        never reaches the embedder or the metadata store.
        """
        status, flags, suggested = policy_decision(page_results, page_texts, filename=filename)
        if suggested:
            # The scan's suggestion is a floor the collection already stands
            # on: a key found in a file of a restricted collection must not
            # come back labelled merely "confidential" and so lower the
            # collection's own label in every listing. Only the automatic
            # suggestion is raised — a person's override keeps winning
            # (governance.effective_sensitivity), and None stays None.
            try:
                from services.app_database import app_db
                from services.governance import SENSITIVITY_LEVELS, collection_sensitivity

                row = app_db.get_collection(collection_id) if collection_id else None
                base = collection_sensitivity(row)
                if suggested in SENSITIVITY_LEVELS and base in SENSITIVITY_LEVELS \
                        and SENSITIVITY_LEVELS.index(base) > SENSITIVITY_LEVELS.index(suggested):
                    suggested = base
            except Exception as e:  # noqa: BLE001 - a label is advisory; never fail the ingest
                logger.warning(f"Could not floor the scan's label to the collection's: {e}")
        record_policy_decision(status, flags, filename=filename, document_id=document_id,
                               collection_id=collection_id, actor=uploaded_by)
        if status == "rejected":
            cats = ", ".join(sorted((flags or {}).get("categories") or {})) or "policy"
            raise ContentRejectedError(
                f"{filename} was refused by the content policy ({cats}). "
                f"Contact an administrator if you believe this is a mistake."
            )
        return status, flags, suggested

    @_without_outside_help
    def index_document_with_progress(
        self,
        document_path: Path,
        filename: str,
        progress_callback: Optional[ProgressCallback] = None,
        collection_id: str | None = None,
        uploaded_by: str | None = None,
    ) -> DocumentMetadata:
        """
        Index a single document with granular progress reporting (v4.0).

        Args:
            document_path: Path to the document file
            filename: Original filename
            progress_callback: Optional callback for progress updates
                Signature: (phase, progress, detail, chunks_done, chunks_total)
            uploaded_by: Verified identity adding the document (attribution)

        Returns:
            DocumentMetadata object
        """
        logger.info(f"Indexing document: {filename}")

        def report(phase: str, progress: int, detail: str = None,
                   chunks_done: int = 0, chunks_total: int = 0):
            """Helper to safely call progress callback."""
            if progress_callback:
                try:
                    progress_callback(phase, progress, detail, chunks_done, chunks_total)
                except Exception as e:
                    logger.warning(f"Progress callback error: {e}")

        # Hash the content (document id + blocklist key); refuse blocked files.
        content_hash, document_id = self._admit(document_path, filename, collection_id, uploaded_by)

        # Determine source format from file extension
        source_format = document_path.suffix.lower().lstrip(".")

        # A PRA model (MEF, MAR-D, or a zip of either) gets both text and tables.
        # Checked before code: a MAR-D .sql or an MEF .xml is not code.
        if is_pra_document(document_path):
            return self._index_pra_document(
                document_path, filename, document_id,
                progress_callback=progress_callback,
                collection_id=collection_id,
                uploaded_by=uploaded_by, content_hash=content_hash,
            )

        # Handle CSV/XLSX with row-level + structured indexing.
        # Both formats are normalized to the same "sheet of rows" shape and get
        # both a semantic row index (for free-text search) and a typed SQL
        # table (for aggregation / numeric queries).
        if source_format in ("csv", "tsv", "xlsx", "xlsm", "xls") and settings.csv_row_level_indexing:
            return self._index_tabular_document(
                document_path, filename, document_id, source_format=source_format,
                progress_callback=progress_callback,
                collection_id=collection_id,
                uploaded_by=uploaded_by, content_hash=content_hash,
            )

        # Handle code files with symbol-aware chunking
        if self.document_extractor.is_code_file(document_path):
            return self._index_code_file(
                document_path, filename, document_id, source_format,
                progress_callback=progress_callback,
                collection_id=collection_id,
                uploaded_by=uploaded_by, content_hash=content_hash,
            )

        # Phase 1: Extract text from document
        report("extracting", 0, f"Extracting text from {filename}")
        logger.debug(f"Extracting text from {filename}")
        extraction_result = self.document_extractor.extract_text(document_path)

        page_texts = extraction_result.page_texts
        extraction_method = extraction_result.method
        injection_warnings = {
            str(page): scan.to_dict()  # JSON keys; DocumentMetadata requires str
            for page, scan in extraction_result.injection_warnings.items()
            if scan.is_flagged
        } or None

        num_pages = len(page_texts)
        report("extracting", 100, f"Extracted {num_pages} pages")

        if num_pages == 0:
            logger.warning(f"No pages extracted from {filename}")
            raise NothingToIndex(f"Could not extract any pages from {filename}")

        # Content policy: decide before spending embedding time.
        policy_status, policy_flags, suggested_sensitivity = self._apply_policy(
            extraction_result.policy_warnings, page_texts,
            filename=filename, document_id=document_id,
            collection_id=collection_id, uploaded_by=uploaded_by,
        )

        # Phase 2: Chunk the text with format metadata
        report("chunking", 0, f"Chunking {num_pages} pages")
        logger.debug(f"Chunking text from {filename}")
        chunks = self._chunker().chunk_document(
            page_texts=page_texts,
            document_id=document_id,
            filename=filename,
            source_format=source_format,
            extraction_method=extraction_method,
        )

        if len(chunks) == 0:
            logger.warning(f"No chunks created from {filename}")
            raise NothingToIndex(f"Could not create any chunks from {filename}")

        # Figures: the pictures on each page, and (with vision OCR) a chunk
        # describing each so a chart is findable by what it shows.
        doc_figures = self._extract_figures(document_path, source_format, page_texts, filename)
        chunks.extend(figures.description_chunks(document_id, filename, source_format, doc_figures))

        num_chunks = len(chunks)
        report("chunking", 100, f"Created {num_chunks} chunks", 0, num_chunks)

        # Phase 3: Generate embeddings (with progress for large files)
        report("embedding", 0, f"Generating embeddings for {num_chunks} chunks", 0, num_chunks)
        logger.debug(f"Generating embeddings for {num_chunks} chunks")

        chunk_texts = self._texts_to_embed(chunks)

        # The embedding service batches internally; we just relay progress.
        def _embed_progress(done: int, total: int):
            report("embedding", min(100, int(done / total * 100)),
                   f"Embedded {done}/{total} chunks", done, total)

        embeddings = self._embed(
            chunk_texts,
            progress_callback=_embed_progress if progress_callback else None,
        )
        report("embedding", 100,
               f"Embedded {num_chunks} chunks" if embeddings is not None
               else "No embedding model available: indexing for keyword search",
               num_chunks, num_chunks)

        # Phase 4: Add to vector store
        report("saving", 0, f"Saving {num_chunks} chunks to index")
        logger.debug(f"Adding {num_chunks} chunks to vector store")
        self.vector_store.add_chunks(chunks, embeddings)

        # Add document record to metadata store
        indexed_at = utcnow().isoformat()
        self.vector_store.metadata_store.add_document(
            document_id=document_id,
            filename=filename,
            num_pages=num_pages,
            num_chunks=num_chunks,
            upload_timestamp=indexed_at,
            source_format=source_format,
            extraction_method=extraction_method,
            embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size,
            chunk_overlap=self.text_chunker.chunk_overlap,
            injection_warnings=injection_warnings,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested_sensitivity,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )
        figures.store_figures(self.vector_store.metadata_store, self.figures_dir, document_id, doc_figures)
        self._persist_traceability(
            document_id=document_id,
            filename=filename,
            chunks=chunks,
            page_texts=page_texts,
            document_path=document_path,
            source_format=source_format,
            content_hash=content_hash,
            uploaded_by=uploaded_by,
            indexed_at=indexed_at,
        )
        report("saving", 100, f"Saved {num_chunks} chunks")

        # Create metadata with v3.0 fields
        metadata = DocumentMetadata(
            document_id=document_id,
            filename=filename,
            total_pages=num_pages,
            total_chunks=num_chunks,
            indexed_at=indexed_at,
            source_format=source_format,
            extraction_method=extraction_method,
            embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size,
            chunk_overlap=self.text_chunker.chunk_overlap,
            injection_warnings=injection_warnings,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested_sensitivity,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )

        logger.info(
            f"Successfully indexed {filename}: {num_pages} pages, {num_chunks} chunks "
            f"(format={source_format}, method={extraction_method}, policy={policy_status})"
        )
        return metadata

    @_without_outside_help
    def prepare_document(
        self,
        document_path: Path,
        filename: str,
        collection_id: str | None = None,
        uploaded_by: str | None = None,
    ) -> Optional[PreparedDocument]:
        """
        Extract and chunk a document without embedding or persisting anything.

        This is the front half of the bulk ingest pipeline: callers accumulate
        the returned PreparedDocuments and hand them to
        index_prepared_documents in batches, so embedding batches actually
        fill and SQLite/BM25 commits amortize across many files.

        Returns None when the file must go through the single-file path
        instead (tabular CSV/XLSX documents, which skip the chunk/embed
        pipeline entirely). Raises on extraction/chunking failure, matching
        index_document_with_progress.
        """
        source_format = document_path.suffix.lower().lstrip(".")

        # Tabular documents are indexed structured-only; there is nothing to
        # batch, so the caller should fall back to the single-file path.
        if source_format in ("csv", "tsv", "xlsx", "xlsm", "xls") and settings.csv_row_level_indexing:
            return None
        # PRA models write tables and a model file beside their chunks: the
        # single-file path does all three together.
        if is_pra_document(document_path):
            return None

        content_hash, document_id = self._admit(document_path, filename, collection_id, uploaded_by)

        if self.document_extractor.is_code_file(document_path):
            code_chunks = self.document_extractor.extract_code_chunks(document_path, document_id)
            if not code_chunks:
                logger.warning(f"No chunks extracted from code file {filename}")
                raise NothingToIndex(f"Could not extract any chunks from {filename}")
            chunks = self._code_chunks_to_metadata(code_chunks, source_format)
            policy_status, policy_flags, suggested = self._scan_code_policy(
                chunks, filename=filename, document_id=document_id,
                collection_id=collection_id, uploaded_by=uploaded_by,
            )
            return PreparedDocument(
                document_id=document_id,
                filename=filename,
                chunks=chunks,
                total_pages=len(chunks),  # for code, "pages" = symbol chunks
                source_format=source_format,
                extraction_method="text",
                uploaded_by=uploaded_by,
                content_hash=content_hash,
                sensitivity=suggested,
                policy_status=policy_status,
                policy_flags=policy_flags,
                file_size=self._file_size(document_path),
            )

        extraction_result = self.document_extractor.extract_text(document_path)
        page_texts = extraction_result.page_texts
        injection_warnings = {
            str(page): scan.to_dict()  # JSON keys; DocumentMetadata requires str
            for page, scan in extraction_result.injection_warnings.items()
            if scan.is_flagged
        } or None

        if len(page_texts) == 0:
            logger.warning(f"No pages extracted from {filename}")
            raise NothingToIndex(f"Could not extract any pages from {filename}")

        chunks = self._chunker().chunk_document(
            page_texts=page_texts,
            document_id=document_id,
            filename=filename,
            source_format=source_format,
            extraction_method=extraction_result.method,
        )
        if len(chunks) == 0:
            logger.warning(f"No chunks created from {filename}")
            raise NothingToIndex(f"Could not create any chunks from {filename}")

        doc_figures = self._extract_figures(document_path, source_format, page_texts, filename)
        chunks.extend(figures.description_chunks(document_id, filename, source_format, doc_figures))

        policy_status, policy_flags, suggested = self._apply_policy(
            extraction_result.policy_warnings, page_texts,
            filename=filename, document_id=document_id,
            collection_id=collection_id, uploaded_by=uploaded_by,
        )

        return PreparedDocument(
            document_id=document_id,
            filename=filename,
            chunks=chunks,
            total_pages=len(page_texts),
            source_format=source_format,
            extraction_method=extraction_result.method,
            injection_warnings=injection_warnings,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
            figures=doc_figures,
            page_texts=page_texts,
            document_path=document_path,
        )

    def _persist_traceability(
        self,
        *,
        document_id: str,
        filename: str,
        chunks: List[ChunkMetadata],
        page_texts: Optional[dict] = None,
        document_path: Optional[Path] = None,
        source_format: Optional[str] = None,
        content_hash: Optional[str] = None,
        uploaded_by: Optional[str] = None,
        indexed_at: Optional[str] = None,
    ) -> None:
        """Persist v4.0 ``document_revisions`` and deterministic ``citation_spans`` (including PDF bboxes)."""
        try:
            import hashlib
            from services.adapters import adapter_registry
            from services.span_builder import build_citation_spans

            meta_store = self.vector_store.metadata_store
            doc_info = meta_store.get_document_info(document_id) or {}
            doc_sha = (
                content_hash
                or doc_info.get("content_hash")
                or hashlib.sha256(f"{document_id}:{filename}".encode("utf-8")).hexdigest()
            )
            sample_text = ""
            if page_texts:
                first_key = next(iter(page_texts))
                sample_text = str(page_texts.get(first_key) or "")[:1500]
            elif chunks:
                sample_text = str(chunks[0].text or "")[:1500]
            doc_type = (
                "pra_model"
                if (source_format or "").startswith("pra")
                else adapter_registry.infer_doc_type(filename, sample_text)
            )
            meta_store.traceability.upsert_document_revision(
                document_id=document_id,
                filename=filename,
                content_sha256=doc_sha,
                doc_type=doc_type,
                is_active=not bool(doc_info.get("superseded_by")),
                classification=doc_info.get("classification"),
                ingested_by=uploaded_by,
                ingested_at=indexed_at,
            )
            if chunks:
                spans = build_citation_spans(
                    document_id=document_id,
                    doc_sha256=doc_sha,
                    chunks=chunks,
                    page_texts=page_texts,
                    pdf_path=document_path,
                    source_format=source_format,
                )
                meta_store.traceability.upsert_citation_spans(spans)
                # Refresh BM25 v4 weighted section/identifier columns using carried section_paths
                bm25_entries = [
                    (sp["chunk_id"], sp["excerpt_text"], sp.get("section_path"), sp.get("extracted_tags"))
                    for sp in spans
                ]
                self.vector_store.bm25_index.add_documents_batch(bm25_entries)
        except Exception as exc:  # pragma: no cover - traceability enrichment must never break ingest
            logger.warning("Traceability metadata skipped for %s: %s", filename, exc)

    def index_prepared_documents(
        self,
        prepared: List[PreparedDocument],
        progress_callback: Optional[Callable[[int, int], None]] = None,
        embeddings: Optional[Any] = None,
    ) -> List[DocumentMetadata]:
        """
        Embed and persist a batch of prepared documents in one pass.

        All chunks across the batch are embedded together (the embedding
        service still batches internally at EMBED_BATCH_SIZE and holds its
        encode lock only per internal batch), then chunk rows, BM25 entries,
        FAISS vectors, and document rows each land as a single batched write
        instead of one round-trip per file.

        Args:
            prepared: PreparedDocuments from prepare_document
            progress_callback: Optional (chunks_done, chunks_total) callback
                covering the whole batch
            embeddings: Vectors the caller already computed for every chunk of
                `prepared`, in order. A caller that replaces an existing
                document embeds first and only then removes the old one, so a
                failing model never leaves the document missing.

        Returns:
            One DocumentMetadata per prepared document, in input order
        """
        if not prepared:
            return []

        all_chunks = [chunk for p in prepared for chunk in p.chunks]
        logger.info(
            f"Bulk-indexing {len(prepared)} prepared documents "
            f"({len(all_chunks)} chunks)"
        )

        if embeddings is None:
            embeddings = self._embed(
                self._texts_to_embed(all_chunks),
                progress_callback=progress_callback,
            )
        elif len(embeddings) != len(all_chunks):
            raise ValueError("Precomputed embeddings do not match the chunks")
        self.vector_store.add_chunks(all_chunks, embeddings)

        indexed_at = utcnow().isoformat()
        self.vector_store.metadata_store.add_documents([
            {
                "document_id": p.document_id,
                "filename": p.filename,
                "num_pages": p.total_pages,
                "num_chunks": len(p.chunks),
                "upload_timestamp": indexed_at,
                "source_format": p.source_format,
                "extraction_method": p.extraction_method,
                "embedding_model": self.embedding_service.model_name,
                "chunk_size": self.text_chunker.chunk_size,
                "chunk_overlap": self.text_chunker.chunk_overlap,
                "injection_warnings": p.injection_warnings,
                "uploaded_by": p.uploaded_by,
                "content_hash": p.content_hash,
                "sensitivity": p.sensitivity,
                "policy_status": p.policy_status,
                "policy_flags": p.policy_flags,
                "file_size": p.file_size,
            }
            for p in prepared
        ])
        for p in prepared:
            figures.store_figures(self.vector_store.metadata_store, self.figures_dir, p.document_id, p.figures)
            self._persist_traceability(
                document_id=p.document_id,
                filename=p.filename,
                chunks=p.chunks,
                page_texts=p.page_texts,
                document_path=p.document_path,
                source_format=p.source_format,
                content_hash=p.content_hash,
                uploaded_by=p.uploaded_by,
                indexed_at=indexed_at,
            )

        return [
            DocumentMetadata(
                document_id=p.document_id,
                filename=p.filename,
                total_pages=p.total_pages,
                total_chunks=len(p.chunks),
                indexed_at=indexed_at,
                source_format=p.source_format,
                extraction_method=p.extraction_method,
                embedding_model=self.embedding_service.model_name,
                chunk_size=self.text_chunker.chunk_size,
                chunk_overlap=self.text_chunker.chunk_overlap,
                injection_warnings=p.injection_warnings,
                uploaded_by=p.uploaded_by,
                content_hash=p.content_hash,
                sensitivity=p.sensitivity,
                policy_status=p.policy_status,
                policy_flags=p.policy_flags,
                file_size=p.file_size,
            )
            for p in prepared
        ]

    def _index_tabular_document(
        self,
        document_path: Path,
        filename: str,
        document_id: str,
        source_format: str = "csv",
        progress_callback: Optional[ProgressCallback] = None,
        collection_id: str | None = None,
        uploaded_by: str | None = None,
        content_hash: str | None = None,
    ) -> DocumentMetadata:
        """Index a CSV or Excel workbook into the structured SQL store only.

        Tabular data doesn't go through the chunk/embed pipeline — every real
        question against it ("top positions", "sector concentration",
        "unrealized G/L by account") is SQL, which the chat path already runs
        against the typed tables built here. Skipping embedding saves a
        network round-trip per upload and avoids false-positive "missing from
        semantic search" confusion for numeric data.

        Every sheet in a multi-sheet workbook gets its own structured table.
        """

        def report(phase: str, progress: int, detail: str = None,
                   chunks_done: int = 0, chunks_total: int = 0):
            if progress_callback:
                try:
                    progress_callback(phase, progress, detail, chunks_done, chunks_total)
                except Exception as e:
                    logger.warning(f"Progress callback error: {e}")

        logger.info(f"Indexing tabular document ({source_format}): {filename}")
        report("extracting", 0, f"Reading {filename}")

        sheets = self.document_extractor.extract_tabular_sheets(document_path)
        if not sheets:
            raise NothingToIndex(f"Could not extract any rows from {filename}")

        total_rows = sum(len(s['rows']) for s in sheets)
        report("extracting", 100,
               f"Extracted {total_rows} rows across {len(sheets)} sheet(s)")

        # Content policy over a rendering of the first rows of each sheet —
        # a credential dump is most often a spreadsheet.
        policy_status, policy_flags, suggested_sensitivity = "clear", None, None
        if content_policy.scanning_enabled():
            page_texts = {
                n: "\n".join(
                    ", ".join(str(v) for v in (row.values() if isinstance(row, dict) else row))
                    for row in sheet['rows'][:500]
                )
                for n, sheet in enumerate(sheets, start=1)
            }
            policy_status, policy_flags, suggested_sensitivity = self._apply_policy(
                content_policy.scan_pages(page_texts, filename=filename), page_texts,
                filename=filename, document_id=document_id,
                collection_id=collection_id, uploaded_by=uploaded_by,
            )

        # Populate the structured store for every sheet. No chunks, no
        # embeddings — the chat path queries this via SQL.
        for sheet_num, sheet in enumerate(sheets, start=1):
            sheet_name = sheet['sheet_name']
            columns = sheet['columns']
            rows = sheet['rows']

            # A tabular document with no structured table AND no chunks is
            # completely unqueryable — surfacing that as success would hide
            # the failure from the user, so let the exception propagate and
            # fail the file (batch endpoints already report per-file errors).
            self.vector_store.structured_store.create_table(
                document_id=document_id,
                filename=filename,
                columns=columns,
                rows=rows,
                sheet_name=sheet_name,
                role_overrides=sheet.get('role_overrides') or {},
                type_overrides=sheet.get('type_overrides') or {},
            )

        report("saving", 0, f"Recording {total_rows} rows")
        indexed_at = utcnow().isoformat()
        self.vector_store.metadata_store.add_document(
            document_id=document_id,
            filename=filename,
            num_pages=total_rows,
            num_chunks=0,
            upload_timestamp=indexed_at,
            source_format=source_format,
            extraction_method="text",
            embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size,
            chunk_overlap=self.text_chunker.chunk_overlap,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested_sensitivity,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )
        report("saving", 100, f"Recorded {total_rows} rows")

        metadata = DocumentMetadata(
            document_id=document_id,
            filename=filename,
            total_pages=total_rows,
            total_chunks=0,
            indexed_at=indexed_at,
            source_format=source_format,
            extraction_method="text",
            embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size,
            chunk_overlap=self.text_chunker.chunk_overlap,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested_sensitivity,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )

        logger.info(
            f"Successfully indexed {source_format.upper()} {filename}: "
            f"{total_rows} rows across {len(sheets)} sheet(s) (structured-only)"
        )
        return metadata

    def _index_pra_document(
        self,
        document_path: Path,
        filename: str,
        document_id: str,
        progress_callback: Optional[ProgressCallback] = None,
        collection_id: str | None = None,
        uploaded_by: str | None = None,
        content_hash: str | None = None,
    ) -> DocumentMetadata:
        """Index a PRA model: citable text pages, SQL tables, and the parsed model.

        The text (services/pra/text.py) goes through the usual chunk/embed path;
        the tables (services/pra/tables.py) are the structured store's, one per
        sheet name; the model is saved beside the index (services/pra/store.py)
        so the PRA tools never parse the source again. Everything that can fail
        (parsing, the policy, the embedding model) does so before anything is
        written; a failed write leaves no tables or model of a new document.
        """
        from services.pra import store as pra_store
        from services.pra.tables import model_sheets

        def report(phase: str, progress: int, detail: str = None,
                   chunks_done: int = 0, chunks_total: int = 0):
            if progress_callback:
                try:
                    progress_callback(phase, progress, detail, chunks_done, chunks_total)
                except Exception as e:
                    logger.warning(f"Progress callback error: {e}")

        report("extracting", 0, f"Reading the PRA model in {filename}")
        model, extraction = self.document_extractor.extract_pra(document_path)
        source_format = pra_source_format(model)
        page_texts = extraction.page_texts
        injection_warnings = {
            str(page): scan.to_dict()
            for page, scan in extraction.injection_warnings.items()
            if scan.is_flagged
        } or None
        counts = model.counts()
        report("extracting", 100, f"Read {counts['fault_trees']} fault trees, {counts['gates']} gates, "
                                  f"{counts['basic_events']} basic events, {counts['event_trees']} event trees")

        policy_status, policy_flags, suggested_sensitivity = self._apply_policy(
            extraction.policy_warnings, page_texts,
            filename=filename, document_id=document_id,
            collection_id=collection_id, uploaded_by=uploaded_by,
        )

        chunks = self._chunker().chunk_document(
            page_texts=page_texts, document_id=document_id, filename=filename,
            source_format=source_format, extraction_method="text",
        )
        num_chunks = len(chunks)
        report("embedding", 0, f"Generating embeddings for {num_chunks} chunks", 0, num_chunks)

        def _embed_progress(done: int, total: int):
            report("embedding", min(100, int(done / total * 100)),
                   f"Embedded {done}/{total} chunks", done, total)

        embeddings = self._embed(self._texts_to_embed(chunks),
                                 progress_callback=_embed_progress if progress_callback else None)
        report("embedding", 100,
               f"Embedded {num_chunks} chunks" if embeddings is not None
               else "No embedding model available: indexing for keyword search",
               num_chunks, num_chunks)

        report("saving", 0, f"Saving {num_chunks} chunks and the model's tables")
        metadata_store = self.vector_store.metadata_store
        structured = self.vector_store.structured_store
        existed = metadata_store.get_document_info(document_id) is not None
        try:
            for sheet in model_sheets(model):
                structured.create_table(
                    document_id=document_id, filename=filename, columns=sheet["columns"],
                    rows=sheet["rows"], sheet_name=sheet["sheet_name"],
                    role_overrides=sheet["role_overrides"], type_overrides=sheet["type_overrides"],
                )
            pra_store.save_model(self.vector_store.index_dir, document_id, model)
            self.vector_store.add_chunks(chunks, embeddings)
        except Exception:
            if not existed:
                structured.delete_document(document_id)
                pra_store.delete_model(self.vector_store.index_dir, document_id)
            raise

        indexed_at = utcnow().isoformat()
        common = dict(
            document_id=document_id, filename=filename, source_format=source_format,
            extraction_method="text", embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size, chunk_overlap=self.text_chunker.chunk_overlap,
            injection_warnings=injection_warnings, uploaded_by=uploaded_by, content_hash=content_hash,
            sensitivity=suggested_sensitivity, policy_status=policy_status, policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )
        metadata_store.add_document(num_pages=len(page_texts), num_chunks=num_chunks,
                                    upload_timestamp=indexed_at, **common)
        self._persist_traceability(
            document_id=document_id,
            filename=filename,
            chunks=chunks,
            page_texts=page_texts,
            document_path=document_path,
            source_format=source_format,
            content_hash=content_hash,
            uploaded_by=uploaded_by,
            indexed_at=indexed_at,
        )
        try:
            from adapters.pra_saphire.registry_sync import sync_pra_model_entities

            sync_pra_model_entities(metadata_store.db_path, document_id, model)
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("PRA entity registry sync skipped for %s: %s", filename, exc)
        report("saving", 100, f"Saved {num_chunks} chunks")
        logger.info(
            f"Indexed PRA model {filename} ({source_format}): {counts}, {len(model.warnings)} warnings, "
            f"{num_chunks} chunks"
        )
        return DocumentMetadata(total_pages=len(page_texts), total_chunks=num_chunks,
                                indexed_at=indexed_at, **common)

    def _index_code_file(
        self,
        document_path: Path,
        filename: str,
        document_id: str,
        source_format: str,
        progress_callback: Optional[ProgressCallback] = None,
        collection_id: str | None = None,
        uploaded_by: str | None = None,
        content_hash: str | None = None,
    ) -> DocumentMetadata:
        """
        Index a source code file using symbol-aware chunking.

        Extracts functions, classes, procedures etc. as individual chunks
        so semantic search preserves symbol boundaries.
        """
        def report(phase: str, progress: int, detail: str = None,
                   chunks_done: int = 0, chunks_total: int = 0):
            if progress_callback:
                try:
                    progress_callback(phase, progress, detail, chunks_done, chunks_total)
                except Exception as e:
                    logger.warning(f"Progress callback error: {e}")

        logger.info(f"Indexing code file with symbol-aware chunking: {filename}")

        report("extracting", 0, f"Extracting symbols from {filename}")
        code_chunks = self.document_extractor.extract_code_chunks(document_path, document_id)

        if not code_chunks:
            logger.warning(f"No chunks extracted from code file {filename}")
            raise NothingToIndex(f"Could not extract any chunks from {filename}")

        chunks = self._code_chunks_to_metadata(code_chunks, source_format)
        num_chunks = len(chunks)
        report("extracting", 100, f"Extracted {num_chunks} symbol chunks")

        policy_status, policy_flags, suggested_sensitivity = self._scan_code_policy(
            chunks, filename=filename, document_id=document_id,
            collection_id=collection_id, uploaded_by=uploaded_by,
        )

        report("embedding", 0, f"Generating embeddings for {num_chunks} chunks", 0, num_chunks)
        chunk_texts = self._texts_to_embed(chunks)

        # The embedding service batches internally; we just relay progress.
        def _embed_progress(done: int, total: int):
            report("embedding", min(100, int(done / total * 100)),
                   f"Embedded {done}/{total} chunks", done, total)

        embeddings = self._embed(
            chunk_texts,
            progress_callback=_embed_progress if progress_callback else None,
        )
        report("embedding", 100,
               f"Embedded {num_chunks} chunks" if embeddings is not None
               else "No embedding model available: indexing for keyword search",
               num_chunks, num_chunks)

        report("saving", 0, f"Saving {num_chunks} chunks to index")
        self.vector_store.add_chunks(chunks, embeddings)

        indexed_at = utcnow().isoformat()
        self.vector_store.metadata_store.add_document(
            document_id=document_id,
            filename=filename,
            num_pages=num_chunks,   # for code, "pages" = symbol chunks
            num_chunks=num_chunks,
            upload_timestamp=indexed_at,
            source_format=source_format,
            extraction_method="text",
            embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size,
            chunk_overlap=self.text_chunker.chunk_overlap,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested_sensitivity,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )
        report("saving", 100, f"Saved {num_chunks} chunks")

        metadata = DocumentMetadata(
            document_id=document_id,
            filename=filename,
            total_pages=num_chunks,
            total_chunks=num_chunks,
            indexed_at=indexed_at,
            source_format=source_format,
            extraction_method="text",
            embedding_model=self.embedding_service.model_name,
            chunk_size=self.text_chunker.chunk_size,
            chunk_overlap=self.text_chunker.chunk_overlap,
            uploaded_by=uploaded_by,
            content_hash=content_hash,
            sensitivity=suggested_sensitivity,
            policy_status=policy_status,
            policy_flags=policy_flags,
            file_size=self._file_size(document_path),
        )

        logger.info(f"Successfully indexed code file {filename}: {num_chunks} symbol chunks")
        return metadata

    def _scan_code_policy(self, chunks, *, filename: str, document_id: str,
                          collection_id: str | None, uploaded_by: str | None):
        """Code gets only the sensitivity packs (secrets, credential dumps):
        the acceptability rules are noise over identifiers and fixtures."""
        if not content_policy.scanning_enabled():
            return "clear", None, None
        page_texts = {i: c.text for i, c in enumerate(chunks, start=1)}
        results = content_policy.scan_pages(page_texts, filename=filename, code=True)
        return self._apply_policy(
            results, page_texts, filename=filename, document_id=document_id,
            collection_id=collection_id, uploaded_by=uploaded_by,
        )

    @staticmethod
    def _code_chunks_to_metadata(code_chunks, source_format: str) -> List[ChunkMetadata]:
        """Convert CodeChunk objects to ChunkMetadata for the vector store."""
        return [
            ChunkMetadata(
                chunk_id=cc.chunk_id,
                document_id=cc.document_id,
                filename=cc.filename,
                page_number=cc.line_start,   # line number as logical "page"
                chunk_index=cc.chunk_index,
                text=cc.text,
                source_format=source_format,
                extraction_method="text",
                language=cc.language,
                unit_name=cc.unit_name,
                symbol_name=cc.symbol_name,
                symbol_type=cc.symbol_type,
                line_start=cc.line_start,
                line_end=cc.line_end,
                parent_symbol=cc.parent_symbol,
            )
            for cc in code_chunks
        ]

    def rebuild_vector_index(self, batch_size: int = 128) -> int:
        """Rebuild the FAISS index by re-embedding every chunk's stored text.

        Repairs collections whose index drifted from metadata (the legacy
        positional index could accumulate stale vectors across deletes and
        re-indexes). Needs no source documents — chunk text lives in SQLite.

        Returns the number of chunks re-embedded.
        """
        import numpy as np
        import faiss

        metadata_store = self.vector_store.metadata_store
        chunks = metadata_store.get_all_chunks_ordered()
        id_by_chunk = metadata_store.get_ids_for_chunk_ids(
            [c["chunk_id"] for c in chunks]
        )

        logger.info(f"Rebuilding vector index from metadata: {len(chunks)} chunks")
        ensure_embedding_ready(self.embedding_service)  # which also settles an unknown dimension
        new_index = self.vector_store._new_index()

        for start in range(0, len(chunks), batch_size):
            batch = chunks[start:start + batch_size]
            embeddings = self.embedding_service.embed_texts(self._texts_to_embed(batch))
            embeddings = embeddings / np.linalg.norm(embeddings, axis=1, keepdims=True)
            ids = np.asarray([id_by_chunk[c["chunk_id"]] for c in batch], dtype=np.int64)
            new_index.add_with_ids(embeddings.astype(np.float32), ids)
            if (start // batch_size) % 10 == 0:
                logger.info(f"Rebuild progress: {min(start + batch_size, len(chunks))}/{len(chunks)}")

        self.vector_store.index = new_index
        self.vector_store.save()
        logger.info(f"Vector index rebuilt with {new_index.ntotal} vectors")
        return new_index.ntotal

    def search(self, *args, **kwargs) -> dict:
        """Search, with the time spent in each stage (A4) added to the
        ``retrieval`` block as ``timings_ms``. See ``_search``."""
        with stage_timing.trace() as timings:
            out = self._search(*args, **kwargs)
        if isinstance(out, dict) and isinstance(out.get("retrieval"), dict):
            out["retrieval"]["timings_ms"] = stage_timing.rounded(timings)
        return out

    def _search(
        self,
        query: str,
        top_k: int = settings.default_top_k,
        ai_service=None,
        ai_options: Optional[AIOptions] = None,
        mode: SearchMode = SearchMode.AUTO,
        semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
        collection_overview: Optional[str] = None,
        structured_context: Optional[str] = None,
        skip_filenames: Optional[set] = None,
        filters: Optional[dict] = None,
        _widen: bool = False,
    ) -> dict:
        """
        Search for documents matching the query, with optional AI enhancements.

        Args:
            query: Search query text
            top_k: Number of results to return
            ai_service: Optional AIService instance (created from user's API key)
            ai_options: Optional AI feature flags
            mode: Search mode. ``auto`` (default) runs hybrid retrieval with a
                per-query balance (services/retrieval_planner.py) and falls
                back to keyword search if the embedding model is unavailable;
                ``semantic``, ``keyword`` and ``hybrid`` force one strategy.
            semantic_weight: Weight for semantic search in hybrid mode (0-1);
                the base balance for ``auto``
            filters: Optional metadata pre-filter dict. Recognized keys:
                document_ids, source_formats, filenames, date_from, date_to.
                Restricts retrieval to chunks whose document matches before
                ranking — sharply improves precision on large collections.

        Returns:
            Dict with 'results', and optionally 'enhanced_query', 'synthesis', 'ai_usage'
        """
        # ``auto`` resolves to a concrete hybrid balance before anything else
        # looks at the mode, so every later branch deals in real strategies.
        plan = None
        requested_mode, requested_weight = mode, semantic_weight
        if mode == SearchMode.AUTO:
            from services.retrieval_planner import plan_retrieval
            plan = plan_retrieval(query, base_weight=semantic_weight)
            mode, semantic_weight = plan.mode, plan.semantic_weight
        retrieval_reason = plan.reason if plan else "fixed by request"
        query_embedding = None
        logger.info(
            f"Searching for: {query[:100]} (mode={mode.value}"
            f"{', auto: ' + retrieval_reason if plan else ''})"
        )

        # Resolve the metadata pre-filter to a concrete set of allowed chunk_ids.
        # None => no restriction. Empty set => filter matched nothing; bail early.
        allowed_chunk_ids: Optional[set] = None
        if filters:
            allowed_chunk_ids = self.vector_store.metadata_store.get_filtered_chunk_ids(
                document_ids=filters.get("document_ids"),
                source_formats=filters.get("source_formats"),
                filenames=filters.get("filenames"),
                date_from=filters.get("date_from"),
                date_to=filters.get("date_to"),
                source_types=filters.get("source_types"),
                metadata=filters.get("metadata"),
            )
            if allowed_chunk_ids is not None and len(allowed_chunk_ids) == 0:
                logger.info("Search filters matched no documents; returning no results")
                return {"results": [], "synthesis": None, "ai_usage": None}

        ai_active = ai_service and ai_options
        ai_usage = AIUsage() if ai_active else None
        synthesis = None
        ai_error = None

        # A local cross-encoder reranker (if enabled) runs for EVERY caller,
        # including MCP search which passes no ai_service. Resolve it up front so
        # we know whether to widen the candidate pool below.
        from services.reranker import get_reranker
        local_reranker = get_reranker()

        # Fetch extra results when any reranker will run (local cross-encoder or
        # the AI-judgment reranker) so the reranker has a bigger pool to reorder.
        from config import settings as _settings
        want_wider_pool = local_reranker is not None or (ai_active and ai_options.rerank)
        mult = max(1, getattr(_settings, "reranker_candidate_multiplier", 5))
        fetch_k = min(top_k * mult, 50) if want_wider_pool else top_k
        # Collapsing near-duplicates removes results after ranking, so the
        # caller needs candidates beyond top_k to be backfilled with. A
        # reranker has already scored its whole pool, so keeping the extra
        # ones is free; without one the first pass fetches exactly top_k (the
        # same retrieval as before) and only a search that actually collapsed
        # something below top_k pays for a second, wider pass.
        collapse_on = bool(getattr(_settings, "collapse_duplicates", True))
        if _widen:
            fetch_k = pool_k = min(top_k + BACKFILL_MARGIN, 50)
        else:
            pool_k = min(top_k + BACKFILL_MARGIN, 50) if (collapse_on and local_reranker is not None) else top_k

        # Under ``auto`` the person never chose embeddings, so a missing
        # embedding model (offline box that hasn't been seeded yet) must not
        # turn into an error: answer from keywords and say so.
        if plan is not None:
            from services.embedder import EmbeddingUnavailable
            try:
                with stage_timing.stage("embed_query"):
                    query_embedding = self.embedding_service.embed_query(query)
            except EmbeddingUnavailable as e:
                logger.warning(f"Embeddings unavailable; auto search is using keywords only: {e}")
                mode = SearchMode.KEYWORD
                retrieval_reason = "embedding model unavailable, keywords only"

        # Perform search based on mode
        if mode == SearchMode.KEYWORD:
            # Pure BM25 keyword search. When filtering, pull the full ranked list
            # so post-filtering down to fetch_k stays exact.
            with stage_timing.stage("keyword_search"):
                bm25_results = self.vector_store.bm25_index.search(
                    query, max(fetch_k, 1), allowed_chunk_ids=allowed_chunk_ids)
            results = self._bm25_to_search_results(bm25_results)
        elif mode == SearchMode.HYBRID:
            # Combined semantic + keyword search
            if query_embedding is None:
                with stage_timing.stage("embed_query"):
                    query_embedding = self.embedding_service.embed_query(query)
            results = self.vector_store.search_hybrid(
                query=query,
                query_embedding=query_embedding,
                top_k=fetch_k,
                semantic_weight=semantic_weight,
                allowed_chunk_ids=allowed_chunk_ids,
            )
        else:
            # Default: pure semantic search
            if query_embedding is None:
                with stage_timing.stage("embed_query"):
                    query_embedding = self.embedding_service.embed_query(query)
            results = self.vector_store.search(
                query_embedding, top_k=fetch_k, allowed_chunk_ids=allowed_chunk_ids
            )

        if query_embedding is not None:
            self._catch_up_vectors()

        # Entity-graph boost: fuse chunks that share entities with the query
        # into the result set. Cross-document matches enter as candidates
        # (base vector score); chunks sharing >= 2 distinct query entities
        # also get a saturating bonus, rarer entities weighing more. Off by
        # config, or a no-op when the query names no known entities.
        from config import settings as _eg_settings
        if _eg_settings.enable_entity_boost:
            results = self._apply_entity_graph(
                query=query,
                results=results,
                fetch_k=fetch_k,
                mode=mode,
                query_embedding=query_embedding,
                allowed_chunk_ids=allowed_chunk_ids,
            )

        # Manual per-chunk ranking intervention (chunk_boosts table). An
        # additive bonus reorders chunks that already retrieved — it never
        # injects ones that failed to. Applied before quarantine filtering
        # and reranking so a reviewer's pin competes fairly with the
        # cross-encoder and is still dropped if the document is quarantined.
        from config import settings as _cb_settings
        if _cb_settings.enable_chunk_boosts and results:
            try:
                boost_map = self.vector_store.metadata_store.get_chunk_boosts(
                    [r.chunk_id for r in results if getattr(r, "chunk_id", None)]
                )
                if boost_map:
                    weight = float(_cb_settings.chunk_boost_weight)
                    for r in results:
                        b = boost_map.get(r.chunk_id)
                        if b:
                            r.similarity_score = float(r.similarity_score) + weight * b
                    results.sort(key=lambda r: r.similarity_score, reverse=True)
            except Exception as e:  # noqa: BLE001 - never fail a search
                logger.warning(f"Chunk-boost application skipped: {e}")

        # Quarantined documents stay indexed (so an admin can approve them
        # without a re-index) but must never surface: this is the retrieval
        # choke point every surface — search, chat, MCP — comes through.
        hidden = self.vector_store.metadata_store.get_hidden_document_ids()
        if hidden:
            results = [r for r in results if r.document_id not in hidden]

        # Drop results from files that are already fully inlined as structured
        # JSONL in the synthesis prompt — keeping their chunks would waste
        # tokens and risk the model trusting truncated snippets over the full
        # authoritative data.
        if skip_filenames:
            results = [r for r in results if r.filename not in skip_filenames]

        # Documents an owner marked as replaced: label every passage with its
        # replacement and demote it, never above the replacement's best passage
        # (services/supersede.py). Demoted, never removed — the older text
        # still answers when it is the only match.
        # `filters.include_superseded` skips the demotion, not the label.
        include_superseded = bool((filters or {}).get("include_superseded"))
        n_superseded = self._label_superseded(results, include_superseded)

        # Step 3a: Local cross-encoder rerank (preferred — local, free, nothing
        # leaves the machine, runs for every caller). When it reorders the pool we skip the
        # AI-judgment reranker below to avoid a redundant second pass.
        reranked_locally = False
        rerank_scores: dict = {}
        if local_reranker is not None and len(results) > 1:
            rerank_started = time.perf_counter()
            try:
                # False when the reranker shed the request under load
                # (RERANK_MAX_CONCURRENT / RERANK_QUEUE_TIMEOUT_SECONDS):
                # the response then says so in `retrieval.reranked`.
                # Under recipe 2 the cross-encoder reads what the search
                # model read: the source's header line, then the passage.
                # Judging the bare passage threw away what the header won.
                rerank_text = self._rerank_text_getter()
                try:
                    if rerank_text is None:
                        results, reranked_locally = local_reranker.rerank_with_status(
                            query, results, pool_k, score_sink=rerank_scores)
                    else:
                        results, reranked_locally = local_reranker.rerank_with_status(
                            query, results, pool_k, rerank_text, score_sink=rerank_scores)
                except TypeError:  # a reranker without the score_sink argument
                    results, reranked_locally = local_reranker.rerank_with_status(query, results, pool_k)
            except Exception as e:
                logger.warning(f"Local reranking failed, using retrieval order: {e}")
            stage_timing.observe("rerank", time.perf_counter() - rerank_started)

        # Step 3b: Optionally rerank results with the AI-judgment reranker
        if ai_active and ai_options.rerank and not reranked_locally and len(results) > 0:
            try:
                rerank_input = [
                    {
                        "index": i,
                        "filename": r.filename,
                        "text_snippet": r.text_snippet,
                        "similarity_score": r.similarity_score,
                    }
                    for i, r in enumerate(results)
                ]
                rerank_result = ai_service.rerank_results(query, rerank_input, top_k)
                usage = rerank_result["usage"]

                if usage:
                    ai_usage.features_used.append("reranking")
                    ai_usage.reranking = AIUsageDetail(**usage)
                    ai_usage.total_input_tokens += usage["input_tokens"]
                    ai_usage.total_output_tokens += usage["output_tokens"]

                # Reorder results based on AI ranking
                valid_indices = [
                    i for i in rerank_result["reranked_indices"]
                    if 0 <= i < len(results)
                ]
                results = [results[i] for i in valid_indices] if valid_indices else results[:top_k]
            except Exception as e:
                logger.warning(f"Reranking failed, using original order: {e}")
                results = results[:top_k]
        else:
            results = results[:pool_k]

        # The cross-encoder judges text alone, so a superseded passage that
        # reads as well as its replacement can tie or edge ahead of it; apply
        # the same demotion on the reranker's scale, then collapse copies and
        # trim to top_k (the backfill margin above is spent here).
        results, n_collapsed = self._finish_ranking(
            results, top_k, rerank_scores if reranked_locally else None,
            demote=bool(n_superseded) and not include_superseded and reranked_locally,
            collapse=collapse_on,
            selected=(filters or {}).get("document_ids"),
        )
        if reranked_locally:
            self._carry_rerank_scores(results, rerank_scores,
                                      demoted=bool(n_superseded) and not include_superseded)

        # Collapsing left fewer than top_k and there may be more to give:
        # search again with a wider pool (the only extra cost of duplicate
        # collapse, paid only when duplicates were actually found).
        if (n_collapsed and len(results) < top_k and not _widen
                and pool_k < min(top_k + BACKFILL_MARGIN, 50)
                and not (ai_active and ai_options and ai_options.rerank)):
            return self._search(
                query, top_k=top_k, ai_service=ai_service, ai_options=ai_options,
                mode=requested_mode, semantic_weight=requested_weight,
                collection_overview=collection_overview,
                structured_context=structured_context, skip_filenames=skip_filenames,
                filters=filters, _widen=True,
            )
        # PII_REDACT_OUTPUTS: mask personal data in what leaves retrieval,
        # before synthesis so the model never sees it either. Here because
        # this is the one path search, chat and MCP share; the stored chunks
        # and the original file are untouched.
        from services import pii_detector
        pii_detector.redact_results(results)

        # Attach custom key/value document metadata when present so Search, Ask,
        # and MCP callers see tags like area/plant_zone/report_number on hits.
        if results:
            try:
                custom_meta = self.vector_store.metadata_store.get_documents_custom_metadata(
                    [r.document_id for r in results]
                )
                if custom_meta:
                    for r in results:
                        meta = custom_meta.get(r.document_id)
                        if meta:
                            r.metadata = meta
            except Exception as e:  # noqa: BLE001 - never fail a search
                logger.warning(f"Custom metadata attachment skipped: {e}")

        # Step 4: Optionally synthesize an answer from results
        if ai_active and ai_options.synthesize and (
            len(results) > 0 or collection_overview or structured_context
        ):
            try:
                synth_input = [
                    {
                        "filename": r.filename,
                        "page_number": r.page_number,
                        "text_snippet": r.text_snippet,
                        "instruction_text": _mark_passage(r.text_snippet),
                    }
                    for r in results
                ]
                synth_result = ai_service.synthesize_results(
                    query,
                    synth_input,
                    collection_overview=collection_overview,
                    structured_context=structured_context,
                )
                synthesis = synth_result["synthesis"]
                usage = synth_result["usage"]

                if usage:
                    ai_usage.features_used.append("synthesis")
                    ai_usage.synthesis = AIUsageDetail(**usage)
                    ai_usage.total_input_tokens += usage["input_tokens"]
                    ai_usage.total_output_tokens += usage["output_tokens"]
            except Exception as e:
                logger.warning(f"Synthesis failed: {e}")
                ai_error = str(e).strip() or "Synthesis failed"

        logger.info(f"Found {len(results)} results")

        return {
            "results": results,
            "synthesis": synthesis,
            "ai_usage": ai_usage,
            "ai_error": ai_error,
            "retrieval": {
                "requested": "auto" if plan else mode.value,
                "mode": mode.value,
                "semantic_weight": semantic_weight if mode == SearchMode.HYBRID else None,
                "reason": retrieval_reason,
                "reranked": reranked_locally,
                "superseded_results": n_superseded,
                "duplicates_collapsed": n_collapsed,
            },
        }

    def _label_superseded(self, results: list, include_superseded: bool) -> int:
        """Label results from replaced documents and (unless asked not to)
        demote them. Returns how many results were labelled. Never raises."""
        if not results:
            return 0
        try:
            from config import settings as _s
            from services import supersede
            info = self.vector_store.metadata_store.get_supersede_info(
                [r.document_id for r in results]
            )
            if not info:
                return 0
            labelled = supersede.annotate_superseded(results, info)
            penalty = float(getattr(_s, "superseded_penalty", 0.0) or 0.0)
            if labelled and not include_superseded and penalty > 0:
                results[:] = supersede.demote_superseded(results, penalty)
            return labelled
        except Exception as e:  # noqa: BLE001 - never fail a search
            logger.warning(f"Superseded-document handling skipped: {e}")
            return 0

    @staticmethod
    def _carry_rerank_scores(results: list, rerank_scores: dict, *, demoted: bool) -> None:
        """Put the score that decided the order on each result (B1), on the
        0-1 scale and less the superseded penalty where that applied."""
        from config import settings as _s
        from services import supersede
        penalty = float(getattr(_s, "superseded_penalty", 0.0) or 0.0) if demoted else 0.0
        scores = {id(r): supersede.sigmoid(rerank_scores[id(r)]) for r in results if id(r) in rerank_scores}
        # The same arithmetic that ordered them, so the scores keep describing
        # the order (a search across collections merges on rerank_score).
        effective = supersede.effective_scores(results, penalty, scores) if penalty > 0 else scores
        for r in results:
            if id(r) not in scores:
                continue
            try:
                r.rerank_score = effective[id(r)]
            except Exception:  # noqa: BLE001 - a result type without the field keeps none
                pass

    def _finish_ranking(self, results: list, top_k: int, rerank_scores, *,
                        demote: bool, collapse: bool, selected) -> tuple:
        """Reranker-scale demotion, near-duplicate collapse, trim to top_k.

        Each step is best-effort: on any failure the ranking passes through
        untouched (only trimmed to top_k).
        """
        n_collapsed = 0
        try:
            from config import settings as _s
            from services import supersede
            if demote and rerank_scores:
                penalty = float(getattr(_s, "superseded_penalty", 0.0) or 0.0)
                scores = {k: supersede.sigmoid(v) for k, v in rerank_scores.items()}
                results = supersede.demote_superseded(results, penalty, scores)
            if collapse and len(results) > 1:
                threshold = float(getattr(_s, "duplicate_similarity_threshold", 0.95))
                results, n_collapsed = supersede.collapse_near_duplicates(
                    results, threshold, protected_documents=selected
                )
        except Exception as e:  # noqa: BLE001 - never fail a search
            logger.warning(f"Supersede/duplicate post-processing skipped: {e}")
            n_collapsed = 0
        return results[:top_k], n_collapsed

    def list_documents_page(self, limit: int, offset: int = 0, q: str = "",
                            keys: Optional[List[str]] = None) -> List[dict]:
        """One page of documents (newest first, optional filename filter)."""
        return self.vector_store.metadata_store.list_documents_page(limit, offset=offset, q=q, keys=keys)

    def count_documents(self, q: str = "", keys: Optional[List[str]] = None) -> int:
        """Total documents, honoring the same filename filter as the paged list."""
        return self.vector_store.metadata_store.count_documents(q=q, keys=keys)

    def find_documents(self, **kwargs):
        """Servable documents page + total; see MetadataStore.find_documents."""
        return self.vector_store.metadata_store.find_documents(**kwargs)

    def collection_stats(self, **kwargs) -> dict:
        """Aggregate statistics; see MetadataStore.collection_stats."""
        return self.vector_store.metadata_store.collection_stats(**kwargs)

    def get_document_stats(self) -> dict:
        """SQL-aggregated totals: {total_documents, total_pages}."""
        return self.vector_store.metadata_store.get_document_stats()

    def list_documents(self) -> List[dict]:
        """
        List all indexed documents.

        Returns:
            List of document metadata dictionaries
        """
        return self.vector_store.list_documents()

    def delete_document(self, document_id: str) -> int:
        """
        Delete a document from the index.

        Args:
            document_id: Document ID to delete

        Returns:
            Number of chunks deleted
        """
        logger.info(f"Deleting document: {document_id}")
        num_deleted = self.vector_store.delete_document(document_id)
        figures.delete_figures(self.vector_store.metadata_store, self.figures_dir, document_id)
        delete_pra_models(self.vector_store.index_dir, [document_id])
        logger.info(f"Deleted {num_deleted} chunks")
        return num_deleted

    def delete_documents(self, document_ids: List[str]) -> int:
        """Delete many documents at once. Returns chunks deleted; does not save."""
        num_deleted = self.vector_store.delete_documents(document_ids)
        figures.delete_figure_files(self.figures_dir, document_ids)
        delete_pra_models(self.vector_store.index_dir, document_ids)
        return num_deleted

    def save_index(self):
        """Persist the vector store to disk."""
        self.vector_store.save()

    def _apply_entity_graph(
        self,
        query: str,
        results: list,
        fetch_k: int,
        mode: "SearchMode",
        query_embedding,
        allowed_chunk_ids,
    ) -> list:
        """Entity-graph retrieval augmentation (services/entity_graph.py).

        Two effects on the candidate pool:

        1. Surface: chunks sharing at least one query entity but absent from
           the retrieval results join as candidates — scored by their vector
           similarity when an embedding is available, otherwise at 0 so the
           downstream reranker still sees them. This is what finds the
           cross-document chunk that names "Alice" and "Project Titan"
           without resembling the question.
        2. Boost: chunks sharing >= 2 distinct query entities get a
           saturating score bonus weighted by entity rarity, applied to
           chunks already in the results too.

        No-op when the query names no entity the corpus knows, when the
        entity table hasn't been backfilled yet, or when any step throws —
        the failure mode is always "behave like plain search".
        """
        try:
            from collections import Counter
            from config import settings as _settings
            from services.entity_graph import (
                corpus_filter, extract_entities, graph_boost, related_entities,
            )

            metadata_store = self.vector_store.metadata_store
            registry = metadata_store.load_entity_registry() or None
            query_entities = extract_entities(query, max_per_chunk=10, registry=registry)
            if not query_entities:
                return results

            # Restrict to entities the corpus actually links (>1 chunk, not
            # ubiquitous). Curated registry entities are always eligible when
            # present in the corpus so known plants/utilities/projects work
            # even in small or focused collections.
            df = metadata_store.entity_document_frequency()
            if not df:
                return results
            total_chunks = max(metadata_store.get_total_chunks(), 1)
            eligible = corpus_filter(Counter(df), total_chunks)
            if registry:
                eligible = eligible | {e for e in df if registry.get(e) is not None}
            resolved = related_entities(
                {e: df[e] for e in eligible},
                max_doc_frequency=0.3,
                query_entities=query_entities,
            )
            usable = set(resolved.values())
            if registry:
                for qe in query_entities:
                    if registry.get(qe) is not None and qe in df:
                        usable.add(qe)
            if not usable:
                return results

            # Rare entities carry more signal: rarity = 1 - df/max_df.
            max_df = max(df[e] for e in df)
            rarity = {e: 1.0 - (df[e] / max_df) for e in usable}

            graph_hits = metadata_store.find_chunks_by_entities(
                list(usable),
                allowed_chunk_ids=allowed_chunk_ids,
                min_shared=1,
                limit=_settings.entity_boost_max_candidates * 4,
            )
            if not graph_hits:
                return results

            by_chunk = {r.chunk_id: r for r in results}

            # Effect 2 first: boost chunks already ranked.
            for chunk_id, shared in graph_hits.items():
                if len(shared) >= 2 and chunk_id in by_chunk:
                    by_chunk[chunk_id].similarity_score += graph_boost(
                        shared, rarity, weight=_settings.entity_boost_weight)

            # Effect 1: bring in graph-only chunks as candidates.
            missing = [
                cid for cid in graph_hits
                if cid not in by_chunk
            ][:_settings.entity_boost_max_candidates]
            if missing:
                chunk_lookup = metadata_store.get_chunks_by_chunk_ids(missing)
                doc_infos = metadata_store.get_documents_info(
                    {c["document_id"] for c in chunk_lookup.values()})
                from services.vector_store import VectorStore
                for cid in missing:
                    chunk = chunk_lookup.get(cid)
                    if not chunk:
                        continue
                    base = 0.0
                    if query_embedding is not None:
                        # Score by vector similarity using the stored vector.
                        base = self._chunk_vector_score(
                            query_embedding, cid)
                    result = VectorStore._build_search_result(
                        chunk, base, doc_infos)
                    shared = graph_hits[cid]
                    if len(shared) >= 2:
                        result.similarity_score += graph_boost(
                            shared, rarity,
                            weight=_settings.entity_boost_weight)
                    by_chunk[cid] = result

            merged = sorted(
                by_chunk.values(),
                key=lambda r: r.similarity_score,
                reverse=True,
            )
            return merged[:fetch_k]
        except Exception as exc:
            logger.warning(f"Entity-graph boost skipped: {exc}")
            return results

    def _chunk_vector_score(self, query_embedding, chunk_id: str) -> float:
        """Cosine similarity between the query vector and one indexed chunk,
        read back out of the FAISS id-mapped index. 0.0 when the chunk has
        no vector (e.g. tabular rows indexed without embeddings)."""
        try:
            import numpy as np
            id_by_chunk = self.vector_store.metadata_store.get_ids_for_chunk_ids(
                [chunk_id])
            row_id = id_by_chunk.get(chunk_id)
            if row_id is None:
                return 0.0
            vec = self.vector_store.reconstruct_vector(int(row_id))
            q = query_embedding.reshape(-1).astype(np.float32)
            q = q / np.linalg.norm(q)
            v = vec.reshape(-1).astype(np.float32)
            n = np.linalg.norm(v)
            if n == 0:
                return 0.0
            return float(np.dot(q, v / n))
        except Exception:
            return 0.0

    def _bm25_to_search_results(self, bm25_results: list) -> list:
        """
        Convert BM25 results (chunk_id, score) to SearchResult objects.

        Args:
            bm25_results: List of (chunk_id, score) tuples from BM25 search

        Returns:
            List of SearchResult objects
        """
        from models.schemas import SearchResult

        if not bm25_results:
            return []

        # Normalize scores to 0-1 range
        max_score = max(score for _, score in bm25_results) if bm25_results else 1
        if max_score == 0:
            max_score = 1

        # Batch-fetch only the matched chunks (indexed lookup) and their docs
        metadata_store = self.vector_store.metadata_store
        chunk_lookup = metadata_store.get_chunks_by_chunk_ids(
            [chunk_id for chunk_id, _ in bm25_results]
        )
        doc_infos = metadata_store.get_documents_info(
            {chunk["document_id"] for chunk in chunk_lookup.values()}
        )

        results = []
        for chunk_id, score in bm25_results:
            chunk = chunk_lookup.get(chunk_id)
            if not chunk:
                continue
            results.append(
                self.vector_store._build_search_result(
                    chunk, score / max_score, doc_infos  # Normalize to 0-1
                )
            )

        return results
