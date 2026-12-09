"""Portable, human-readable, and machine-readable collection exports.

Complements the two existing collection exports (`.clio.zip` for another Clio
and the static browser search site) with open formats teams use directly:

* ``markdown_vault`` (``.vault.zip``): Obsidian / Git-ready folder containing
  ``INDEX.md``, one Markdown file per source with optional YAML front matter
  and cross-links, plus an optional Mermaid ``GRAPH.md`` and JSON graph.
* ``graph_json`` (``.graph.json``): full knowledge graph (sources, citations,
  links, communities, PageRank/betweenness centrality, and extracted concepts
  and co-authors).
* ``graph_graphml`` (``.graphml``): GraphML XML ready for Gephi, Cytoscape,
  yEd, or NetworkX.
* ``jsonl`` (``.passages.jsonl``): one JSON object per passage with source
  metadata, page numbers, sensitivity/classification markings, and revision
  status — ready for RAG evaluation or notebooks.
* ``csv`` (``.sources.csv``): formula-safe source catalogue (every text cell
  passes ``services.csv_safety.safe_row``).

Governance & access rules match ``services/collection_bundle.py``: owner-only,
administrator-only for restricted collections, quarantined/held sources always
excluded, and every download audited. Supports an optional ``document_ids``
subset so a user can export either the entire collection or just their current
working selection.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple
from xml.sax.saxutils import escape as xml_escape

PortableFormat = Literal["markdown_vault", "graph_json", "graph_graphml", "jsonl", "csv", "showcase_json"]
PORTABLE_FORMATS = ("markdown_vault", "graph_json", "graph_graphml", "jsonl", "csv", "showcase_json")

MEDIA_TYPES: Dict[str, str] = {
    "markdown_vault": "application/zip",
    "graph_json": "application/json; charset=utf-8",
    "graph_graphml": "application/graphml+xml; charset=utf-8",
    "jsonl": "application/x-ndjson; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "showcase_json": "application/json; charset=utf-8",
}


class PortableExportError(ValueError):
    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.code = code


def _slug(text: str, fallback: str = "collection") -> str:
    from services.static_export.reader import _slug as slug

    return slug(text or "") or fallback


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return '""'
    if re.search(r"[:#\[\]{},&*?|>!%@`\"'\\]|^\s|\s$|^(true|false|null|yes|no)$", text, re.IGNORECASE):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def _frontmatter(meta: Dict[str, Any]) -> str:
    lines = ["---"]
    for key, value in meta.items():
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                if item is not None and str(item).strip():
                    lines.append(f"  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{key}: {_yaml_scalar(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def _gather(
    collection_id: str,
    document_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    from services import governance
    from services.collection_bundle import _markings_payload
    from services.collection_service import collection_service
    from services.static_export.gate import _open

    collection = collection_service.get_collection(collection_id)
    if not collection:
        raise PortableExportError(f"Collection '{collection_id}' not found", "not_found")
    indexes_dir = collection_service.get_indexes_path(collection_id)
    db = indexes_dir / "metadata.db"
    if not db.exists():
        raise PortableExportError("This collection has nothing indexed to export yet.", "empty")

    wanted = {str(did).strip() for did in (document_ids or []) if str(did).strip()}
    conn = _open(db)
    try:
        all_docs = [dict(r) for r in conn.execute("SELECT * FROM documents ORDER BY filename, document_id")]
        hidden_ids = [d["document_id"] for d in all_docs if governance.is_hidden(d)]
        visible_all = [d for d in all_docs if not governance.is_hidden(d)]
        held_excluded = len(all_docs) - len(visible_all)

        if wanted:
            visible = [d for d in visible_all if d["document_id"] in wanted]
            if not visible:
                raise PortableExportError("None of the selected sources are available to export.", "empty")
        else:
            visible = visible_all
            if not visible:
                raise PortableExportError("No sources are available to export.", "empty")

        ids = [d["document_id"] for d in visible]
        marks = ",".join("?" * len(ids))
        chunk_rows = conn.execute(
            f"SELECT chunk_id, document_id, page_number, chunk_index, text "
            f"FROM chunks WHERE document_id IN ({marks}) "
            f"ORDER BY document_id, page_number, chunk_index, chunk_id",
            ids,
        ).fetchall()
    finally:
        conn.close()

    by_doc: Dict[str, List[Dict[str, Any]]] = {}
    total_chars = 0
    for r in chunk_rows:
        text = r["text"] or ""
        total_chars += len(text)
        by_doc.setdefault(r["document_id"], []).append({
            "chunk_id": r["chunk_id"],
            "page": r["page_number"],
            "chunk_index": r["chunk_index"],
            "text": text,
        })

    # Optional research metadata & links (never fails if research DB is absent).
    papers: Dict[str, dict] = {}
    graph_data: Optional[dict] = None
    try:
        from services.research.graph import build_graph
        from services.research.store import ResearchStore

        rstore = ResearchStore(indexes_dir / "metadata.db")
        papers = rstore.get_papers(ids)
        graph_data = build_graph(
            rstore,
            visible,
            include_external=True,
            min_citations=1,
            hidden_ids=hidden_ids,
            linkable=visible_all,
        )
    except Exception:
        papers = {}
        graph_data = None

    markings = _markings_payload(
        collection.get("classification"),
        [d.get("classification") for d in visible],
    )
    return {
        "collection": collection,
        "indexes_dir": indexes_dir,
        "docs": visible,
        "all_visible_count": len(visible_all),
        "held_excluded": held_excluded,
        "by_doc": by_doc,
        "total_passages": len(chunk_rows),
        "total_chars": total_chars,
        "papers": papers,
        "graph": graph_data,
        "markings": markings,
        "scoped": bool(wanted),
    }


def _build_full_graph_payload(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Assemble the full knowledge graph + network metrics (citations, authors, entities)."""
    from services.research import network

    collection = bundle["collection"]
    graph_data = bundle["graph"] or {"nodes": [], "edges": [], "stats": {}}

    # Fallback: if no research graph nodes were built (e.g. non-paper sources
    # before Library analysis), include the collection's sources as nodes so
    # graph exports are always meaningful.
    if not graph_data.get("nodes"):
        nodes = [{
            "id": d["document_id"],
            "type": "paper",
            "form": "document",
            "label": d.get("filename") or d["document_id"],
            "title": d.get("filename"),
            "filename": d.get("filename"),
            "source_format": d.get("source_format"),
            "cited_by": 0,
            "cites": 0,
        } for d in bundle["docs"]]
        graph_data = {"nodes": nodes, "edges": [], "stats": {"papers": len(nodes), "edges": 0}}

    networks: Dict[str, Any] = {}
    try:
        networks["citation"] = network.citation_network(graph_data)
    except Exception:
        networks["citation"] = None
    try:
        networks["authors"] = network.author_network(graph_data)
    except Exception:
        networks["authors"] = None

    # Entity/concept co-occurrence network directly from metadata_store if available.
    try:
        from services.metadata_store import MetadataStore

        ms = MetadataStore(bundle["indexes_dir"] / "metadata.db")
        paper_nodes = [n for n in graph_data.get("nodes", []) if n.get("type") == "paper"]
        if paper_nodes:
            titles = {n["id"]: n.get("title") or n.get("label") or n.get("filename") or n["id"] for n in paper_nodes}
            doc_entities = network.load_document_entities(ms, paper_nodes)
            author_forms = set()
            for n in paper_nodes:
                author_forms.update(network.author_name_forms(n.get("authors") or []))
            networks["entities"] = network.entity_network(doc_entities, titles, exclude=author_forms)
    except Exception:
        networks["entities"] = None

    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "collection": {
            "id": collection.get("id"),
            "name": collection.get("name"),
            "description": collection.get("description") or "",
            "documents": len(bundle["docs"]),
            "scoped": bundle["scoped"],
        },
        "graph": graph_data,
        "networks": networks,
    }


