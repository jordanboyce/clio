"""FAISS-based vector store with SQLite metadata for scalability."""

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, List, Optional, Dict
import logging
import numpy as np
import faiss

from config import DEFAULT_SEMANTIC_WEIGHT, settings
from models.schemas import ChunkMetadata, SearchResult
from services.metadata_store import MetadataStore
from services import stage_timing
from services.bm25_service import BM25Index
from services.rw_lock import FifoSemaphore, ReadWriteLock
from services.structured_store import StructuredStore

logger = logging.getLogger(__name__)

# Collections smaller than this scan without taking a turn. Queueing them behind
# a big collection's scans would make a millisecond search wait seconds, and a
# limit loses them throughput anyway: at 10,000 vectors it cost a quarter, at
# 30,000 up to a tenth, and from 50,000 it starts to pay.
SCAN_QUEUE_MIN_VECTORS = 50_000

# The size of the empty stand-in index while a model's dimension is unknown.
_PLACEHOLDER_DIM = 1

_scan_slots: Optional[FifoSemaphore] = None
_scan_slots_size = 0
_scan_slots_lock = threading.Lock()


def _current_scan_slots() -> Optional[FifoSemaphore]:
    """The process-wide turns for large scans, or None when unbounded.

    Process-wide because the contention is for memory bandwidth and CPU, which
    collections share: per-collection limits on two large collections did nothing.
    """
    global _scan_slots, _scan_slots_size
    size = int(settings.scan_max_concurrent or 0)
    if size <= 0:
        return None
    with _scan_slots_lock:
        if _scan_slots is None or _scan_slots_size != size:
            _scan_slots, _scan_slots_size = FifoSemaphore(size), size
        return _scan_slots


# How hybrid search combines its two halves (B3). "sum": the weighted sum of
# cosine similarity and the keyword score divided by the best keyword score,
# so the best keyword hit always gets full marks however weak it is. "rrf":
# reciprocal rank fusion, which uses each half's order and not its scale,
# rescaled to 0-1 so the rest of the pipeline (the superseded penalty, chunk
# boosts) reads it as before. The benchmark (scripts/retrieval_bench.py
# --fusion) measures both.
HYBRID_FUSION = "sum"
RRF_K = 60


def fuse_scores(semantic: Dict[str, float], keyword: Dict[str, float], chunk_ids, semantic_weight: float,
                fusion: Optional[str] = None) -> Dict[str, float]:
    """``{chunk_id: combined score}`` for the hybrid ranking."""
    fusion = fusion or HYBRID_FUSION
    if fusion == "rrf":
        def ranks(scores: Dict[str, float]) -> Dict[str, int]:
            order = sorted(scores, key=lambda c: (-scores[c], c))
            return {cid: i for i, cid in enumerate(order, start=1)}
        sem_rank, kw_rank = ranks(semantic), ranks(keyword)
        scale = RRF_K + 1  # a chunk first in both lists scores 1.0
        return {
            cid: scale * (semantic_weight / (RRF_K + sem_rank[cid]) if cid in sem_rank else 0.0)
            + scale * ((1 - semantic_weight) / (RRF_K + kw_rank[cid]) if cid in kw_rank else 0.0)
            for cid in chunk_ids
        }
    return {
        cid: semantic_weight * semantic.get(cid, 0) + (1 - semantic_weight) * keyword.get(cid, 0)
        for cid in chunk_ids
    }


def _normalize_vectors(vectors: np.ndarray) -> np.ndarray:
    """L2-normalize a 2D embedding matrix without letting zero-norm rows inject NaN."""
    arr = np.asarray(vectors, dtype=np.float32)
    if arr.size == 0:
        return arr
    if not np.all(np.isfinite(arr)):
        raise ValueError("Embedding model returned non-finite (NaN or Inf) vector values")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    safe_norms = np.where(norms > 0.0, norms, 1.0)
    return (arr / safe_norms).astype(np.float32, copy=False)


def _normalize_query(vector: np.ndarray) -> np.ndarray:
    """L2-normalize a 1D query vector safely for FAISS cosine similarity."""
    arr = np.asarray(vector, dtype=np.float32).reshape(1, -1)
    if not np.all(np.isfinite(arr)):
        raise ValueError("Query embedding contains non-finite (NaN or Inf) values")
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return arr.astype(np.float32, copy=False)


