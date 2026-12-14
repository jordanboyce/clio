"""Insights, source highlights and simulated-chat data addition (``include=showcase``).

Writes ``insights.json``, a structured, deterministic JSON asset designed for
external websites, promotional microsites, editorial tools, and the bundled
``<clio-source-map>`` and ``<clio-chat>`` components.

Everything is built strictly from the exported documents, passages, vectors,
and approved+verified answers after passing the single static-export gate:
no held or non-public source is ever referenced by id, name, text, or count,
and no timestamp is written inside the file so repeated exports of an unchanged
collection stay byte-for-byte identical.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

from services.static_export import answers as static_answers
from services.static_export import graph as static_graph
from services.static_export import terms
from services.static_export.additions import Addition, ExportContext, register

FILE = "insights.json"
SCHEMA = "clio-static-insights/1"
EXCERPT_LEN = 260
HIGHLIGHT_LEN = 340
MAX_THEMES = 12
MAX_HIGHLIGHTS = 12
MAX_STARTERS = 8


def _clean_text(text: str, limit: int) -> str:
    flat = " ".join((text or "").split()).strip()
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1].rsplit(" ", 1)[0].strip() or flat[: limit - 1]
    return cut.rstrip(" ,;:-") + "…"


def _pick_representative_passage(doc_passages: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Choose a clean, readable lead passage from a source (avoiding tiny fragments)."""
    if not doc_passages:
        return None
    for p in doc_passages[:5]:
        text = " ".join((p.get("text") or "").split())
        if len(text) >= 80 and not re.match(r"^[\d\s.\-•|]+$", text):
            return p
    return max(doc_passages[:5], key=lambda p: len((p.get("text") or "").strip()))