def _mermaid_graph(graph_data: Dict[str, Any], limit_edges: int = 80) -> str:
    nodes = graph_data.get("nodes") or []
    edges = (graph_data.get("edges") or [])[:limit_edges]
    if not nodes:
        return "```mermaid\ngraph LR\n  empty[\"No sources in graph\"]\n```\n"
    id_map = {n["id"]: f"n{i}" for i, n in enumerate(nodes)}
    lines = ["```mermaid", "graph LR"]
    used = set()
    for e in edges:
        used.add(e["source"])
        used.add(e["target"])
    shown_nodes = [n for n in nodes if (not edges or n["id"] in used)][:80]
    for n in shown_nodes:
        nid = id_map[n["id"]]
        label = str(n.get("label") or n.get("title") or n.get("filename") or n["id"])
        label = re.sub(r'["\r\n]+', " ", label).strip()[:64]
        lines.append(f'  {nid}["{label}"]')
    for e in edges:
        s = id_map.get(e["source"])
        t = id_map.get(e["target"])
        if not s or not t:
            continue
        says = re.sub(r'["\r\n|]+', " ", str(e.get("says") or e.get("kind") or "")).strip()[:28]
        if says:
            lines.append(f"  {s} -->|{says}| {t}")
        else:
            lines.append(f"  {s} --> {t}")
    lines.append("```")
    return "\n".join(lines) + "\n"


