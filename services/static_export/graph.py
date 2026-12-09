"""Knowledge graph addition for static website exports (``include=graph``).

Writes ``graph.json`` strictly from the exported sources, passages, vectors,
and (when present) research records for those exported sources alone. Nothing
from a held or non-public source ever appears in any node, edge, count, or
community.

Three lenses are produced in one deterministic JSON file (no timestamps):
- ``sources``: every exported source with citation links (when present),
  semantic similarity links (computed from mean-pooled exported passage
  vectors), or shared-concept fallback links, plus communities and PageRank.
- ``concepts``: key extracted terms and acronyms from the exported passages
  and their co-occurrence links across sources and passages.
- ``people``: co-authorship network when exported papers carry author metadata.

Every node includes deterministic 2D coordinates ``(x, y)`` in ``[0.06, 0.94]``
so static sites and external tools can render the graph immediately with zero
layout jitter, or run their own layout on the raw nodes and edges.
"""

from __future__ import annotations

import json
import logging
import math
from collections import Counter, defaultdict
from itertools import combinations
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import networkx as nx
import numpy as np

from services.static_export import terms
from services.static_export.additions import Addition, ExportContext, register

logger = logging.getLogger(__name__)

FILE = "graph.json"
SCHEMA = "clio-static-graph/1"
MAX_CONCEPTS = 80
MAX_CONCEPT_EDGES = 240
MAX_SIMILAR_PER_SOURCE = 3
SIMILAR_MIN_COSINE = 0.35
SHARED_TERM_MIN = 2
LAYOUT_SEED = 42