class VectorStore:
    """
    FAISS-based vector store with SQLite metadata storage.

    Uses SQLite for metadata, providing:
    - Constant memory usage regardless of document count
    - Faster lookups with indexed queries
    - Better scalability for large collections
    """

    def __init__(self, index_dir: Path, embedding_dim: Optional[int] = 384, discard_mismatched_index: bool = False):
        """
        Initialize the vector store.

        Args:
            index_dir: Directory to store FAISS index and metadata
            embedding_dim: Dimension of embedding vectors, or None when nothing
                knows it yet because a custom model is out of reach. The store
                then holds no vectors and writes no index until
                settle_embedding() says what the model produces, so no guess
                can reach the disk.
            discard_mismatched_index: Start from an empty index instead of
                refusing when the saved one has a different dimension. Only
                a re-index, which is about to clear and rebuild everything,
                should pass this.
        """
        self.index_dir = index_dir
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.embedding_dim = embedding_dim
        self.discard_mismatched_index = discard_mismatched_index
        # describe_embedding() of the service writing into this store; set by
        # whoever builds the store, recorded in metadata.db on save().
        self.embedding_info: Optional[Dict[str, Any]] = None

        self.index_path = self.index_dir / "faiss.index"
        self.metadata_db_path = self.index_dir / "metadata.db"
        # Legacy shadow copy of all vectors — superseded by IndexIDMap2's
        # reconstruct support; only read once during migration, then removed.
        self.embeddings_path = self.index_dir / "embeddings.npy"
        self.bm25_db_path = self.index_dir / "bm25.db"

        # FAISS index: IndexIDMap2 over IndexFlatIP, keyed by the chunk's
        # SQLite row id. Stable ids mean deletes are in-place remove_ids
        # calls instead of full rebuilds, and search hits map straight to
        # primary-key lookups. Reached through the `index` property, which reads
        # it back from disk after unload_if_idle released it.
        self._index: Optional[faiss.Index] = None
        # True while memory holds vectors the file on disk does not: never
        # released in that state, because releasing it would lose them.
        self._dirty = False
        self._closed = False
        self._last_used = time.monotonic()
        self.reload_count = 0

        # SQLite metadata store
        self.metadata_store = MetadataStore(self.metadata_db_path)
        # v3.5 entity backfill: existing collections get their chunk_entities
        # rows on first open after the schema migration. Synchronous and
        # usually fast (regex-only extraction); a large corpus pays this once.
        try:
            self.metadata_store.backfill_entities_if_empty()
        except Exception as exc:
            logger.warning(f"Entity backfill skipped: {exc}")

        # Structured table store (lives in the same sqlite db as metadata)
        # Used to answer numeric/aggregation questions over CSV/XLSX sources.
        self.structured_store = StructuredStore(self.metadata_db_path)

        # BM25 keyword search index
        self.bm25_index = BM25Index(self.bm25_db_path)
        if self.bm25_index.needs_rebuild:
            self._rebuild_bm25()

        # FAISS indexes are NOT thread-safe under concurrent mutation: an
        # upload batch adding vectors while a delete removes them (or a search
        # scans them) is a native crash, not an exception. Discovered live:
        # concurrent upload+delete segfaulted the server twice during a bulk
        # cleanup. Searches may run together, so they share this lock through
        # _loaded_index_for_reading(); adds, removes, saves, reloads and anything
        # else that touches self.index take it alone with `with self._index_lock`.
        self._index_lock = ReadWriteLock()

        self._load_or_create_index()

    @property
    def index(self) -> Optional[faiss.Index]:
        """The FAISS index, read back from disk if it was released while idle."""
        self._last_used = time.monotonic()
        index = self._index
        if index is None and not self._closed:
            with self._index_lock:
                if self._index is None and not self._closed:
                    self._load_or_create_index()
                    self.reload_count += 1
                index = self._index
        return index

    @index.setter
    def index(self, value: Optional[faiss.Index]) -> None:
        """Replace the whole index; it counts as unsaved until the next save()."""
        with self._index_lock:
            self._index = value
            self._dirty = True

    @contextmanager
    def _loaded_index_for_reading(self) -> Iterator[Optional[faiss.Index]]:
        """Yield the index, loaded, with shared access to it. None once closed.

        Other readers may hold it at the same time; writers and unload_if_idle
        wait or give up. Reading a released index back needs exclusive access, so
        it happens before taking shared access, and a release that slips in
        between sends this around again.
        """
        while True:
            self.index  # noqa: B018 - the property reads it back and marks it used
            self._index_lock.acquire_shared()
            index = self._index
            if index is not None or self._closed:
                break
            self._index_lock.release_shared()
        try:
            yield index
        finally:
            self._index_lock.release_shared()

    @contextmanager
    def _loaded_index_for_scanning(self) -> Iterator[Optional[faiss.Index]]:
        """_loaded_index_for_reading, except that a large scan takes a turn first.

        A search waiting for its turn holds no shared access, so a queue of them
        does not delay a writer. A search holding a turn never waits for the lock:
        behind a save here it would stall every other collection for the length of
        the save. It gives the turn back, waits for the writer, and queues again in
        its old place.
        """
        slots = _current_scan_slots()
        index = self.index  # reading a released index back is slow, so not during a turn
        if slots is None or index is None or index.ntotal < SCAN_QUEUE_MIN_VECTORS:
            with self._loaded_index_for_reading() as index:
                yield index
            return
        place = None
        while True:
            place = slots.acquire(place)
            try:
                if self._index_lock.try_acquire_shared():
                    try:
                        index = self._index
                        if index is not None or self._closed:
                            yield index
                            return
                    finally:
                        self._index_lock.release_shared()
            finally:
                slots.release()
            self._index_lock.wait_until_no_writers()
            self.index  # noqa: B018 - a release may have slipped in, as above

    def unload_if_idle(self, idle_seconds: float) -> bool:
        """Release the vectors from memory if nothing has used them for a while.

        Only the vectors go. This object stays, along with whoever holds it, so
        there is never a second store over the same files, which is the case
        IndexerManager._creation_lock exists to prevent. A running job that holds
        this store simply reads the vectors back on its next write.

        Returns True when something was released.
        """
        if self._index is None or self._dirty or self._closed:
            return False
        if time.monotonic() - self._last_used < idle_seconds:
            return False
        # Whoever holds the lock, shared or not, or waits for it is using the
        # index, so this one is not idle.
        if not self._index_lock.acquire(blocking=False):
            return False
        try:
            if self._index is None or self._dirty or self._closed:
                return False
            # An index that was never saved has nothing on disk to return to.
            if self._index.ntotal and not self.index_path.exists():
                return False
            self._index = None
            return True
        finally:
            self._index_lock.release()

    def memory_stats(self) -> Dict[str, int]:
        """What this store holds in memory now. Never reads the index back."""
        index = self._index
        if index is None:
            return {"loaded": 0, "vectors": 0, "bytes": 0}
        # Each vector plus its 8-byte id; the id lookup table comes on top.
        return {"loaded": 1, "vectors": int(index.ntotal), "bytes": int(index.ntotal) * (int(index.d) * 4 + 8)}

    def _rebuild_bm25(self) -> None:
        """Re-tokenize every stored chunk into the keyword index.

        Runs once when a collection is opened after the tokenizer changed. The
        chunk text is the source of truth, so nothing is re-extracted or
        re-embedded. The swap is one transaction (BM25Index.rebuild), so a
        failure leaves the old index serving and retries on the next open.
        """
        logger.info("Rebuilding keyword index with the current tokenizer")
        try:
            total = self.bm25_index.rebuild(
                (chunk_id, text or "")
                for chunk_id, _document_id, _filename, _page, text in self.metadata_store.iter_chunk_texts()
            )
            logger.info(f"Keyword index rebuilt: {total} chunks")
        except Exception as e:  # noqa: BLE001 - keep serving; retried on next open
            logger.warning(f"Keyword index rebuild failed; the previous index stays in use "
                           f"and the rebuild is retried on next open: {e}")

    def _new_index(self) -> faiss.Index:
        """Create an empty id-mapped index (cosine similarity via normalized IP).

        With the dimension unknown it is a placeholder: nothing can add to it,
        since vectors only come from a model, and the model's arrival replaces it.
        """
        return faiss.IndexIDMap2(faiss.IndexFlatIP(self.embedding_dim or _PLACEHOLDER_DIM))

    def settle_embedding(self, info: Dict[str, Any]) -> None:
        """The model behind a deferred service arrived: take its size and record it.

        `info` is describe_embedding() of the service. Vectors on disk already
        fixed the dimension if there are any, and then the service has checked
        that the model fits before this is called.
        """
        with self._index_lock:
            self.embedding_info = info
            if self.embedding_dim is None:
                self.embedding_dim = int(info["dimension"])
                self._index = self._new_index()

    def _load_or_create_index(self):
        """Open the index and note whether any chunk still lacks a vector."""
        self._open_index()
        self.vectors_pending = self._index.ntotal < self.metadata_store.get_total_chunks()

    def _open_index(self):
        """Load existing index from disk (migrating legacy formats) or create a new one."""
        self._dirty = False
        if self.index_path.exists():
            logger.info("Loading existing FAISS index")
            try:
                loaded = faiss.read_index(str(self.index_path))
            except Exception as e:  # noqa: BLE001 - FAISS raises its own RuntimeError for a bad file
                # A truncated or corrupted file (a full disk, a partial
                # restore). Every chunk's text is still in metadata.db, so
                # this costs the vectors and nothing else: the collection
                # opens, keyword search works, and the vectors are made again
                # (fill_missing_vectors, or a re-index). Left to raise, it
                # made every route of the collection answer 500, and the
                # re-index offered as the fix failed on the same read.
                aside = self.index_path.with_name(
                    f"{self.index_path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
                try:
                    os.replace(self.index_path, aside)
                    kept = f"The file was kept as {aside.name}."
                except OSError:
                    kept = "The file could not be moved aside and will be replaced."
                logger.error(
                    f"The vector index at {self.index_path} cannot be read ({str(e)[:200]}). {kept} "
                    "Starting an empty one: search is by keyword until the vectors are made again."
                )
                self._index = self._new_index()
                return

            if self.embedding_dim is None and loaded.ntotal:
                self.embedding_dim = int(loaded.d)

            # Refuse a dimension mismatch up front. Without this check, an
            # embedding-model change fails deep inside add_with_ids — after
            # the chunk metadata has already been committed to SQLite. A file
            # holding no vectors has nothing to protect, and only records the
            # model that was configured when it was saved.
            if loaded.d != self.embedding_dim and (self.discard_mismatched_index or not loaded.ntotal):
                logger.warning(
                    f"Starting an empty index in place of the {loaded.d}-dim one "
                    f"({loaded.ntotal} vectors) at {self.index_path}"
                )
                self._index = self._new_index()
                return
            if loaded.d != self.embedding_dim:
                raise RuntimeError(
                    f"FAISS index at {self.index_path} has dimension {loaded.d}, "
                    f"but the configured embedding model produces {self.embedding_dim}. "
                    f"Either restore the previous embedding model or re-index the "
                    f"collection to rebuild the index."
                )

            if isinstance(faiss.downcast_index(loaded), faiss.IndexIDMap2):
                self._index = loaded
                self._drop_orphan_vectors()
            else:
                self._index = self._migrate_legacy_index(loaded)

            total_chunks = self.metadata_store.get_total_chunks()
            logger.info(f"Loaded index with {total_chunks} chunks")
        else:
            logger.info("Creating new FAISS index")
            self._index = self._new_index()
            logger.info("Created new index")

    def _drop_orphan_vectors(self) -> None:
        """Remove vectors whose chunk row is gone.

        A bulk delete commits its rows batch by batch and saves the index once
        at the end, so a crash in between leaves vectors on disk that nothing
        can resolve. They would keep taking result slots from real matches.
        Only runs when the counts already show more vectors than chunks.
        """
        if self._index.ntotal <= self.metadata_store.get_total_chunks():
            return
        vector_ids = faiss.vector_to_array(faiss.downcast_index(self._index).id_map)
        orphans = np.setdiff1d(vector_ids, np.asarray(self.metadata_store.get_all_rowids_ordered(), dtype=np.int64))
        if orphans.size:
            self._index.remove_ids(orphans)
            self._dirty = True
            logger.warning(f"Dropped {orphans.size} vectors left behind by an interrupted delete")

    def _migrate_legacy_index(self, legacy: faiss.Index) -> faiss.Index:
        """Wrap a legacy positional IndexFlatIP into an id-mapped index.

        Legacy indexes stored vectors in chunk-insertion order with a parallel
        embeddings.npy shadow copy. Re-add every vector under its chunk's
        SQLite row id, persist, and drop the now-redundant shadow file.
        """
        logger.info("Migrating legacy FAISS index to id-mapped format")
        row_ids = self.metadata_store.get_all_rowids_ordered()

        if self.embeddings_path.exists():
            vectors = np.load(str(self.embeddings_path)).astype(np.float32)
        elif legacy.ntotal > 0:
            vectors = legacy.reconstruct_n(0, legacy.ntotal)
        else:
            vectors = np.zeros((0, self.embedding_dim), dtype=np.float32)

        n = min(len(row_ids), len(vectors), legacy.ntotal) if legacy.ntotal else min(len(row_ids), len(vectors))
        if n != legacy.ntotal or n != len(row_ids):
            logger.error(
                f"Legacy index migration: index/metadata drift detected "
                f"(index={legacy.ntotal} vectors, metadata={len(row_ids)} chunks, "
                f"embeddings={len(vectors)}). The positional mapping was already "
                f"unreliable for this collection; keeping first {n} as a placeholder. "
                f"Run DocumentIndexer.rebuild_vector_index() (or a collection "
                f"re-index) to restore correct semantic search."
            )

        new_index = self._new_index()
        if n > 0:
            new_index.add_with_ids(vectors[:n], np.asarray(row_ids[:n], dtype=np.int64))

        self._write_index_atomic(new_index)
        if self.embeddings_path.exists():
            try:
                self.embeddings_path.unlink()
                logger.info("Removed legacy embeddings.npy shadow copy")
            except OSError as e:
                logger.warning(f"Could not remove embeddings.npy: {e}")

        logger.info(f"Migrated {n} vectors to id-mapped FAISS index")
        return new_index

    def load(self):
        """Reload the index from disk (public method for external reload)."""
        logger.info("Reloading index from disk...")
        with self._index_lock:
            self._load_or_create_index()

    def close(self):
        """Close the vector store and release resources."""
        logger.info("Closing vector store...")
        # Acquire the index lock so closing cannot race an in-flight FAISS
        # read, write, or save.
        with self._index_lock:
            self._closed = True
            self._index = None
            self.metadata_store = None

    def add_chunks(self, chunks: List[ChunkMetadata], embeddings: Optional[np.ndarray]):
        """
        Add chunks and their embeddings to the index.

        Args:
            chunks: List of ChunkMetadata objects
            embeddings: NumPy array of shape (len(chunks), embedding_dim), or
                None when no embedding model can be reached. The chunks are
                then searchable by keyword, and DocumentIndexer adds their
                vectors from the stored text once a model is available.
        """
        if embeddings is not None and len(chunks) != len(embeddings):
            raise ValueError("Number of chunks must match number of embeddings")

        if len(chunks) == 0:
            return

        # Normalize embeddings for cosine similarity (safe against zero-norm / NaN)
        embeddings_normalized = None
        if embeddings is not None:
            embeddings_normalized = _normalize_vectors(embeddings)

        # Re-indexed chunk_ids get a fresh row id from INSERT OR REPLACE, so
        # evict any existing vectors for them first to avoid orphaned ids.
        with self._index_lock:
            self._dirty = True
            stale = self.metadata_store.get_ids_for_chunk_ids([c.chunk_id for c in chunks])
            if stale:
                self.index.remove_ids(np.asarray(list(stale.values()), dtype=np.int64))

            # Add metadata to SQLite first — its assigned row ids become the FAISS ids
            chunk_dicts = [chunk.model_dump() for chunk in chunks]
            self.metadata_store.add_chunks(chunk_dicts)

            if embeddings_normalized is None:
                self.vectors_pending = True
            else:
                id_by_chunk = self.metadata_store.get_ids_for_chunk_ids(
                    [chunk.chunk_id for chunk in chunks]
                )
                ids = np.asarray([id_by_chunk[chunk.chunk_id] for chunk in chunks], dtype=np.int64)
                self.index.add_with_ids(embeddings_normalized, ids)

        # Add to BM25 index for keyword search
        bm25_docs = [(chunk.chunk_id, chunk.text) for chunk in chunks]
        self.bm25_index.add_documents_batch(bm25_docs)

        # Entity-graph boost: record which entities each chunk mentions so the
        # retriever can pull cross-document matches at query time. Extraction
        # is heuristic (no LLM), cheap, and idempotent — a re-index of the
        # same chunk_id replaces its rows via INSERT OR REPLACE.
        try:
            from services.entity_graph import extract_entities
            registry = self.metadata_store.load_entity_registry() or None
            chunk_entities = {
                chunk.chunk_id: extract_entities(chunk.text, registry=registry)
                for chunk in chunks
            }
            chunk_entities = {cid: ents for cid, ents in chunk_entities.items() if ents}
            if chunk_entities:
                self.metadata_store.add_chunk_entities(chunk_entities)
        except Exception as exc:  # never let indexing fail over the boost
            logger.warning(f"Entity extraction skipped for batch: {exc}")

        logger.info(f"Added {len(chunks)} chunks to index")

    def chunks_without_vectors(self) -> List[int]:
        """Row ids of the chunks that are only searchable by keyword so far."""
        with self._loaded_index_for_reading() as index:
            if index is None:
                return []
            have = faiss.vector_to_array(faiss.downcast_index(index).id_map)
        rows = np.asarray(self.metadata_store.get_all_rowids_ordered(), dtype=np.int64)
        return np.setdiff1d(rows, have).tolist()

    def add_vectors(self, row_ids: List[int], embeddings: np.ndarray) -> None:
        """Give existing chunks their vectors, skipping any deleted meanwhile."""
        normalized = _normalize_vectors(embeddings)
        with self._index_lock:
            present = self.metadata_store.get_chunks_by_rowids(row_ids)
            keep = [i for i, row_id in enumerate(row_ids) if row_id in present]
            if not keep:
                return
            ids = np.asarray([row_ids[i] for i in keep], dtype=np.int64)
            self.index.remove_ids(ids)
            self.index.add_with_ids(normalized[keep], ids)
            self._dirty = True

    def searchable_chunks(self) -> int:
        """How many chunks a search can reach. Keyword-only chunks count too, and
        the count only costs a query while some exist."""
        total_vectors = self.index.ntotal
        return self.metadata_store.get_total_chunks() if self.vectors_pending else total_vectors

    def _top_matches(self, query: np.ndarray, k: int, allowed_ids: Optional[set]):
        """The k most similar vectors, among allowed_ids when given.

        The filter runs inside FAISS. Ranking every vector and discarding the
        rest in Python took a second at a million chunks.
        """
        params = None
        if allowed_ids is not None:
            selector = faiss.IDSelectorBatch(np.fromiter(allowed_ids, dtype=np.int64, count=len(allowed_ids)))
            params = faiss.SearchParameters(sel=selector)
        # Clio searches one query at a time, and OpenMP does not speed that up:
        # it costs each searching thread a team of its own, one per core, spinning
        # while it waits. Parallel searches gained almost nothing until this was
        # capped (see Capacity & scaling in docs/DEPLOYMENT.md). This thread's
        # setting is what counts on Linux, hence here and not once at startup.
        faiss.omp_set_num_threads(1)
        with self._loaded_index_for_scanning() as index:
            return index.search(query, k, params=params)

    def reconstruct_vector(self, row_id: int) -> np.ndarray:
        """The stored vector for one chunk row id. Raises if it has no vector."""
        with self._loaded_index_for_reading() as index:
            return index.reconstruct(row_id)

    def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = 10,
        allowed_chunk_ids: Optional[set] = None,
    ) -> List[SearchResult]:
        """
        Search for similar chunks.

        Args:
            query_embedding: Query embedding vector
            top_k: Number of results to return
            allowed_chunk_ids: Optional set of chunk_ids to restrict results to
                (metadata pre-filter). The top_k *filtered* results are exact:
                FAISS applies the filter as it scans.

        Returns:
            List of SearchResult objects, sorted by similarity (highest first)
        """
        if self.index.ntotal == 0:
            logger.warning("Index is empty, returning no results")
            return []

        # An explicit empty filter set means "nothing matches" — don't search.
        if allowed_chunk_ids is not None and len(allowed_chunk_ids) == 0:
            return []

        # Normalize query for cosine similarity
        query_normalized = _normalize_query(query_embedding)

        # FAISS labels are the chunks' SQLite row ids.
        allowed_ids: Optional[set] = None
        if allowed_chunk_ids is not None:
            allowed_ids = set(
                self.metadata_store.get_ids_for_chunk_ids(allowed_chunk_ids).values()
            )
            if not allowed_ids:
                return []

        with stage_timing.stage("vector_search"):
            similarities, labels = self._top_matches(query_normalized, top_k, allowed_ids)

        # Batch-fetch metadata for just the hits. FAISS pads with -1 when fewer
        # than top_k vectors qualify.
        hits: List[tuple] = [
            (float(similarity), int(row_id))
            for similarity, row_id in zip(similarities[0], labels[0])
            if row_id != -1
        ]

        chunks_by_id = self.metadata_store.get_chunks_by_rowids([rid for _, rid in hits])
        doc_infos = self.metadata_store.get_documents_info(
            {chunk["document_id"] for chunk in chunks_by_id.values()}
        )

        results = []
        for similarity, row_id in hits:
            chunk = chunks_by_id.get(row_id)
            if not chunk:
                logger.warning(f"No metadata found for FAISS id {row_id}")
                continue
            results.append(self._build_search_result(chunk, similarity, doc_infos))

        return results

    def search_hybrid(
        self,
        query: str,
        query_embedding: np.ndarray,
        top_k: int = 10,
        semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
        allowed_chunk_ids: Optional[set] = None,
    ) -> List[SearchResult]:
        """
        Perform hybrid search combining semantic similarity and BM25 keyword matching.

        The final score is: semantic_weight * semantic_score + (1 - semantic_weight) * bm25_score

        Args:
            query: Original query text for BM25
            query_embedding: Query embedding vector for semantic search
            top_k: Number of results to return
            semantic_weight: Weight for semantic scores (0-1), default 0.7
                            Higher = more semantic, Lower = more keyword-focused

        Returns:
            List of SearchResult objects, sorted by combined score (highest first)
        """
        searchable = self.searchable_chunks()
        if searchable == 0:
            logger.warning("Index is empty, returning no results")
            return []

        # An explicit empty filter set means "nothing matches" — don't search.
        if allowed_chunk_ids is not None and len(allowed_chunk_ids) == 0:
            return []

        filtering = allowed_chunk_ids is not None
        allowed_ids: Optional[set] = None
        if filtering:
            allowed_ids = set(
                self.metadata_store.get_ids_for_chunk_ids(allowed_chunk_ids).values()
            )
            if not allowed_ids:
                return []

        # Get more candidates than top_k to allow for re-ranking.
        candidate_limit = min(top_k * 3, searchable)

        # 1. Semantic search — collect (row id, score) pairs first, then
        # batch-fetch metadata for just those. No vectors yet means the chunks
        # were indexed without a model: only the keyword half can match.
        semantic_hits: List[tuple] = []
        vector_limit = min(candidate_limit, self.index.ntotal)
        if vector_limit:
            query_normalized = _normalize_query(query_embedding)
            with stage_timing.stage("vector_search"):
                semantic_sims, semantic_labels = self._top_matches(query_normalized, vector_limit, allowed_ids)
            semantic_hits = [
                (int(row_id), float(similarity))
                for similarity, row_id in zip(semantic_sims[0], semantic_labels[0])
                if row_id != -1
            ]

        chunks_by_id = self.metadata_store.get_chunks_by_rowids([rid for rid, _ in semantic_hits])

        semantic_scores: Dict[str, float] = {}
        chunk_data: Dict[str, dict] = {}
        for row_id, similarity in semantic_hits:
            chunk = chunks_by_id.get(row_id)
            if chunk:
                chunk_id = chunk["chunk_id"]
                semantic_scores[chunk_id] = similarity
                chunk_data[chunk_id] = chunk

        # 2. BM25 keyword search
        # A filter is applied inside the keyword query (B5), so a filtered
        # search costs what the filtered set costs, not the whole collection.
        with stage_timing.stage("keyword_search"):
            bm25_results = self.bm25_index.search(
                query, candidate_limit, allowed_chunk_ids=allowed_chunk_ids if filtering else None)

        # Normalize BM25 scores to 0-1 range
        bm25_scores: Dict[str, float] = {}
        if bm25_results:
            max_bm25 = max(score for _, score in bm25_results)
            if max_bm25 > 0:
                for chunk_id, score in bm25_results:
                    bm25_scores[chunk_id] = score / max_bm25
                # Batch-fetch chunk data for BM25-only matches
                missing = [cid for cid in bm25_scores if cid not in chunk_data]
                chunk_data.update(self.metadata_store.get_chunks_by_chunk_ids(missing))

        # 3. Combine scores
        all_chunk_ids = set(semantic_scores.keys()) | set(bm25_scores.keys())
        if filtering:
            all_chunk_ids &= allowed_chunk_ids
        combined_scores = fuse_scores(semantic_scores, bm25_scores, all_chunk_ids, semantic_weight)

        # 4. Sort by combined score and build results
        sorted_chunks = sorted(combined_scores.items(), key=lambda x: x[1], reverse=True)

        top_chunks = [
            (chunk_data[cid], score) for cid, score in sorted_chunks[:top_k] if cid in chunk_data
        ]
        doc_infos = self.metadata_store.get_documents_info(
            {chunk["document_id"] for chunk, _ in top_chunks}
        )

        results = [
            self._build_search_result(chunk, score, doc_infos)
            for chunk, score in top_chunks
        ]

        logger.info(f"Hybrid search returned {len(results)} results "
                   f"(semantic_weight={semantic_weight})")
        return results

    @staticmethod
    def _build_search_result(
        chunk: dict, score: float, doc_infos: Dict[str, dict]
    ) -> SearchResult:
        """Build a SearchResult from chunk metadata and pre-fetched document info."""
        doc_info = doc_infos.get(chunk["document_id"])
        return SearchResult(
            filename=chunk["filename"],
            page_number=chunk["page_number"],
            text_snippet=chunk["text"],
            similarity_score=score,
            document_id=chunk["document_id"],
            chunk_id=chunk["chunk_id"],
            pdf_url="",  # Populated by the API endpoint
            page_url="",  # Populated by the API endpoint
            source_format=chunk.get("source_format"),
            extraction_method=chunk.get("extraction_method"),
            csv_row_number=chunk.get("csv_row_number"),
            csv_columns=chunk.get("csv_columns"),
            csv_values=chunk.get("csv_values"),
            # Code chunks: the symbol a passage is, so results can say
            # "handler() in router.py, lines 40-72" rather than "page 3".
            language=chunk.get("language"),
            symbol_name=chunk.get("symbol_name"),
            symbol_type=chunk.get("symbol_type"),
            line_start=chunk.get("line_start"),
            line_end=chunk.get("line_end"),
            source_type=doc_info.get("source_type") if doc_info else None,
            source_path=doc_info.get("source_path") if doc_info else None,
            # Document-level override only; the API layer resolves the
            # collection default (it knows which collection it is serving).
            sensitivity=doc_info.get("sensitivity") if doc_info else None,
            # The marking on the source this passage came from, for results
            # to say how the source is marked.
            classification=doc_info.get("classification") if doc_info else None,
            written_at=doc_info.get("upload_timestamp") if doc_info else None,
            written_by=(doc_info.get("written_by") or doc_info.get("uploaded_by")) if doc_info else None,
        )

    def delete_document(self, document_id: str) -> int:
        """
        Delete all chunks belonging to a document.

        The id-mapped index supports in-place removal — no rebuild needed.

        Args:
            document_id: Document ID to delete

        Returns:
            Number of chunks deleted
        """
        return self.delete_documents([document_id])

    def delete_documents(self, document_ids: List[str]) -> int:
        """
        Delete many documents as one operation per store.

        ``remove_ids`` walks the whole index and every commit is a disk sync,
        so a batch costs about what one document does; call this rather than
        delete_document in a loop. The caller decides when to save().

        Args:
            document_ids: Document IDs to delete

        Returns:
            Number of chunks deleted
        """
        # Capture the ids before the metadata rows disappear. Tabular documents
        # (CSV/XLSX) are indexed with zero chunks by design — they must still
        # fall through so their documents row and structured tables are removed.
        row_ids, chunk_ids = self.metadata_store.get_chunk_refs_for_documents(document_ids)
        num_deleted = len(row_ids)
        logger.info(f"Deleting {num_deleted} chunks for {len(document_ids)} document(s)")

        self.bm25_index.remove_chunks(chunk_ids)

        # Delete from metadata (SQLite) — removes chunks and the documents rows
        self.metadata_store.delete_documents(document_ids)

        # Drop any structured tables (CSV/XLSX) created for these documents
        try:
            self.structured_store.delete_documents(document_ids)
        except Exception as e:
            logger.warning(f"Failed to drop structured tables: {e}")

        if row_ids:
            # Remove the vectors in place
            with self._index_lock:
                self._dirty = True
                removed = self.index.remove_ids(np.asarray(row_ids, dtype=np.int64))
            logger.info(f"Removed {removed} vectors from FAISS index")

        return num_deleted

    def list_documents(self) -> List[dict]:
        """
        List all indexed documents with their metadata.

        Returns:
            List of document metadata dictionaries
        """
        return self.metadata_store.list_documents()

    def save(self):
        """Persist the FAISS index to disk (metadata is already in SQLite)."""
        with self._index_lock:
            # Released while idle means the file is already current. Reading it
            # back to write it out again would make every shutdown load every
            # collection into memory.
            if self._index is None:
                return
            # No vectors yet, and a placeholder on disk would claim a dimension.
            if self.embedding_dim is None:
                self._dirty = False
                return
            logger.info(f"Saving FAISS index with {self._index.ntotal} vectors")
            self._write_index_atomic(self._index)
            self._dirty = False
            # Record what produced these vectors next to them, so an export
            # (or a person) can tell which model a query must use.
            if self.embedding_info:
                try:
                    self.metadata_store.set_index_info(
                        {**self.embedding_info, "dimension": int(self.index.d)}
                    )
                except Exception as e:
                    logger.warning(f"Could not record embedding info: {e}")
        logger.info("Index saved successfully")

    def _write_index_atomic(self, index: faiss.Index):
        """Write the FAISS index via temp file + rename.

        A crash mid-write must never leave a truncated faiss.index behind —
        faiss.read_index refuses truncated files, which would make the whole
        collection unopenable.

        The temp name is unique per write: concurrent savers (an upload batch
        and a document delete, say) previously shared one .tmp path, and the
        loser's os.replace raced a FileNotFoundError that took the server down.
        Last rename wins; both renames are complete, valid index files.
        """
        tmp_path = self.index_path.with_suffix(f".index.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            faiss.write_index(index, str(tmp_path))
            os.replace(tmp_path, self.index_path)
        finally:
            # A failed write must not litter the collection dir.
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def get_total_chunks(self) -> int:
        """Get the total number of chunks in the index."""
        return self.metadata_store.get_total_chunks()

    def clear_index(self):
        """Clear all data from the index and metadata store."""
        logger.info("Clearing vector store index and metadata")

        # Create new empty FAISS index
        with self._index_lock:
            self.index = self._new_index()

        # Clear all metadata from database
        self.metadata_store.clear_all()

        # Stored figures belong to the documents just cleared
        try:
            from services import figures

            figures.clear_figures(figures.figures_root(self.metadata_store))
        except Exception as e:
            logger.warning(f"Failed to clear stored figures: {e}")

        # Clear structured tables
        try:
            self.structured_store.clear_all()
        except Exception as e:
            logger.warning(f"Failed to clear structured tables: {e}")

        # Clear BM25 index
        self.bm25_index.clear()

        # Save the empty index
        self.save()

        logger.info("Vector store cleared successfully")

    def get_bm25_stats(self) -> Dict[str, any]:
        """Get BM25 index statistics."""
        return self.bm25_index.get_stats()