def _graphml(payload: Dict[str, Any]) -> bytes:
    graph_data = payload["graph"]
    cit_net = (payload.get("networks") or {}).get("citation") or {}
    metrics_by_id = {row["id"]: row for row in (cit_net.get("nodes") or [])}

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
        '  <key id="d_label" for="node" attr.name="label" attr.type="string"/>',
        '  <key id="d_type" for="node" attr.name="type" attr.type="string"/>',
        '  <key id="d_filename" for="node" attr.name="filename" attr.type="string"/>',
        '  <key id="d_year" for="node" attr.name="year" attr.type="string"/>',
        '  <key id="d_community" for="node" attr.name="community" attr.type="string"/>',
        '  <key id="d_pagerank" for="node" attr.name="pagerank" attr.type="double"/>',
        '  <key id="d_betweenness" for="node" attr.name="betweenness" attr.type="double"/>',
        '  <key id="e_kind" for="edge" attr.name="kind" attr.type="string"/>',
        '  <key id="e_says" for="edge" attr.name="says" attr.type="string"/>',
        '  <key id="e_external" for="edge" attr.name="external" attr.type="boolean"/>',
        '  <graph id="clio_knowledge_graph" edgedefault="directed">',
    ]
    for node in graph_data.get("nodes") or []:
        nid = xml_escape(str(node["id"]), {'"': "&quot;"})
        m = metrics_by_id.get(node["id"]) or {}
        label = xml_escape(str(node.get("label") or node.get("title") or node.get("filename") or node["id"]))
        ntype = xml_escape(str(node.get("type") or "paper"))
        fname = xml_escape(str(node.get("filename") or ""))
        year = xml_escape(str(node.get("year") or ""))
        comm = "" if m.get("community") is None else str(m.get("community"))
        pr = m.get("pagerank")
        bw = m.get("betweenness")
        lines.append(f'    <node id="{nid}">')
        lines.append(f'      <data key="d_label">{label}</data>')
        lines.append(f'      <data key="d_type">{ntype}</data>')
        if fname:
            lines.append(f'      <data key="d_filename">{fname}</data>')
        if year:
            lines.append(f'      <data key="d_year">{year}</data>')
        if comm:
            lines.append(f'      <data key="d_community">{xml_escape(comm)}</data>')
        if isinstance(pr, (int, float)):
            lines.append(f'      <data key="d_pagerank">{pr}</data>')
        if isinstance(bw, (int, float)):
            lines.append(f'      <data key="d_betweenness">{bw}</data>')
        lines.append("    </node>")

    for idx, edge in enumerate(graph_data.get("edges") or []):
        src = xml_escape(str(edge["source"]), {'"': "&quot;"})
        tgt = xml_escape(str(edge["target"]), {'"': "&quot;"})
        kind = xml_escape(str(edge.get("kind") or "citation"))
        says = xml_escape(str(edge.get("says") or ""))
        ext = "true" if edge.get("external") else "false"
        lines.append(f'    <edge id="e{idx}" source="{src}" target="{tgt}">')
        lines.append(f'      <data key="e_kind">{kind}</data>')
        if says:
            lines.append(f'      <data key="e_says">{says}</data>')
        lines.append(f'      <data key="e_external">{ext}</data>')
        lines.append("    </edge>")

    lines.append("  </graph>")
    lines.append("</graphml>\n")
    return "\n".join(lines).encode("utf-8")