def _deterministic_layout(node_ids: Sequence[str], edges: Sequence[Dict[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """Stable 2D coordinates in [0.06, 0.94] for any node/edge list."""
    ids = list(node_ids)
    n = len(ids)
    if n == 0:
        return {}
    if n == 1:
        return {ids[0]: (0.5, 0.5)}

    G = nx.Graph()
    for nid in ids:
        G.add_node(nid)
    for e in edges:
        u, v = e.get("source"), e.get("target")
        if u in G and v in G and u != v:
            w = float(e.get("weight") or 1.0)
            if G.has_edge(u, v):
                G[u][v]["weight"] = max(G[u][v]["weight"], w)
            else:
                G.add_edge(u, v, weight=w)

    # Start from a deterministic circle so even disconnected components spread evenly.
    init = {}
    for i, nid in enumerate(ids):
        angle = (2.0 * math.pi * i) / n - math.pi / 2.0
        init[nid] = (math.cos(angle), math.sin(angle))

    if G.number_of_edges() == 0:
        pos = init
    else:
        pos = nx.spring_layout(
            G,
            pos=init,
            k=1.6 / math.sqrt(n),
            iterations=60,
            weight="weight",
            seed=LAYOUT_SEED,
        )

    xs = [float(pos[nid][0]) for nid in ids]
    ys = [float(pos[nid][1]) for nid in ids]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = (max_x - min_x) or 1.0
    span_y = (max_y - min_y) or 1.0

    coords: Dict[str, Tuple[float, float]] = {}
    for nid in ids:
        nx_val = 0.08 + 0.84 * ((float(pos[nid][0]) - min_x) / span_x) if max_x != min_x else 0.5
        ny_val = 0.08 + 0.84 * ((float(pos[nid][1]) - min_y) / span_y) if max_y != min_y else 0.5
        coords[nid] = (round(nx_val, 4), round(ny_val, 4))
    return coords


def _communities_and_metrics(
    node_ids: Sequence[str],
    edges: Sequence[Dict[str, Any]],
    labels: Dict[str, str],
) -> Tuple[Dict[str, int], Dict[str, float], Dict[str, int], List[Dict[str, Any]]]:
    """Community id, PageRank, degree, and community summaries."""
    from services.research import network

    G = nx.Graph()
    for nid in node_ids:
        G.add_node(nid)
    for e in edges:
        u, v = e.get("source"), e.get("target")
        if u in G and v in G and u != v:
            w = float(e.get("weight") or 1.0)
            if G.has_edge(u, v):
                G[u][v]["weight"] += w
            else:
                G.add_edge(u, v, weight=w)

    degrees = {nid: int(G.degree(nid)) for nid in node_ids}
    pr = network.pagerank(G) if G.number_of_nodes() else {}
    groups, _mod = network.communities(G) if G.number_of_edges() else ([], 0.0)

    comm_of: Dict[str, int] = {}
    comm_list: List[Dict[str, Any]] = []
    if groups:
        # Sort groups stably by size desc, then lowest member id.
        ordered = sorted((sorted(str(m) for m in g) for g in groups), key=lambda g: (-len(g), g[0]))
        for idx, members in enumerate(ordered):
            for m in members:
                comm_of[m] = idx
            top = sorted(members, key=lambda m: (-degrees.get(m, 0), -pr.get(m, 0.0), m))[:3]
            comm_list.append({
                "id": idx,
                "label": ", ".join(labels.get(m, m) for m in top[:2]),
                "size": len(members),
                "members": members,
            })
    else:
        for nid in node_ids:
            comm_of[nid] = 0
        if node_ids:
            comm_list.append({
                "id": 0,
                "label": labels.get(node_ids[0], "Collection"),
                "size": len(node_ids),
                "members": list(node_ids),
            })

    return comm_of, {nid: round(float(pr.get(nid, 0.0)), 5) for nid in node_ids}, degrees, comm_list


def _load_exported_research(
    conn,
    exported_ids: Sequence[str],
) -> Tuple[Dict[str, Dict[str, Any]], List[Tuple[str, str]]]:
    """Read research papers and intra-export citation edges strictly for ``exported_ids``."""
    if not exported_ids:
        return {}, []
    try:
        from services.research.store import ResearchStore

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "research_papers" not in tables:
            return {}, []
        papers: Dict[str, Dict[str, Any]] = {}
        id_set = set(exported_ids)
        for start in range(0, len(exported_ids), 500):
            batch = list(exported_ids[start:start + 500])
            marks = ",".join("?" for _ in batch)
            for row in conn.execute(f"SELECT * FROM research_papers WHERE document_id IN ({marks})", batch):
                papers[row["document_id"]] = ResearchStore._paper_row(row)

        citation_pairs: List[Tuple[str, str]] = []
        if "research_citations" in tables:
            seen = set()
            for start in range(0, len(exported_ids), 500):
                batch = list(exported_ids[start:start + 500])
                marks = ",".join("?" for _ in batch)
                for row in conn.execute(
                    f"SELECT source_document_id, target_document_id FROM research_citations "
                    f"WHERE source_document_id IN ({marks}) AND target_document_id IN ({marks})",
                    batch + batch,
                ):
                    u, v = row[0], row[1]
                    if u in id_set and v in id_set and u != v and (u, v) not in seen:
                        seen.add((u, v))
                        citation_pairs.append((u, v))
            citation_pairs.sort()
        return papers, citation_pairs
    except Exception as e:  # noqa: BLE001 - research tables are optional
        logger.debug(f"Static graph: research metadata unavailable: {e}")
        return {}, []


def _semantic_source_edges(
    documents: List[Dict[str, Any]],
    passages: List[Dict[str, Any]],
    vectors: Any,
    existing_pairs: set,
) -> List[Dict[str, Any]]:
    """Connect sources by cosine similarity of their mean-pooled passage vectors."""
    if vectors is None or len(documents) < 2 or not passages:
        return []
    mat = np.asarray(vectors, dtype=np.float32)
    if mat.ndim != 2 or mat.shape[0] != len(passages) or mat.shape[1] == 0:
        return []

    doc_order = [d["id"] for d in documents]
    doc_index = {did: i for i, did in enumerate(doc_order)}
    dim = mat.shape[1]
    sums = np.zeros((len(doc_order), dim), dtype=np.float32)
    counts = np.zeros(len(doc_order), dtype=np.int32)
    for row_idx, p in enumerate(passages):
        di = doc_index.get(p["document_id"])
        if di is not None:
            sums[di] += mat[row_idx]
            counts[di] += 1

    valid = counts > 0
    if int(valid.sum()) < 2:
        return []
    means = np.zeros_like(sums)
    means[valid] = sums[valid] / counts[valid, None]
    norms = np.linalg.norm(means, axis=1, keepdims=True)
    means = means / np.where(norms == 0, 1.0, norms)
    sim = means @ means.T
    np.fill_diagonal(sim, -1.0)

    best_undirected: Dict[Tuple[str, str], float] = {}
    for i, did in enumerate(doc_order):
        if not valid[i]:
            continue
        row_scores = sim[i]
        candidates = sorted(
            ((float(row_scores[j]), doc_order[j]) for j in range(len(doc_order))
             if j != i and valid[j] and float(row_scores[j]) >= SIMILAR_MIN_COSINE),
            key=lambda kv: (-kv[0], kv[1]),
        )[:MAX_SIMILAR_PER_SOURCE]
        for score, other in candidates:
            pair = (did, other) if did < other else (other, did)
            if pair in existing_pairs or (pair[1], pair[0]) in existing_pairs:
                continue
            if score > best_undirected.get(pair, -1.0):
                best_undirected[pair] = score

    return [
        {"source": u, "target": v, "kind": "similar", "weight": round(score, 4)}
        for (u, v), score in sorted(best_undirected.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def _shared_term_source_edges(
    documents: List[Dict[str, Any]],
    doc_terms: Dict[str, set],
    existing_pairs: set,
) -> List[Dict[str, Any]]:
    """Fallback edges for keyword-only collections: connect sources sharing key concepts."""
    doc_ids = [d["id"] for d in documents if doc_terms.get(d["id"])]
    edges: List[Dict[str, Any]] = []
    for u, v in combinations(doc_ids, 2):
        if (u, v) in existing_pairs or (v, u) in existing_pairs:
            continue
        shared = doc_terms[u] & doc_terms[v]
        if len(shared) >= SHARED_TERM_MIN:
            union = len(doc_terms[u] | doc_terms[v]) or 1
            edges.append({
                "source": u,
                "target": v,
                "kind": "shared_terms",
                "weight": round(len(shared) / union, 4),
                "shared": len(shared),
            })
    edges.sort(key=lambda e: (-e["shared"], -e["weight"], e["source"], e["target"]))
    return edges[: max(len(documents) * 3, 24)]


def build_graph_payload(
    *,
    collection: Dict[str, Any],
    documents: List[Dict[str, Any]],
    passages: List[Dict[str, Any]],
    vectors: Any = None,
    conn=None,
) -> Dict[str, Any]:
    """Assemble the deterministic static knowledge graph from already-gated data."""
    doc_ids = [d["id"] for d in documents]
    doc_map = {d["id"]: d for d in documents}
    papers, citation_pairs = _load_exported_research(conn, doc_ids) if conn is not None else ({}, [])

    # ── Concepts (extracted strictly from exported passages) ────────────────
    where, forms = terms.collect(passages)
    ranked_terms = terms.choose(where, len(passages))[:MAX_CONCEPTS]
    term_labels = {t: terms.display(forms[t]) for t in ranked_terms}
    term_docs: Dict[str, List[str]] = {}
    doc_terms: Dict[str, set] = defaultdict(set)
    passage_terms: Dict[int, List[str]] = defaultdict(list)

    for t in ranked_terms:
        dids = sorted({passages[i]["document_id"] for i in where[t] if passages[i]["document_id"] in doc_map})
        term_docs[t] = dids
        for did in dids:
            doc_terms[did].add(t)
        for i in where[t]:
            passage_terms[i].append(t)

    # ── Sources lens ────────────────────────────────────────────────────────
    source_edges: List[Dict[str, Any]] = []
    existing_pairs: set = set()
    for u, v in citation_pairs:
        source_edges.append({"source": u, "target": v, "kind": "cites", "weight": 1.0})
        existing_pairs.add((u, v))
    semantic_edges = _semantic_source_edges(documents, passages, vectors, existing_pairs)
    source_edges.extend(semantic_edges)
    for e in semantic_edges:
        existing_pairs.add((e["source"], e["target"]))
    if not source_edges and len(documents) >= 2:
        source_edges.extend(_shared_term_source_edges(documents, doc_terms, existing_pairs))

    source_labels = {d["id"]: d.get("title") or d.get("name") or d["id"] for d in documents}
    src_comm, src_pr, src_deg, src_comms = _communities_and_metrics(doc_ids, source_edges, source_labels)
    src_pos = _deterministic_layout(doc_ids, source_edges)

    cited_by_counts: Counter = Counter(v for _, v in citation_pairs)
    cites_counts: Counter = Counter(u for u, _ in citation_pairs)

    source_nodes: List[Dict[str, Any]] = []
    for d in documents:
        did = d["id"]
        paper = papers.get(did) or {}
        x, y = src_pos.get(did, (0.5, 0.5))
        node: Dict[str, Any] = {
            "id": did,
            "label": d.get("title") or d.get("name") or did,
            "name": d.get("name"),
            "pages": d.get("pages"),
            "passages": d.get("passages", 0),
            "community": src_comm.get(did, 0),
            "pagerank": src_pr.get(did, 0.0),
            "degree": src_deg.get(did, 0),
            "x": x,
            "y": y,
        }
        if d.get("format"):
            node["format"] = d["format"]
        if d.get("folder"):
            node["folder"] = d["folder"]
        if d.get("reader"):
            node["reader"] = d["reader"]
        if d.get("link"):
            node["link"] = d["link"]
        if paper.get("year"):
            node["year"] = paper["year"]
        if paper.get("authors"):
            node["authors"] = list(paper["authors"])
        if cited_by_counts[did]:
            node["cited_by"] = cited_by_counts[did]
        if cites_counts[did]:
            node["cites"] = cites_counts[did]
        top_doc_terms = sorted(doc_terms.get(did, set()), key=lambda t: (-len(where[t]), t))[:5]
        if top_doc_terms:
            node["terms"] = [term_labels[t] for t in top_doc_terms]
        source_nodes.append(node)

    # ── Concepts lens ───────────────────────────────────────────────────────
    co_counts: Counter = Counter()
    for p_terms in passage_terms.values():
        uniq = sorted(set(p_terms))
        if len(uniq) > 1:
            for a, b in combinations(uniq, 2):
                co_counts[(a, b)] += 1
    # Also connect concepts that co-occur in >= 2 documents when passage co-occurrence is sparse.
    if len(co_counts) < len(ranked_terms):
        for did, dterms in doc_terms.items():
            uniq = sorted(dterms)
            for a, b in combinations(uniq, 2):
                if (a, b) not in co_counts:
                    co_counts[(a, b)] += 1

    concept_edges = [
        {
            "source": a,
            "target": b,
            "kind": "cooccurs",
            "weight": int(count),
            "shared_docs": len(set(term_docs.get(a, [])) & set(term_docs.get(b, []))),
        }
        for (a, b), count in sorted(co_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_CONCEPT_EDGES]
        if count >= 1
    ]
    c_comm, c_pr, c_deg, c_comms = _communities_and_metrics(ranked_terms, concept_edges, term_labels)
    c_pos = _deterministic_layout(ranked_terms, concept_edges)

    concept_nodes = []
    for t in ranked_terms:
        x, y = c_pos.get(t, (0.5, 0.5))
        concept_nodes.append({
            "id": t,
            "label": term_labels[t],
            "passages": len(where[t]),
            "documents": len(term_docs[t]),
            "doc_ids": term_docs[t],
            "community": c_comm.get(t, 0),
            "pagerank": c_pr.get(t, 0.0),
            "degree": c_deg.get(t, 0),
            "x": x,
            "y": y,
        })

    # ── People / authors lens (only from exported papers) ───────────────────
    people_nodes: List[Dict[str, Any]] = []
    people_edges: List[Dict[str, Any]] = []
    people_comms: List[Dict[str, Any]] = []
    author_docs: Dict[str, List[str]] = defaultdict(list)
    for did in doc_ids:
        paper = papers.get(did) or {}
        seen_in_doc = set()
        for raw_name in (paper.get("authors") or []):
            clean = " ".join(str(raw_name or "").split())
            if not clean:
                continue
            key = clean.lower()
            if key not in seen_in_doc:
                seen_in_doc.add(key)
                author_docs[clean].append(did)

    if author_docs:
        author_names = sorted(author_docs.keys(), key=lambda name: (-len(author_docs[name]), name.lower()))[:60]
        author_ids = {name: f"author:{i}" for i, name in enumerate(author_names)}
        author_labels = {author_ids[name]: name for name in author_names}
        co_authors: Counter = Counter()
        for did in doc_ids:
            paper = papers.get(did) or {}
            present = sorted({author_ids[" ".join(str(a).split())]
                              for a in (paper.get("authors") or [])
                              if " ".join(str(a).split()) in author_ids})
            for a, b in combinations(present, 2):
                co_authors[(a, b)] += 1
        people_edges = [
            {"source": a, "target": b, "kind": "coauthor", "weight": int(w)}
            for (a, b), w in sorted(co_authors.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        p_ids = [author_ids[name] for name in author_names]
        p_comm, p_pr, p_deg, people_comms = _communities_and_metrics(p_ids, people_edges, author_labels)
        p_pos = _deterministic_layout(p_ids, people_edges)
        for name in author_names:
            aid = author_ids[name]
            x, y = p_pos.get(aid, (0.5, 0.5))
            dids = sorted(set(author_docs[name]))
            people_nodes.append({
                "id": aid,
                "label": name,
                "documents": len(dids),
                "doc_ids": dids,
                "community": p_comm.get(aid, 0),
                "pagerank": p_pr.get(aid, 0.0),
                "degree": p_deg.get(aid, 0),
                "x": x,
                "y": y,
            })

    available_lenses = ["sources"]
    if concept_nodes:
        available_lenses.append("concepts")
    if people_nodes:
        available_lenses.append("people")

    return {
        "schema": SCHEMA,
        "collection": {
            "name": collection.get("name") or "",
            "description": collection.get("description") or "",
        },
        "lenses": {
            "sources": {"nodes": source_nodes, "edges": source_edges, "communities": src_comms},
            "concepts": {"nodes": concept_nodes, "edges": concept_edges, "communities": c_comms},
            "people": {"nodes": people_nodes, "edges": people_edges, "communities": people_comms},
        },
        "available_lenses": available_lenses,
        "stats": {
            "sources": len(source_nodes),
            "source_edges": len(source_edges),
            "concepts": len(concept_nodes),
            "concept_edges": len(concept_edges),
            "people": len(people_nodes),
            "people_edges": len(people_edges),
            "communities": len(src_comms),
        },
    }


def _offer(o) -> Dict[str, Any]:
    s = o.survey
    n = len(s["documents"])
    if n < 1:
        return {"available": False, "reason": "No sources to map.", "bytes": 0}
    est = 1200 + n * 420 + min(MAX_CONCEPTS, max(0, s["passages"])) * 240
    note = "Interactive source, concept and author graph (graph.json + <clio-graph>)."
    return {"available": True, "reason": None, "bytes": est, "note": note}


def _write(ctx: ExportContext) -> Dict[str, Any]:
    payload = build_graph_payload(
        collection=ctx.manifest.get("collection") or {},
        documents=ctx.documents,
        passages=ctx.passages,
        vectors=ctx.vectors if ctx.semantic else None,
        conn=ctx.survey.get("conn"),
    )
    ctx.put(FILE, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return {"file": FILE, "schema": SCHEMA, "lenses": payload["available_lenses"], "stats": payload["stats"]}


register(Addition(
    id="graph",
    label="Knowledge graph (sources, concepts and people)",
    offer=_offer,
    write=_write,
    stage=15,
))
