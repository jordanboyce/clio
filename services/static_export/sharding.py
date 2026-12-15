"""Work-grouped sharding, coarse IVF routing index, and sharded BM25 for v2.

Writes:
- ``shards/w-<work_id>/passages.jsonl`` (zero-overlap structured passages)
- ``shards/w-<work_id>/vectors.bin`` (int8 vectors for searchable passages only)
- ``shards/w-<work_id>/bm25.json`` (compact per-work term postings)
- ``routing.json`` + ``routing.bin`` (deterministic IVF centroids + cluster->work map)
- ``bm25-vocab.json`` (global IDF + top-12 posting work_ids per term for instant
  exact-identifier routing in the browser)

Deterministic: fixed RNG seed (42), sorted keys, LF endings, zero timestamps.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from services.static_export.vectors import quantize

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-_/][a-z0-9]+)*", re.I)
_STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "its", "can", "will", "may", "into",
    "over", "such", "also", "than", "then", "when", "where", "which", "their",
    "there", "these", "those", "been", "being", "about", "after", "before",
    "between", "under", "within", "through", "during", "each", "other", "more",
})
KMEANS_SEED = 42
MAX_POSTING_WORKS_PER_TERM = 16


def tokenize(text: str) -> List[str]:
    """Extract normalized search tokens, keeping both joined and split identifiers."""
    tokens: List[str] = []
    for raw in _TOKEN_RE.findall((text or "").lower()):
        if len(raw) < 2 or raw in _STOPWORDS:
            continue
        tokens.append(raw)
        if "-" in raw or "/" in raw or "_" in raw:
            for part in re.split(r"[-_/]+", raw):
                if len(part) >= 2 and part not in _STOPWORDS:
                    tokens.append(part)
    return tokens


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _deterministic_kmeans(vectors: np.ndarray, k: int, iterations: int = 12) -> Tuple[np.ndarray, np.ndarray]:
    """Pure-NumPy deterministic spherical k-means (cosine/inner-product)."""
    n, d = vectors.shape
    k = max(1, min(k, n))
    rng = np.random.default_rng(KMEANS_SEED)
    # Deterministic evenly spaced + seeded selection for stability
    if k == n:
        centroids = vectors.copy()
        labels = np.arange(n, dtype=np.int32)
        return centroids, labels
    init_idx = rng.choice(n, size=k, replace=False)
    centroids = vectors[init_idx].astype(np.float32, copy=True)
    norms = np.linalg.norm(centroids, axis=1, keepdims=True)
    centroids /= np.where(norms > 0, norms, 1.0)

    labels = np.zeros(n, dtype=np.int32)
    batch = 4096
    for _ in range(iterations):
        # Assign in chunks to keep peak RAM modest even at 200k passages.
        for start in range(0, n, batch):
            end = min(n, start + batch)
            sims = vectors[start:end] @ centroids.T
            labels[start:end] = np.argmax(sims, axis=1)
        new_c = np.zeros((k, d), dtype=np.float32)
        counts = np.bincount(labels, minlength=k)
        np.add.at(new_c, labels, vectors)
        empty = counts == 0
        if np.any(empty):
            # Re-seed empty clusters deterministically from furthest points
            fallback = np.arange(k, dtype=np.int32) % n
            new_c[empty] = vectors[fallback[empty]]
        norms = np.linalg.norm(new_c, axis=1, keepdims=True)
        centroids = new_c / np.where(norms > 0, norms, 1.0)
    return centroids, labels


def _public_passage(p: Dict[str, Any]) -> Dict[str, Any]:
    """Strip internal build-only keys before serializing into passages.jsonl."""
    return {
        "id": p["id"],
        "work_id": p["work_id"],
        "rendition_id": p["rendition_id"],
        "page_start": p["page_start"],
        "page_end": p["page_end"],
        "char_start": p["char_start"],
        "char_end": p["char_end"],
        "prev_id": p["prev_id"],
        "next_id": p["next_id"],
        "section_path": p["section_path"],
        "block_type": p["block_type"],
        "quality": p["quality"],
        "language": p["language"],
        "searchable": p["searchable"],
        "vector_row": p["vector_row"],
        "text": p["text"],
    }


def write_work_shards_and_routing(
    out_dir: Path,
    passages_by_work: Dict[str, List[Dict[str, Any]]],
    *,
    matrix: Optional[np.ndarray] = None,
    dimension: int = 0,
    semantic: bool = True,
    written: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    """Write per-work shards, coarse IVF routing index, and compact BM25 vocab."""
    shards_manifest: List[Dict[str, Any]] = []
    all_searchable_vecs: List[np.ndarray] = []
    all_searchable_wids: List[str] = []

    global_df: Counter = Counter()
    term_work_tf: Dict[str, Counter] = defaultdict(Counter)
    total_searchable_docs = 0
    total_doc_len = 0

    for wid in sorted(passages_by_work.keys()):
        plist = passages_by_work[wid]
        shard_rel = f"shards/w-{wid}"
        shard_dir = out_dir / shard_rel
        shard_dir.mkdir(parents=True, exist_ok=True)

        work_vecs: List[np.ndarray] = []
        bm25_lengths: List[int] = []
        bm25_terms: Dict[str, List[List[int]]] = defaultdict(list)
        searchable_count = 0

        for local_idx, p in enumerate(plist):
            if p["searchable"]:
                toks = tokenize(p["text"])
                bm25_lengths.append(len(toks))
                total_searchable_docs += 1
                total_doc_len += len(toks)
                tf_counts = Counter(toks)
                for term, tf in sorted(tf_counts.items()):
                    bm25_terms[term].append([local_idx, tf])
                    global_df[term] += 1
                    term_work_tf[term][wid] += tf
                if semantic and matrix is not None and p.get("source_vector_row") is not None:
                    p["vector_row"] = len(work_vecs)
                    vec = matrix[int(p["source_vector_row"])]
                    work_vecs.append(vec)
                    all_searchable_vecs.append(vec)
                    all_searchable_wids.append(wid)
                else:
                    p["vector_row"] = None
                searchable_count += 1
            else:
                bm25_lengths.append(0)
                p["vector_row"] = None

        # 1. passages.jsonl (deterministic, one JSON per line)
        lines = [
            json.dumps(_public_passage(p), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            for p in plist
        ]
        passages_bytes = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
        p_path = shard_dir / "passages.jsonl"
        p_path.write_bytes(passages_bytes)
        if written is not None:
            written.append(p_path)

        # 2. vectors.bin (searchable passages only)
        vec_file: Optional[str] = None
        vec_sha: Optional[str] = None
        vec_scale: Optional[float] = None
        vec_bytes_len = 0
        if semantic and work_vecs:
            w_mat = np.vstack(work_vecs).astype(np.float32)
            v_blob, scale = quantize(w_mat, "int8")
            v_path = shard_dir / "vectors.bin"
            v_path.write_bytes(v_blob)
            if written is not None:
                written.append(v_path)
            vec_file = f"{shard_rel}/vectors.bin"
            vec_sha = _sha256_bytes(v_blob)
            vec_scale = scale
            vec_bytes_len = len(v_blob)

        # 3. bm25.json (compact per-work postings)
        bm25_payload = {
            "k1": 1.5,
            "b": 0.75,
            "lengths": bm25_lengths,
            "terms": dict(sorted(bm25_terms.items())),
        }
        bm25_bytes = (json.dumps(bm25_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        b_path = shard_dir / "bm25.json"
        b_path.write_bytes(bm25_bytes)
        if written is not None:
            written.append(b_path)

        shards_manifest.append({
            "work_id": wid,
            "passages_file": f"{shard_rel}/passages.jsonl",
            "passages_bytes": len(passages_bytes),
            "passages_sha256": _sha256_bytes(passages_bytes),
            "vectors_file": vec_file,
            "vectors_bytes": vec_bytes_len,
            "vectors_sha256": vec_sha,
            "vectors_scale": vec_scale,
            "bm25_file": f"{shard_rel}/bm25.json",
            "bm25_bytes": len(bm25_bytes),
            "bm25_sha256": _sha256_bytes(bm25_bytes),
            "passage_count": len(plist),
            "searchable_count": searchable_count,
        })

    # 4. Global compact BM25 vocabulary for fast browser shard routing
    avgdl = round(total_doc_len / max(1, total_searchable_docs), 2)
    idf_map: Dict[str, float] = {}
    postings_map: Dict[str, List[str]] = {}
    # Keep terms appearing in <= 60% of works (or all terms for small collections)
    work_count = max(1, len(passages_by_work))
    for term, df in sorted(global_df.items()):
        w_counts = term_work_tf[term]
        if work_count >= 10 and len(w_counts) > int(work_count * 0.75) and not re.search(r"\d", term):
            continue
        idf = math.log(1.0 + (total_searchable_docs - df + 0.5) / (df + 0.5))
        idf_map[term] = round(idf, 4)
        top_works = [w for w, _c in sorted(w_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_POSTING_WORKS_PER_TERM]]
        postings_map[term] = top_works

    vocab_payload = {
        "schema": "clio-static-bm25-vocab/1",
        "doc_count": total_searchable_docs,
        "avgdl": avgdl,
        "idf": idf_map,
        "postings": postings_map,
    }
    vocab_bytes = (json.dumps(vocab_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    vocab_path = out_dir / "bm25-vocab.json"
    vocab_path.write_bytes(vocab_bytes)
    if written is not None:
        written.append(vocab_path)

    # 5. Coarse IVF routing index (`routing.json` + `routing.bin`)
    routing_bin_meta: Optional[Dict[str, Any]] = None
    cluster_shards: List[Dict[str, Any]] = []
    clusters = 0
    r_scale = 127.0
    if semantic and all_searchable_vecs:
        stacked = np.vstack(all_searchable_vecs).astype(np.float32)
        n_vecs, dim = stacked.shape
        clusters = max(1, min(256, max(8, int(round(math.sqrt(n_vecs) / 2.0)))))
        clusters = min(clusters, n_vecs)
        centroids, labels = _deterministic_kmeans(stacked, clusters)
        r_blob, r_scale = quantize(centroids, "int8")
        r_bin_path = out_dir / "routing.bin"
        r_bin_path.write_bytes(r_blob)
        if written is not None:
            written.append(r_bin_path)
        routing_bin_meta = {
            "file": "routing.bin",
            "bytes": len(r_blob),
            "sha256": _sha256_bytes(r_blob),
        }
        # Map each cluster -> sorted work_ids by descending passage count in that cluster
        by_cluster: Dict[int, Counter] = defaultdict(Counter)
        for idx, cid in enumerate(labels.tolist()):
            by_cluster[cid][all_searchable_wids[idx]] += 1
        for cid in range(clusters):
            wc = by_cluster.get(cid, Counter())
            ordered_wids = [w for w, _cnt in sorted(wc.items(), key=lambda kv: (-kv[1], kv[0]))]
            cluster_shards.append({
                "cluster": cid,
                "work_ids": ordered_wids,
                "passage_count": sum(wc.values()),
            })
        dimension = dim

    routing_payload = {
        "schema": "clio-static-routing/1",
        "method": "ivf_flat" if routing_bin_meta else "bm25_only",
        "clusters": clusters,
        "dimension": dimension if routing_bin_meta else 0,
        "dtype": "int8" if routing_bin_meta else None,
        "scale": r_scale if routing_bin_meta else None,
        "default_nprobe": min(8, max(1, clusters)) if clusters else 0,
        "centroids_file": "routing.bin" if routing_bin_meta else None,
        "cluster_shards": cluster_shards,
        "bm25": {
            "enabled": True,
            "vocab_file": "bm25-vocab.json",
            "doc_count": total_searchable_docs,
            "avgdl": avgdl,
        },
    }
    routing_bytes = (json.dumps(routing_payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    routing_path = out_dir / "routing.json"
    routing_path.write_bytes(routing_bytes)
    if written is not None:
        written.append(routing_path)

    return {
        "shards": shards_manifest,
        "routing": {"file": "routing.json", "bytes": len(routing_bytes), "sha256": _sha256_bytes(routing_bytes)},
        "routing_vectors": routing_bin_meta,
        "bm25_vocab": {"file": "bm25-vocab.json", "bytes": len(vocab_bytes), "sha256": _sha256_bytes(vocab_bytes)},
        "searchable_passages": total_searchable_docs,
    }