def _source_markdown(
    doc: Dict[str, Any],
    passages: List[Dict[str, Any]],
    paper: Dict[str, Any],
    collection: Dict[str, Any],
    outbound_links: List[Tuple[str, str]],
    *,
    include_frontmatter: bool = True,
) -> str:
    from services import governance
    from services.static_export.reader import overlap_limit, without_overlap

    title = paper.get("title") or doc.get("filename") or doc["document_id"]
    out: List[str] = []
    if include_frontmatter:
        sens = governance.effective_sensitivity(collection, doc.get("sensitivity"))
        fm: Dict[str, Any] = {
            "title": title,
            "filename": doc.get("filename"),
            "source_format": doc.get("source_format"),
            "pages": doc.get("num_pages"),
            "authors": paper.get("authors") or [],
            "year": paper.get("year"),
            "venue": paper.get("venue"),
            "doi": paper.get("doi"),
            "sensitivity": sens if sens and sens != "unlabeled" else None,
            "classification": doc.get("classification") or collection.get("classification") or None,
            "superseded_by": doc.get("superseded_by"),
        }
        out.append(_frontmatter(fm).rstrip())
        out.append("")

    out.append(f"# {title}")
    out.append("")

    if paper.get("abstract"):
        out.append(f"> {paper['abstract'].strip()}")
        out.append("")

    if outbound_links:
        out.append("## Connected sources")
        out.append("")
        for rel, target_slug in outbound_links:
            label = f" ({rel})" if rel and rel != "links to" else ""
            out.append(f"- [[{target_slug}]]{label}")
        out.append("")

    limit = overlap_limit(doc.get("chunk_overlap"))
    several = len({p["page"] for p in passages if p["page"] is not None}) > 1
    last_page = None
    previous = ""
    for p in passages:
        if p["page"] != last_page:
            previous = ""
            if several and p["page"] is not None:
                out.append(f"## Page {int(p['page'])}")
                out.append("")
            last_page = p["page"]
        text = without_overlap(previous, p["text"], limit)
        previous = p["text"]
        if text.strip():
            out.append(text.strip())
            out.append("")

    return "\n".join(out).rstrip() + "\n"


