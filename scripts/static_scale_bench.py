#!/usr/bin/env python
"""How big a static export can get before downloading the whole index is
too much (docs/STATIC_SEARCH.md, "How far it scales"; work order E1).

    python scripts/static_scale_bench.py --sizes 10000 50000 200000 --out <scratch folder>

For each size it writes an export in the real format (the writer's own
quantisation and manifest), from generated text of about 800 characters a
passage and random unit vectors of 384 dimensions, then opens it in a
headless Chromium (tests/browser_harness.py) and records:

- the bytes of each file, and gzipped (what a server that compresses sends);
- with the connection throttled (--mbps, --latency-ms; the server here does
  not compress, so this is the worst case), the time from asking to a
  keyword result, and to a result ranked by meaning (a query vector given
  directly, so no model download is in the figure);
- the JavaScript heap once the index is loaded.

No network beyond 127.0.0.1. Prints a table and writes results.json.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import shutil
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WORDS = ("staff leave policy travel expense claim budget report review office equipment checkout return "
         "approval manager team project safety incident training record register payment invoice contract "
         "supplier meeting schedule notice period pension salary overtime remote working hours building "
         "access card visitor guest parking desk room booking laptop password support request form").split()

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>bench</title></head><body>
<script type="module">
import { loadIndex, keywordRank, rank } from './clio-static-search.js'
window.bench = async (query, vector, opts = {}) => {
  const netSince = (startIdx) => {
    const entries = performance.getEntriesByType('resource').slice(startIdx)
    let bytes = 0
    const files = []
    for (const e of entries) {
      bytes += (e.decodedBodySize || e.encodedBodySize || e.transferSize || 0)
      files.push(e.name)
    }
    return { bytes, requests: entries.length, files }
  }
  const r0 = performance.getEntriesByType('resource').length
  const t0 = performance.now()
  const index = await loadIndex('./search/', { verify: false })
  const loaded = performance.now()
  const boot = netSince(r0)

  const r1 = performance.getEntriesByType('resource').length
  const kw = await keywordRank(index, query, { k: 8 })
  const t1 = performance.now()
  const kwNet = netSince(r1)

  // Clear shard cache between keyword and meaning queries so cold-start
  // meaning transfer and latency are measured honestly without keyword overlap.
  if (index.sharded && index.shardCache) index.shardCache.clear()

  const r2 = performance.getEntriesByType('resource').length
  const tSem0 = performance.now()
  const rankOpts = { k: 8 }
  if (opts.nprobe) rankOpts.nprobe = opts.nprobe
  const sem = await rank(index, vector, rankOpts)
  const t2 = performance.now()
  const semNet = netSince(r2)

  window.keep = index
  return {
    load_ms: loaded - t0,
    keyword_ms: t1 - loaded,
    meaning_ms: t2 - tSem0,
    to_keyword_ms: t1 - t0,
    to_meaning_ms: (loaded - t0) + (t2 - tSem0),
    keyword_hits: kw.length,
    meaning_hits: sem.length,
    boot_bytes: boot.bytes,
    boot_requests: boot.requests,
    boot_files: boot.files,
    keyword_shard_bytes: kwNet.bytes,
    keyword_shard_requests: kwNet.requests,
    keyword_files: kwNet.files,
    meaning_shard_bytes: semNet.bytes,
    meaning_shard_requests: semNet.requests,
    meaning_files: semNet.files,
    shards_cached: index.shardCache ? index.shardCache.size : 0,
  }
}
window.ready = true
</script></body></html>
"""