def build_insights_payload(
    *,
    collection: Dict[str, Any],
    documents: List[Dict[str, Any]],
    passages: List[Dict[str, Any]],
    search_mode: str = "keywords",
    qa_payload: Optional[Dict[str, Any]] = None,
    conn=None,
    related_sources: Optional[Dict[str, List[str]]] = None,
    graph_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble ``insights.json`` strictly from already-gated collection data."""
    doc_ids = [d["id"] for d in documents]
    doc_map = {d["id"]: d for d in documents}
    papers, _ = static_graph._load_exported_research(conn, doc_ids) if conn is not None else ({}, [])

    by_doc: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in passages:
        if p["document_id"] in doc_map:
            by_doc[p["document_id"]].append(p)

    # Extract key themes strictly from exported passages.
    where, forms = terms.collect(passages)
    chosen_terms = terms.choose(where, len(passages))
    term_display = {t: terms.display(forms[t]) for t in chosen_terms}

    doc_term_counts: Dict[str, Counter] = defaultdict(Counter)
    for t in chosen_terms:
        for idx in where[t]:
            did = passages[idx]["document_id"]
            if did in doc_map:
                doc_term_counts[did][t] += 1

    # Enriched source cards for source-highlighting graphics and galleries.
    formats: Counter = Counter()
    folders: Counter = Counter()
    total_pages = 0
    source_cards: List[Dict[str, Any]] = []
    highlights: List[Dict[str, Any]] = []

    for d in documents:
        did = d["id"]
        dpassages = by_doc.get(did, [])
        rep = _pick_representative_passage(dpassages)
        excerpt = _clean_text(rep["text"], EXCERPT_LEN) if rep else ""
        key_terms = [
            term_display[t]
            for t, _ in sorted(doc_term_counts.get(did, Counter()).items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        ]
        paper = papers.get(did) or {}
        pages = int(d.get("pages") or 0)
        total_pages += pages
        if d.get("format"):
            formats[d["format"]] += 1
        if d.get("folder"):
            folders[d["folder"]] += 1

        card: Dict[str, Any] = {
            "id": did,
            "name": d.get("name"),
            "title": d.get("title") or d.get("name") or did,
            "pages": d.get("pages"),
            "passages": d.get("passages", len(dpassages)),
            "excerpt": excerpt,
            "key_terms": key_terms,
        }
        if d.get("format"):
            card["format"] = d["format"]
        if d.get("folder"):
            card["folder"] = d["folder"]
        if d.get("link"):
            card["link"] = d["link"]
        if d.get("reader"):
            card["reader"] = d["reader"]
        if rep is not None:
            card["lead_passage_id"] = rep["id"]
            if rep.get("page") is not None:
                card["lead_page"] = rep["page"]
        if paper.get("authors"):
            card["authors"] = list(paper["authors"])
        if paper.get("year"):
            card["year"] = paper["year"]
        if related_sources and related_sources.get(did):
            card["related_source_ids"] = related_sources[did]
        source_cards.append(card)

        if rep is not None and len(highlights) < MAX_HIGHLIGHTS:
            hl: Dict[str, Any] = {
                "id": f"hl-{did[:10]}",
                "kind": "passage",
                "title": card["title"],
                "text": _clean_text(rep["text"], HIGHLIGHT_LEN),
                "document_id": did,
                "source_title": card["title"],
                "passage_id": rep["id"],
                "page": rep.get("page"),
                "tags": key_terms[:3],
            }
            if d.get("format"):
                hl["format"] = d["format"]
            if d.get("reader"):
                hl["reader"] = d["reader"]
            if d.get("link"):
                hl["link"] = d["link"]
            highlights.append(hl)

    # Top themes for topic pills, highlight reels, and question discovery.
    theme_entries: List[Dict[str, Any]] = []
    for t in chosen_terms[:MAX_THEMES]:
        label = term_display[t]
        hit_indices = where[t]
        dids = sorted({passages[i]["document_id"] for i in hit_indices if passages[i]["document_id"] in doc_map})
        sample_p = passages[hit_indices[0]] if hit_indices else None
        theme_entry: Dict[str, Any] = {
            "id": t,
            "label": label,
            "passages": len(hit_indices),
            "sources": len(dids),
            "doc_ids": dids,
            "prompt": f"What do the sources say about {label}?",
        }
        if sample_p is not None:
            theme_entry["sample_passage_id"] = sample_p["id"]
            theme_entry["sample_document_id"] = sample_p["document_id"]
            theme_entry["sample_excerpt"] = _clean_text(sample_p.get("text") or "", EXCERPT_LEN)
        theme_entries.append(theme_entry)

    # Simulated chat & question discovery payload.
    qa = qa_payload or {"label": static_answers.LABEL, "model": None, "threshold": None, "answers": []}
    ready_answers = qa.get("answers") or []
    starters: List[Dict[str, Any]] = []
    seen_q: set = set()
    for a in ready_answers:
        q = a["question"]
        if q.lower() in seen_q:
            continue
        seen_q.add(q.lower())
        starters.append({
            "question": q,
            "kind": "verified_answer",
            "answer_id": a["id"],
            "doc_ids": sorted({c["document_id"] for c in (a.get("citations") or [])}),
            **({"tags": a["tags"]} if a.get("tags") else {}),
        })
        if len(starters) >= MAX_STARTERS:
            break
    for th in theme_entries:
        if len(starters) >= MAX_STARTERS:
            break
        q = th["prompt"]
        if q.lower() in seen_q:
            continue
        seen_q.add(q.lower())
        starters.append({
            "question": q,
            "kind": "theme",
            "query": th["label"],
            "theme_id": th["id"],
            "doc_ids": th["doc_ids"],
        })

    out: Dict[str, Any] = {
        "schema": SCHEMA,
        "collection": {
            "name": collection.get("name") or "",
            "description": collection.get("description") or "",
            "search": search_mode,
            "stats": {
                "sources": len(documents),
                "passages": len(passages),
                "total_pages": total_pages,
                "formats": dict(sorted(formats.items())),
                "folders": sorted(folders.keys()),
            },
        },
        "sources": source_cards,
        "themes": theme_entries,
        "highlights": highlights,
        "chat": {
            "mode": search_mode,
            "label": qa.get("label") or static_answers.LABEL,
            "model": qa.get("model"),
            "threshold": qa.get("threshold"),
            "starters": starters,
            "answers": ready_answers,
        },
    }
    if graph_stats is not None:
        out["graph"] = {"file": static_graph.FILE, "stats": graph_stats}
    return out


def _offer(o) -> Dict[str, Any]:
    s = o.survey
    n = len(s["documents"])
    if n < 1:
        return {"available": False, "reason": "No sources to summarize.", "bytes": 0}
    est = 2000 + n * 580 + min(MAX_THEMES, s["passages"]) * 320
    note = (
        "Structured source highlights, key themes, starter prompts and verified Q&As "
        "(insights.json + <clio-source-map> and <clio-chat>)."
    )
    return {"available": True, "reason": None, "bytes": est, "note": note}


def _write(ctx: ExportContext) -> Dict[str, Any]:
    qa_payload = static_answers.collect_ready(ctx, embed=True)
    graph_result = ctx.results.get("graph")
    payload = build_insights_payload(
        collection=ctx.manifest.get("collection") or {},
        documents=ctx.documents,
        passages=ctx.passages,
        search_mode="meaning" if ctx.semantic else "keywords",
        qa_payload=qa_payload,
        conn=ctx.survey.get("conn"),
        graph_stats=graph_result.get("stats") if isinstance(graph_result, dict) else None,
    )
    if ctx.manifest.get("disclosure"):
        payload["disclosure"] = ctx.manifest["disclosure"]
    ctx.put(FILE, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return {
        "file": FILE,
        "schema": SCHEMA,
        "sources": len(payload["sources"]),
        "themes": len(payload["themes"]),
        "highlights": len(payload["highlights"]),
        "answers": len(payload["chat"]["answers"]),
        "starters": len(payload["chat"]["starters"]),
    }


register(Addition(
    id="showcase",
    label="Insights, source highlights and simulated chat data",
    offer=_offer,
    write=_write,
    stage=16,
))