def _build_markdown_vault(
    bundle: Dict[str, Any],
    *,
    include_frontmatter: bool = True,
    include_graph: bool = True,
) -> Tuple[bytes, str, Dict[str, Any]]:
    from services import governance

    collection = bundle["collection"]
    root = _slug(collection.get("name") or "", "collection")
    docs = bundle["docs"]
    papers = bundle["papers"]
    by_doc = bundle["by_doc"]

    # Deterministic unique stems for each exported source.
    stems: Dict[str, str] = {}
    used = set()
    for d in docs:
        stem = _slug(d.get("filename") or "", f"source-{d['document_id'][:8]}")
        while stem in used:
            stem = f"{stem}-{d['document_id'][:6]}"
        used.add(stem)
        stems[d["document_id"]] = stem

    # Index outbound links/citations between exported sources for wiki-links.
    outbound: Dict[str, List[Tuple[str, str]]] = {}
    graph_payload = _build_full_graph_payload(bundle) if include_graph else None
    graph_data = (graph_payload or {}).get("graph") or bundle.get("graph") or {"nodes": [], "edges": []}
    for e in graph_data.get("edges") or []:
        src, tgt = e.get("source"), e.get("target")
        if src in stems and tgt in stems and src != tgt:
            outbound.setdefault(src, []).append((e.get("says") or e.get("kind") or "links to", stems[tgt]))

    files: Dict[str, bytes] = {}
    index_rows = [
        f"# {collection.get('name') or 'Collection'}",
        "",
    ]
    if collection.get("description"):
        index_rows += [collection["description"].strip(), ""]
    index_rows += [
        f"Exported from Clio on {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} · "
        f"{len(docs)} source{'s' if len(docs) != 1 else ''} · {bundle['total_passages']:,} passages.",
        "",
        "| Source | Format | Pages | Passages | Notes |",
        "|---|---|---:|---:|---|",
    ]

    for d in docs:
        did = d["document_id"]
        stem = stems[did]
        passages = by_doc.get(did) or []
        paper = papers.get(did) or {}
        md = _source_markdown(
            d, passages, paper, collection, outbound.get(did) or [],
            include_frontmatter=include_frontmatter,
        )
        files[f"{root}/sources/{stem}.md"] = md.encode("utf-8")

        notes = []
        sens = governance.effective_sensitivity(collection, d.get("sensitivity"))
        if sens and sens != "unlabeled":
            notes.append(sens)
        if d.get("superseded_by"):
            notes.append("replaced")
        fmt = str(d.get("source_format") or "").upper()
        title_cell = (paper.get("title") or d.get("filename") or did).replace("|", "\\|")
        index_rows.append(
            f"| [{title_cell}](sources/{stem}.md) | {fmt} | {d.get('num_pages') or 0} | {len(passages)} | {', '.join(notes)} |"
        )

    if include_graph and graph_payload is not None:
        index_rows += ["", "## Knowledge graph", "", "See [GRAPH.md](GRAPH.md) and `knowledge-graph.json`.", ""]
        graph_md = [
            f"# Knowledge graph — {collection.get('name') or 'Collection'}",
            "",
            _mermaid_graph(graph_payload["graph"]),
        ]
        ent_net = (graph_payload.get("networks") or {}).get("entities") or {}
        if ent_net.get("key_nodes"):
            graph_md += ["## Key concepts", ""]
            for item in ent_net["key_nodes"][:15]:
                graph_md.append(f"- **{item['label']}** — {item.get('sentence') or ''}")
            graph_md.append("")
        files[f"{root}/GRAPH.md"] = "\n".join(graph_md).encode("utf-8")
        files[f"{root}/knowledge-graph.json"] = json.dumps(graph_payload, indent=2, ensure_ascii=False).encode("utf-8")

    files[f"{root}/INDEX.md"] = ("\n".join(index_rows).rstrip() + "\n").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[path])

    return buf.getvalue(), f"{root}.vault.zip", {
        "format": "markdown_vault",
        "sources": len(docs),
        "passages": bundle["total_passages"],
        "files": len(files),
        "scoped": bundle["scoped"],
    }


def _build_jsonl(bundle: Dict[str, Any]) -> Tuple[bytes, str, Dict[str, Any]]:
    from services import governance

    collection = bundle["collection"]
    root = _slug(collection.get("name") or "", "collection")
    papers = bundle["papers"]
    lines = []
    for d in bundle["docs"]:
        did = d["document_id"]
        paper = papers.get(did) or {}
        sens = governance.effective_sensitivity(collection, d.get("sensitivity"))
        classification = d.get("classification") or collection.get("classification") or None
        for p in bundle["by_doc"].get(did) or []:
            row = {
                "collection_id": collection.get("id"),
                "document_id": did,
                "filename": d.get("filename"),
                "title": paper.get("title") or d.get("filename"),
                "source_format": d.get("source_format"),
                "page_number": p["page"],
                "chunk_index": p["chunk_index"],
                "chunk_id": p["chunk_id"],
                "sensitivity": sens,
                "classification": classification,
                "superseded_by": d.get("superseded_by"),
                "text": p["text"],
            }
            lines.append(json.dumps(row, ensure_ascii=False))
    data = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    return data, f"{root}.passages.jsonl", {
        "format": "jsonl",
        "sources": len(bundle["docs"]),
        "passages": len(lines),
        "scoped": bundle["scoped"],
    }