def write_export(folder: Path, n: int, dim: int = 384, per_file: int = 2000, seed: int = 0) -> dict:
    from services.static_export import quantize
    from services.static_export.writer import _manifest_text

    rng = np.random.default_rng(seed)
    data = folder / "search"
    data.mkdir(parents=True, exist_ok=True)
    files = []
    import hashlib

    for start in range(0, n, per_file):
        rows = []
        for i in range(start, min(n, start + per_file)):
            words = rng.choice(WORDS, size=120)
            text = " ".join(words)[:800]
            rows.append(json.dumps({"id": f"d{i // 50:06d}_{i % 50}_0", "document_id": f"d{i // 50:06d}",
                                    "page": 1, "text": text}, separators=(",", ":")))
        name = "passages.json" if n <= per_file else f"passages-{start // per_file + 1:04d}.json"
        raw = ("[\n" + ",\n".join(rows) + "\n]\n").encode()
        (data / name).write_bytes(raw)
        files.append({"file": name, "count": len(rows), "sha256": hashlib.sha256(raw).hexdigest()})
    vectors = rng.standard_normal((n, dim)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    blob, scale = quantize(vectors, "int8")
    (data / "vectors.bin").write_bytes(blob)
    manifest = {"format": "clio-static-search", "version": 1, "exported_at": "2026-11-20T00:00:00+00:00",
                "collection": {"name": f"Bench {n}", "description": ""},
                "embedding": {"model": "all-MiniLM-L6-v2", "dimension": dim, "pooling": "mean", "normalization": "l2",
                              "metric": "inner_product", "query_prefix": "", "search": "meaning",
                              "browser": {"model": "Xenova/all-MiniLM-L6-v2"}, "probe": None},
                "vectors": {"file": "vectors.bin", "count": n, "dimension": dim, "quantization": "int8",
                            "dtype": "int8", "scale": scale, "bytes": len(blob),
                            "sha256": hashlib.sha256(blob).hexdigest()},
                "passages": {"count": n, "fields": ["id", "document_id", "page", "text"], "files": files},
                "documents": [{"id": f"d{d:06d}", "name": f"source-{d}.txt", "title": f"source {d}", "pages": 1,
                               "passages": 50} for d in range(-(-n // 50))]}
    (data / "manifest.json").write_text(_manifest_text(manifest), encoding="utf-8")
    for name in ("clio-common.js", "clio-static-search.js"):
        shutil.copyfile(ROOT / "docs" / "static-search" / name, folder / name)
    (folder / "bench.html").write_text(PAGE, encoding="utf-8")
    sizes = {}
    for p in sorted(data.iterdir()):
        raw = p.read_bytes()
        kind = "vectors" if p.name == "vectors.bin" else ("manifest" if p.name == "manifest.json" else "passages")
        sizes.setdefault(kind, [0, 0])
        sizes[kind][0] += len(raw)
        sizes[kind][1] += len(gzip.compress(raw, 6))
    return {k: {"bytes": v[0], "gzip": v[1]} for k, v in sizes.items()}


def _spherical_kmeans(vectors: np.ndarray, k: int, seed: int = 42,
                      iters: int = 10, batch_size: int = 16384) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic spherical mini-batch k-means in pure NumPy."""
    n, dim = vectors.shape
    rng = np.random.default_rng(seed)
    init_idx = rng.choice(n, size=k, replace=False)
    centroids = vectors[init_idx].astype(np.float32, copy=True)
    norms = np.linalg.norm(centroids, axis=1, keepdims=True)
    centroids /= np.maximum(norms, 1e-12)

    for _ in range(iters):
        if n > batch_size:
            batch = vectors[rng.choice(n, size=batch_size, replace=False)]
        else:
            batch = vectors
        assign = np.argmax(batch @ centroids.T, axis=1)
        sums = np.zeros((k, dim), dtype=np.float32)
        np.add.at(sums, assign, batch)
        counts = np.bincount(assign, minlength=k)
        non_empty = counts > 0
        if np.any(non_empty):
            n_norms = np.linalg.norm(sums[non_empty], axis=1, keepdims=True)
            centroids[non_empty] = sums[non_empty] / np.maximum(n_norms, 1e-12)

    labels = np.empty(n, dtype=np.int32)
    for start in range(0, n, batch_size):
        end = min(n, start + batch_size)
        labels[start:end] = np.argmax(vectors[start:end] @ centroids.T, axis=1)
    return centroids, labels


def _canonical_json_bytes(obj: dict) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def _quantize_int8(matrix: np.ndarray) -> tuple[bytes, float]:
    """Match services.static_export.vectors.quantize(..., 'int8') without pulling in faiss."""
    peak = float(np.abs(matrix).max()) if matrix.size else 0.0
    scale = 127.0 / peak if peak > 0 else 1.0
    return np.clip(np.rint(matrix * scale), -127, 127).astype(np.int8).tobytes(), scale


def write_record_export(folder: Path, n: int, dim: int = 384, passages_per_work: int = 300,
                        seed: int = 0) -> dict:
    """Write a realistic sharded clio-static-record/1 export for scale benchmarking."""
    rng = np.random.default_rng(seed)
    data = folder / "search"
    shards_root = data / "shards"
    shards_root.mkdir(parents=True, exist_ok=True)

    num_works = max(1, math.ceil(n / passages_per_work))
    num_topics = max(4, min(128, max(1, num_works // 2)))

    # Realistic topic centroids so passages within a work cluster coherently.
    topic_vecs = rng.standard_normal((num_topics, dim)).astype(np.float32)
    topic_vecs /= np.linalg.norm(topic_vecs, axis=1, keepdims=True)

    # Vocabulary: common words + per-topic terms (topic 0 carries benchmark query terms).
    common_pool = [w for w in WORDS if w not in {"travel", "expense", "claim"}]
    topic_pools: list[list[str]] = []
    topic0 = ["travel", "expense", "claim", "reimbursement", "mileage", "voucher", "receipt",
              "perdiem", "lodging", "airfare", "itinerary", "finance", "accounting", "audit",
              "policy", "allowance", "receipts", "authorization", "transit", "stipend",
              "thermal", "valve", "monitoring", "calibration", "reactor", "maintenance",
              "digital", "twin", "control", "modernization"]
    topic_pools.append(topic0)
    for t in range(1, num_topics):
        topic_pools.append([f"topic{t:03d}term{j:02d}" for j in range(30)])

    works_list = []
    shard_entries = []
    all_searchable_vecs: list[np.ndarray] = []
    searchable_work_ids: list[str] = []

    global_df: Counter[str] = Counter()
    term_work_scores: dict[str, Counter[str]] = defaultdict(Counter)
    total_passages = 0
    total_searchable = 0
    total_tokens = 0

    for w in range(num_works):
        p_count = min(passages_per_work, n - total_passages)
        if p_count <= 0:
            break
        work_id = f"INL-RPT-22-{w + 1:05d}"
        rendition_id = f"rend-{w + 1:05d}"
        topic_id = w % num_topics
        topic_words = topic_pools[topic_id]
        work_rare = [f"inl", f"rpt", f"w{w + 1:05d}", f"m3lw{w + 1:05d}", f"sys{w + 1:04d}",
                     f"comp{w + 1:04d}", f"rev{w % 4}", f"fy{2020 + (w % 6)}"]

        # Work centroid = topic vector + work-specific offset (scaled by 1/sqrt(dim) for 384D geometry).
        work_centroid = topic_vecs[topic_id] + (0.35 / math.sqrt(dim)) * rng.standard_normal(dim).astype(np.float32)
        work_centroid /= np.linalg.norm(work_centroid)

        # ~15% non-searchable (toc/boilerplate/references), ~85% searchable body passages.
        searchable_flags = [(i % 7 != 0) or p_count < 7 for i in range(p_count)]
        searchable_count = sum(1 for f in searchable_flags if f)

        # Vectorized searchable passage embeddings clustered around the work centroid.
        if searchable_count > 0:
            w_vecs = work_centroid + (0.75 / math.sqrt(dim)) * rng.standard_normal((searchable_count, dim)).astype(np.float32)
            w_vecs /= np.linalg.norm(w_vecs, axis=1, keepdims=True)
        else:
            w_vecs = np.zeros((0, dim), dtype=np.float32)

        all_searchable_vecs.append(w_vecs)
        searchable_work_ids.extend([work_id] * searchable_count)

        # Build word pools for fast sampling per passage (~110 words, ~750 chars).
        n_common = len(common_pool)
        n_topic = len(topic_words)
        n_rare = len(work_rare)

        passages_lines: list[str] = []
        doc_lengths: list[int] = []
        postings: dict[str, list[list[int]]] = defaultdict(list)

        vec_row = 0
        char_cursor = 0
        common_draws = rng.integers(0, n_common, size=(p_count, 35))
        topic_draws = rng.integers(0, n_topic, size=(p_count, 35))
        rare_draws = rng.integers(0, n_rare, size=(p_count, 6))

        for i in range(p_count):
            is_searchable = searchable_flags[i]
            page = (i // 5) + 1
            ordinal = (i % 5) + 1
            pid = f"{work_id}/p{page:02d}/{ordinal:03d}"
            prev_id = f"{work_id}/p{((i - 1) // 5) + 1:02d}/{((i - 1) % 5) + 1:03d}" if i > 0 else None
            next_id = f"{work_id}/p{((i + 1) // 5) + 1:02d}/{((i + 1) % 5) + 1:03d}" if i + 1 < p_count else None

            toks = (
                [work_rare[idx] for idx in rare_draws[i]]
                + [topic_words[idx] for idx in topic_draws[i]]
                + [common_pool[idx] for idx in common_draws[i]]
            )
            text = " ".join(toks)[:800]
            # Trim token list to match sliced text cleanly.
            actual_toks = text.split()
            dl = len(actual_toks)
            doc_lengths.append(dl)

            if is_searchable:
                row_idx = vec_row
                vec_row += 1
                total_tokens += dl
                tf_counts = Counter(actual_toks)
                for term, tf in tf_counts.items():
                    postings[term].append([i, tf])
                    global_df[term] += 1
                    term_work_scores[term][work_id] += tf
            else:
                row_idx = None

            block_type = "body" if is_searchable else ("toc" if i == 0 else "boilerplate")
            rec = {
                "id": pid,
                "work_id": work_id,
                "rendition_id": rendition_id,
                "page_start": page,
                "page_end": page,
                "char_start": char_cursor,
                "char_end": char_cursor + len(text),
                "prev_id": prev_id,
                "next_id": next_id,
                "section_path": [f"Section {topic_id + 1}"],
                "block_type": block_type,
                "searchable": is_searchable,
                "vector_row": row_idx,
                "text": text,
            }
            char_cursor += len(text) + 1
            passages_lines.append(json.dumps(rec, separators=(",", ":"), ensure_ascii=False))

        shard_dir = shards_root / f"w-{work_id}"
        shard_dir.mkdir(parents=True, exist_ok=True)

        passages_raw = ("\n".join(passages_lines) + "\n").encode("utf-8")
        (shard_dir / "passages.jsonl").write_bytes(passages_raw)

        if searchable_count > 0:
            vec_blob, vec_scale = _quantize_int8(w_vecs)
        else:
            vec_blob, vec_scale = b"", 127.0
        (shard_dir / "vectors.bin").write_bytes(vec_blob)

        bm25_obj = {
            "schema": "clio-static-bm25-shard/1",
            "work_id": work_id,
            "doc_lengths": doc_lengths,
            "postings": dict(sorted(postings.items())),
        }
        bm25_raw = _canonical_json_bytes(bm25_obj)
        (shard_dir / "bm25.json").write_bytes(bm25_raw)

        works_list.append({
            "id": work_id,
            "type": "report",
            "role": "report",
            "title": f"Technical Report {w + 1}: Topic {topic_id + 1}",
            "number": work_id.replace("-", "/", 1),
            "pages": max(1, math.ceil(p_count / 5)),
            "canonical_rendition_id": rendition_id,
            "custom": {"fiscal_year": 2020 + (w % 6), "topic_group": f"topic-{topic_id:03d}"},
            "field_status": {"title": "confirmed"},
        })
        shard_entries.append({
            "work_id": work_id,
            "passages_file": f"shards/w-{work_id}/passages.jsonl",
            "passages_sha256": hashlib.sha256(passages_raw).hexdigest(),
            "vectors_file": f"shards/w-{work_id}/vectors.bin",
            "vectors_sha256": hashlib.sha256(vec_blob).hexdigest(),
            "vectors_scale": vec_scale,
            "bm25_file": f"shards/w-{work_id}/bm25.json",
            "bm25_sha256": hashlib.sha256(bm25_raw).hexdigest(),
            "passage_count": p_count,
            "searchable_count": searchable_count,
        })
        total_passages += p_count
        total_searchable += searchable_count

    # Coarse IVF clustering over all searchable passage vectors.
    stacked_vecs = np.vstack(all_searchable_vecs) if all_searchable_vecs else np.zeros((0, dim), dtype=np.float32)
    k_clusters = max(1, min(total_searchable, max(32, min(256, round(math.sqrt(max(total_searchable, 1)) / 2)))))
    centroids, labels = _spherical_kmeans(stacked_vecs, k_clusters, seed=42)
    routing_blob, routing_scale = _quantize_int8(centroids)
    (data / "routing.bin").write_bytes(routing_blob)

    cluster_work_counts: list[Counter[str]] = [Counter() for _ in range(k_clusters)]
    for c_id, w_id in zip(labels.tolist(), searchable_work_ids):
        cluster_work_counts[c_id][w_id] += 1

    cluster_shards = []
    for c_id in range(k_clusters):
        counts = cluster_work_counts[c_id]
        ordered_works = [wid for wid, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        cluster_shards.append({
            "cluster": c_id,
            "work_ids": ordered_works,
            "passage_count": sum(counts.values()),
        })

    avgdl = round(total_tokens / max(total_searchable, 1), 2)
    bm25_terms = {}
    for term, df in sorted(global_df.items()):
        idf = round(math.log(1.0 + (total_searchable - df + 0.5) / (df + 0.5)), 4)
        top_works = [
            wid for wid, _ in sorted(term_work_scores[term].items(), key=lambda kv: (-kv[1], kv[0]))[:12]
        ]
        bm25_terms[term] = [idf, top_works]
    bm25_vocab_obj = {
        "schema": "clio-static-bm25-vocab/1",
        "doc_count": total_searchable,
        "avgdl": avgdl,
        "k1": 1.5,
        "b": 0.75,
        "terms": bm25_terms,
    }
    bm25_vocab_raw = _canonical_json_bytes(bm25_vocab_obj)
    (data / "bm25-vocab.json").write_bytes(bm25_vocab_raw)

    routing_obj = {
        "schema": "clio-static-routing/1",
        "method": "ivf_flat",
        "clusters": k_clusters,
        "dimension": dim,
        "dtype": "int8",
        "scale": routing_scale,
        "default_nprobe": 8,
        "centroids_file": "routing.bin",
        "cluster_shards": cluster_shards,
        "bm25": {
            "enabled": True,
            "vocab_file": "bm25-vocab.json",
            "doc_count": total_searchable,
            "avgdl": avgdl,
        },
    }
    routing_raw = _canonical_json_bytes(routing_obj)
    (data / "routing.json").write_bytes(routing_raw)

    works_obj = {
        "schema": "clio-static-works/1",
        "custom_schema": {"fiscal_year": {"type": "integer"}, "topic_group": {"type": "string"}},
        "works": works_list,
    }
    works_raw = _canonical_json_bytes(works_obj)
    (data / "works.json").write_bytes(works_raw)

    manifest_obj = {
        "format": "clio-static-record",
        "version": 1,
        "collection": {"id": f"bench-{n}", "name": f"Bench Record {n}", "description": ""},
        "embedding": {
            "model": "BAAI/bge-small-en-v1.5",
            "dimension": dim,
            "pooling": "cls",
            "normalization": "l2",
            "query_prefix": "",
            "browser": {"model": "Xenova/bge-small-en-v1.5", "dtype": "fp16", "probe_tolerance": 0.999},
            "probe": None,
        },
        "counts": {
            "works": len(works_list),
            "renditions": len(works_list),
            "passages": total_passages,
            "searchable_passages": total_searchable,
            "shards": len(shard_entries),
        },
        "files": {
            "works": {"file": "works.json", "bytes": len(works_raw),
                      "sha256": hashlib.sha256(works_raw).hexdigest()},
            "routing": {"file": "routing.json", "bytes": len(routing_raw),
                        "sha256": hashlib.sha256(routing_raw).hexdigest()},
            "routing_vectors": {"file": "routing.bin", "bytes": len(routing_blob),
                                "sha256": hashlib.sha256(routing_blob).hexdigest()},
            "bm25_vocab": {"file": "bm25-vocab.json", "bytes": len(bm25_vocab_raw),
                           "sha256": hashlib.sha256(bm25_vocab_raw).hexdigest()},
        },
        "shards": sorted(shard_entries, key=lambda s: s["work_id"]),
    }
    manifest_raw = _canonical_json_bytes(manifest_obj)
    (data / "manifest.json").write_bytes(manifest_raw)

    for name in ("clio-common.js", "clio-static-search.js"):
        shutil.copyfile(ROOT / "docs" / "static-search" / name, folder / name)
    (folder / "bench.html").write_text(PAGE, encoding="utf-8")

    sizes: dict[str, list[int]] = {}
    boot_names = {"manifest.json", "works.json", "routing.json", "routing.bin", "bm25-vocab.json"}
    for p in sorted(data.rglob("*")):
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if p.parent == data and p.name in boot_names:
            kind = "boot"
        elif p.name == "passages.jsonl":
            kind = "shard_passages"
        elif p.name == "vectors.bin":
            kind = "shard_vectors"
        elif p.name == "bm25.json":
            kind = "shard_bm25"
        else:
            kind = "other"
        sizes.setdefault(kind, [0, 0])
        sizes[kind][0] += len(raw)
        sizes[kind][1] += len(gzip.compress(raw, 6))
    return {k: {"bytes": v[0], "gzip": v[1]} for k, v in sizes.items()}


def _sum_url_gzip(folder: Path, urls: list[str]) -> tuple[int, int]:
    raw_total = 0
    gz_total = 0
    for u in urls:
        rel = urlparse(u).path.lstrip("/")
        path = folder / rel
        if path.is_file():
            data = path.read_bytes()
            raw_total += len(data)
            gz_total += len(gzip.compress(data, 6))
    return raw_total, gz_total


def measure(folder: Path, mbps: float, latency_ms: float, *, nprobe: int = 8) -> dict:
    from tests.browser_harness import chromium, static_server

    vector = np.random.default_rng(1).standard_normal(384).tolist()
    with static_server(folder) as server, chromium() as browser:
        page = browser.page()
        page.goto(server.url("bench.html"))
        page.wait_for("window.ready === true")
        page.throttle(latency_ms=latency_ms, down_bytes_per_s=mbps * 1e6 / 8)
        started = time.time()
        opts = json.dumps({"nprobe": nprobe})
        result = page.eval(f"bench('travel expense claim', {json.dumps(vector)}, {opts})", timeout=3600)
        result["wall_s"] = round(time.time() - started, 1)
        heap = page.send("Runtime.getHeapUsage")
        result["heap_mb"] = round(heap.get("usedSize", 0) / 1e6, 1)
        page.close()

    for prefix, key in (("boot", "boot_files"), ("keyword_shard", "keyword_files"), ("meaning_shard", "meaning_files")):
        files = result.pop(key, [])
        raw_b, gz_b = _sum_url_gzip(folder, files)
        if raw_b:
            result[f"{prefix}_bytes"] = raw_b
        result[f"{prefix}_gzip_bytes"] = gz_b
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--format", dest="fmt", choices=("search", "record"), default="search",
                        help="export format to benchmark: flat search (v1) or sharded record (v2)")
    parser.add_argument("--sizes", type=int, nargs="+", default=[10000, 50000, 200000])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mbps", type=float, default=20.0, help="throttled download, megabits a second")
    parser.add_argument("--latency-ms", type=float, default=40.0)
    parser.add_argument("--passages-per-work", type=int, default=300,
                        help="passages per work shard when --format record")
    parser.add_argument("--nprobe", type=int, default=8,
                        help="IVF clusters to probe per query when --format record")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    results = []
    for n in args.sizes:
        folder = args.out / f"bench-{args.fmt}-{n}" if args.fmt != "search" else args.out / f"bench-{n}"
        shutil.rmtree(folder, ignore_errors=True)
        if args.fmt == "record":
            sizes = write_record_export(folder, n, passages_per_work=args.passages_per_work)
        else:
            sizes = write_export(folder, n)
        timing = measure(folder, args.mbps, args.latency_ms, nprobe=args.nprobe)
        results.append({"format": args.fmt, "passages": n, "sizes": sizes, **timing})
        total = sum(s["bytes"] for s in sizes.values()) / 1e6
        gz = sum(s["gzip"] for s in sizes.values()) / 1e6
        if args.fmt == "record":
            boot_mb = timing["boot_bytes"] / 1e6
            boot_gz = timing["boot_gzip_bytes"] / 1e6
            kw_mb = timing["keyword_shard_bytes"] / 1e6
            kw_gz = timing["keyword_shard_gzip_bytes"] / 1e6
            sem_mb = timing["meaning_shard_bytes"] / 1e6
            sem_gz = timing["meaning_shard_gzip_bytes"] / 1e6
            print(f"{n:>7} passages [record]: {total:6.1f} MB on disk ({gz:5.1f} MB gz) | "
                  f"boot {boot_mb:.2f} MB ({boot_gz:.2f} gz) | "
                  f"kw shards {kw_mb:.2f} MB ({kw_gz:.2f} gz, {timing['keyword_shard_requests']} req) | "
                  f"sem shards {sem_mb:.2f} MB ({sem_gz:.2f} gz, {timing['meaning_shard_requests']} req) | "
                  f"at {args.mbps:g} Mbit/s: 1st kw {timing['to_keyword_ms'] / 1000:5.2f} s, "
                  f"1st meaning {timing['to_meaning_ms'] / 1000:5.2f} s | heap {timing['heap_mb']} MB",
                  flush=True)
        else:
            print(f"{n:>7} passages: {total:7.1f} MB ({gz:6.1f} MB gzipped); at {args.mbps:g} Mbit/s, first keyword "
                  f"result {timing['to_keyword_ms'] / 1000:6.1f} s, by meaning {timing['to_meaning_ms'] / 1000:6.1f} s "
                  f"(ranking {timing['meaning_ms']:.0f} ms); heap {timing['heap_mb']} MB", flush=True)
    (args.out / "results.json").write_text(
        json.dumps({"format": args.fmt, "mbps": args.mbps, "latency_ms": args.latency_ms,
                    "results": results}, indent=2),
        encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