def _build_csv(bundle: Dict[str, Any]) -> Tuple[bytes, str, Dict[str, Any]]:
    from services import governance
    from services.csv_safety import safe_row

    collection = bundle["collection"]
    root = _slug(collection.get("name") or "", "collection")
    papers = bundle["papers"]
    graph_nodes = {n["id"]: n for n in ((bundle.get("graph") or {}).get("nodes") or [])}

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "document_id", "filename", "title", "authors", "year", "source_format",
        "pages", "passages", "sensitivity", "classification", "superseded_by",
        "cited_by", "cites", "links_to", "linked_from", "uploaded_at",
    ])
    for d in bundle["docs"]:
        did = d["document_id"]
        paper = papers.get(did) or {}
        gnode = graph_nodes.get(did) or {}
        sens = governance.effective_sensitivity(collection, d.get("sensitivity"))
        writer.writerow(safe_row([
            did,
            d.get("filename") or "",
            paper.get("title") or "",
            "; ".join(paper.get("authors") or []),
            paper.get("year") or "",
            d.get("source_format") or "",
            d.get("num_pages") or 0,
            len(bundle["by_doc"].get(did) or []),
            sens,
            d.get("classification") or collection.get("classification") or "",
            d.get("superseded_by") or "",
            gnode.get("cited_by") or 0,
            gnode.get("cites") or 0,
            gnode.get("links_to") or 0,
            gnode.get("linked_from") or 0,
            d.get("upload_timestamp") or "",
        ]))
    data = out.getvalue().encode("utf-8")
    return data, f"{root}.sources.csv", {
        "format": "csv",
        "sources": len(bundle["docs"]),
        "passages": bundle["total_passages"],
        "scoped": bundle["scoped"],
    }


def portable_preview(
    collection_id: str,
    document_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Counts, markings, graph readiness, and agent-skill eligibility without building a file."""
    from services import agent_skill, data_controls

    bundle = _gather(collection_id, document_ids=document_ids)
    graph_data = bundle["graph"] or {"nodes": [], "edges": []}

    # Check agent-skill eligibility cleanly without constructing the zip.
    local_only = data_controls.holds_local_only(collection_id)
    if local_only:
        skill = {
            "available": False,
            "reason": "Blocked: this collection holds sources marked local only, which cannot be packaged as an external agent skill.",
        }
    elif bundle["all_visible_count"] > agent_skill.MAX_SOURCES:
        skill = {
            "available": False,
            "reason": f"Collection has {bundle['all_visible_count']:,} sources (limit {agent_skill.MAX_SOURCES}). Connect agents over MCP instead.",
        }
    elif bundle["total_chars"] > agent_skill.MAX_CHARS:
        skill = {
            "available": False,
            "reason": f"Collection text exceeds the {agent_skill.MAX_CHARS:,}-character skill limit. Connect agents over MCP instead.",
        }
    elif bundle["total_passages"] == 0:
        skill = {"available": False, "reason": "No passages are indexed to package as a skill."}
    else:
        skill = {"available": True, "reason": ""}

    from services import csv_safety, governance

    root = _slug(bundle["collection"].get("name") or "", "collection")
    vault_files = []
    seen_slugs = set()
    for doc in bundle["docs"][:6]:
        base = _slug(doc.get("filename") or doc["document_id"], "source")
        slug = base
        n = 2
        while slug in seen_slugs:
            slug = f"{base}-{n}"
            n += 1
        seen_slugs.add(slug)
        vault_files.append(f"{root}/sources/{slug}.md")

    csv_headers = ["filename", "title", "year", "pages", "passages", "sensitivity"]
    csv_rows = []
    for doc in bundle["docs"][:3]:
        did = doc["document_id"]
        paper = bundle["papers"].get(did) or {}
        sens = governance.effective_sensitivity(bundle["collection"], doc.get("sensitivity")) or "unlabeled"
        csv_rows.append(csv_safety.safe_row([
            doc.get("filename") or "",
            paper.get("title") or doc.get("filename") or "",
            paper.get("year") or "",
            doc.get("num_pages") or 0,
            len(bundle["by_doc"].get(did) or []),
            sens,
        ]))

    jsonl_sample = None
    for doc in bundle["docs"]:
        did = doc["document_id"]
        passages = bundle["by_doc"].get(did) or []
        if passages:
            p = passages[0]
            paper = bundle["papers"].get(did) or {}
            sens = governance.effective_sensitivity(bundle["collection"], doc.get("sensitivity")) or "unlabeled"
            snippet = (p.get("text") or "").strip().replace("\n", " ")
            jsonl_sample = {
                "source": doc.get("filename") or did,
                "title": paper.get("title") or doc.get("filename") or did,
                "page": p.get("page"),
                "sensitivity": sens,
                "text": snippet[:140] + ("…" if len(snippet) > 140 else ""),
            }
            break

    return {
        "name": bundle["collection"].get("name"),
        "slug": root,
        "documents": len(bundle["docs"]),
        "total_documents": bundle["all_visible_count"],
        "passages": bundle["total_passages"],
        "text_bytes": bundle["total_chars"],
        "held_excluded": bundle["held_excluded"],
        "scoped": bundle["scoped"],
        "markings": bundle["markings"],
        "graph": {
            "nodes": len(graph_data.get("nodes") or []),
            "edges": len(graph_data.get("edges") or []),
        },
        "skill": skill,
        "samples": {
            "vault_files": vault_files,
            "csv_headers": csv_headers,
            "csv_rows": csv_rows,
            "jsonl_sample": jsonl_sample,
        },
    }


def _build_showcase_json(bundle: Dict[str, Any]) -> Tuple[bytes, str, Dict[str, Any]]:
    """Rich insights, source highlights, simulated-chat starters/Q&As, and knowledge graph."""
    from services.static_export import answers as static_answers
    from services.static_export import graph as static_graph
    from services.static_export import showcase as static_showcase
    from services.static_export.gate import _open
    from services.static_export.sources import _document_entry

    root = _slug(bundle["collection"].get("name") or "", "collection")
    documents: List[Dict[str, Any]] = []
    passages: List[Dict[str, Any]] = []
    for doc in bundle["docs"]:
        did = doc["document_id"]
        dpassages = bundle["by_doc"].get(did) or []
        paper = bundle["papers"].get(did) or {}
        documents.append(_document_entry(doc, len(dpassages), None, paper.get("title")))
        for p in dpassages:
            passages.append({
                "id": p["chunk_id"],
                "document_id": did,
                "page": p["page"],
                "text": p["text"],
            })

    conn = _open(bundle["indexes_dir"] / "metadata.db")
    try:
        graph_payload = static_graph.build_graph_payload(
            collection=bundle["collection"],
            documents=documents,
            passages=passages,
            vectors=None,
            conn=conn,
        )
        # Include approved & verified answers that cite only sources in this export scope.
        saved_rows = static_answers._load(bundle["collection"]["id"])
        exported_ids = {d["id"] for d in documents}
        exported_passages = {p["id"]: p for p in passages}
        cited_passages = static_answers._passages(conn, sorted({c for r in saved_rows for c in r["citations"]}))
        ready = [
            r for r in saved_rows
            if static_answers.judge(r, cited_passages, exported_ids)["status"] == "ready"
            and all(c in exported_passages for c in r["citations"])
        ]
        ready.sort(key=lambda r: (r["approved_at"], r["id"]))
        titles = {d["id"]: d.get("title") or d.get("name") for d in documents}
        qa_answers = []
        for r in ready:
            cites = []
            for n, c in enumerate(r["citations"], start=1):
                p = exported_passages[c]
                text = " ".join((p["text"] or "").split())
                cites.append({
                    "n": n, "id": c, "document_id": p["document_id"], "page": p["page"],
                    "text": text[:static_answers.EXCERPT] + ("…" if len(text) > static_answers.EXCERPT else ""),
                })
            item: Dict[str, Any] = {
                "id": r["id"], "question": r["question"], "answer": r["answer"],
                "written": (r["approved_at"] or "")[:10],
                "sources": sorted({titles[c["document_id"]] for c in cites}),
                "citations": cites, "vector": None,
            }
            if r.get("followups"):
                item["followups"] = list(r["followups"])
            if r.get("tags"):
                item["tags"] = list(r["tags"])
            qa_answers.append(item)
        qa_payload = {"label": static_answers.LABEL, "model": None, "threshold": None, "answers": qa_answers}
        insights_payload = static_showcase.build_insights_payload(
            collection=bundle["collection"],
            documents=documents,
            passages=passages,
            search_mode="keywords",
            qa_payload=qa_payload,
            conn=conn,
            graph_stats=graph_payload["stats"],
        )
    finally:
        conn.close()

    combined = {
        **insights_payload,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "scoped": bundle["scoped"],
        "markings": bundle["markings"],
        "knowledge_graph": graph_payload,
    }
    data = json.dumps(combined, indent=2, ensure_ascii=False).encode("utf-8")
    return data, f"{root}.insights.json", {
        "format": "showcase_json",
        "sources": len(documents),
        "themes": len(insights_payload["themes"]),
        "highlights": len(insights_payload["highlights"]),
        "answers": len(insights_payload["chat"]["answers"]),
        "graph_nodes": graph_payload["stats"]["sources"] + graph_payload["stats"]["concepts"],
        "scoped": bundle["scoped"],
    }


def build_portable_export(
    collection_id: str,
    fmt: PortableFormat,
    *,
    document_ids: Optional[Sequence[str]] = None,
    include_frontmatter: bool = True,
    include_graph: bool = True,
) -> Tuple[bytes, str, str, Dict[str, Any]]:
    """Return ``(bytes, filename, media_type, audit_detail)`` for one portable export."""
    if fmt not in PORTABLE_FORMATS:
        raise PortableExportError(f"Unknown export format: {fmt}", "invalid")
    bundle = _gather(collection_id, document_ids=document_ids)
    root = _slug(bundle["collection"].get("name") or "", "collection")

    if fmt == "markdown_vault":
        data, filename, detail = _build_markdown_vault(
            bundle, include_frontmatter=include_frontmatter, include_graph=include_graph,
        )
    elif fmt == "graph_json":
        payload = _build_full_graph_payload(bundle)
        data = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
        filename = f"{root}.graph.json"
        detail = {
            "format": "graph_json",
            "sources": len(bundle["docs"]),
            "nodes": len(payload["graph"].get("nodes") or []),
            "edges": len(payload["graph"].get("edges") or []),
            "scoped": bundle["scoped"],
        }
    elif fmt == "graph_graphml":
        payload = _build_full_graph_payload(bundle)
        data = _graphml(payload)
        filename = f"{root}.graphml"
        detail = {
            "format": "graph_graphml",
            "sources": len(bundle["docs"]),
            "nodes": len(payload["graph"].get("nodes") or []),
            "edges": len(payload["graph"].get("edges") or []),
            "scoped": bundle["scoped"],
        }
    elif fmt == "showcase_json":
        data, filename, detail = _build_showcase_json(bundle)
    elif fmt == "jsonl":
        data, filename, detail = _build_jsonl(bundle)
    else:
        data, filename, detail = _build_csv(bundle)

    return data, filename, MEDIA_TYPES[fmt], detail
