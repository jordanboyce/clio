"""The citation graph of a collection's papers.

Nodes are the papers in the library; an edge A → B means A's reference list
contains an entry matched to B (same DOI, same arXiv id, or B's title
printed in the entry — ``library.match_library``), and every edge says which.
Optionally, works the library does not hold but that several of its papers
cite appear as "missing" nodes: the usual answer to "what should I read
next". Those are grouped only by a printed DOI/arXiv id or a registry title,
so two different works never merge on a guess.
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional

from services.research import doclinks
from services.research.extract import title_guess
from services.research.library import is_paper, source_form
from services.research.store import ResearchStore

MAX_EXTERNAL_NODES = 60


def _short(text: Optional[str], limit: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _external_key(ref: dict) -> Optional[str]:
    if ref.get("doi"):
        return "doi:" + ref["doi"].lower()
    if ref.get("arxiv_id"):
        return "arxiv:" + re.sub(r"v\d+$", "", ref["arxiv_id"])
    if ref.get("title"):  # a registry title, set by a verified lookup
        return "title:" + re.sub(r"[^a-z0-9]+", "", ref["title"].lower())
    # No identifier and no registry record: group on the cited title as
    # printed. Two papers citing the same work in different styles may not
    # merge (an undercount); different works only merge on an identical,
    # long cited title.
    guess = re.sub(r"[^a-z0-9]+", "", title_guess(ref.get("raw_text") or "").lower())
    return "cited:" + guess if len(guess) >= 25 else None


def build_graph(store: ResearchStore, documents: List[dict], include_external: bool = True,
                min_citations: int = 2, hidden_ids: Iterable[str] = (),
                linkable: Optional[List[dict]] = None) -> dict:
    """``hidden_ids`` are the collection's quarantined documents. A reference
    matched before its target was quarantined still points at it, and that link
    must not put the document back on the map as "outside the selection".

    Edges are citations (``kind: citation``) and links one document writes to
    another (``kind: link``: Markdown, HTML and wiki links, and front-matter
    relations such as ``reports_to``, which ``says``). ``linkable`` are the
    collection's visible documents of any format, which a link may name."""
    hidden = set(hidden_ids)
    docs = [d for d in documents if is_paper(d)]
    ids = {d["document_id"] for d in docs}
    papers = store.get_papers(ids)
    references = [r for r in store.list_references(kind="reference") if r["document_id"] in ids]
    ref_counts: Dict[str, int] = {}
    for ref in references:
        ref_counts[ref["document_id"]] = ref_counts.get(ref["document_id"], 0) + 1

    cited_by: Dict[str, int] = {}
    cites: Dict[str, int] = {}
    edges = []
    seen_edges = set()
    for ref in references:
        target = ref.get("matched_document_id")
        if not target or target not in ids:
            continue
        key = (ref["document_id"], target)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        edges.append({"source": ref["document_id"], "target": target,
                      "reason": ref.get("match_reason") or "", "reference_id": ref["id"],
                      "kind": "citation", "says": "cites", "external": False})
        cited_by[target] = cited_by.get(target, 0) + 1
        cites[ref["document_id"]] = cites.get(ref["document_id"], 0) + 1

    # Links between documents: one edge per pair, saying the most specific
    # thing written ("reports to" over "links to").
    names = {d["document_id"]: d.get("filename") for d in (linkable or docs)}
    visible = set(names) - hidden
    written = [link for link in doclinks.written_links(store.list_links(), visible) if link["document_id"] in ids]
    links_to: Dict[str, int] = {}
    linked_from: Dict[str, int] = {}
    pair_edges: Dict[tuple, dict] = {}
    for link in written:
        target = link.get("matched_document_id")
        if target not in ids or target == link["document_id"]:
            continue
        key = (link["document_id"], target)
        edge = pair_edges.get(key)
        if edge is None:
            edge = pair_edges[key] = {"source": link["document_id"], "target": target, "kind": "link",
                                      "says": link["says"], "relations": [], "reason": link.get("match_reason") or "",
                                      "link_id": link["id"], "external": False}
            edges.append(edge)
            links_to[link["document_id"]] = links_to.get(link["document_id"], 0) + 1
            linked_from[target] = linked_from.get(target, 0) + 1
        if link["says"] not in edge["relations"]:
            edge["relations"].append(link["says"])
        if edge["says"] == "links to" and link["says"] != "links to":
            edge["says"] = link["says"]

    # Owner-recorded replacements (services/supersede.py): old → current.
    supersede_edges = 0
    for doc in docs:
        target = doc.get("superseded_by")
        if not target or target not in ids or target in hidden or target == doc["document_id"]:
            continue
        edges.append({
            "source": doc["document_id"],
            "target": target,
            "kind": "supersede",
            "says": "replaced by",
            "reason": doc.get("superseded_note") or "",
            "external": False,
        })
        supersede_edges += 1

    nodes = []
    for doc in docs:
        paper = papers.get(doc["document_id"]) or {}
        sup_target = doc.get("superseded_by")
        sup_live = sup_target if (sup_target and sup_target not in hidden) else None
        nodes.append({
            "id": doc["document_id"],
            "type": "paper",
            "form": source_form(doc, paper, ref_counts.get(doc["document_id"], 0)),
            "properties": paper.get("properties") or {},
            "links_to": links_to.get(doc["document_id"], 0),
            "linked_from": linked_from.get(doc["document_id"], 0),
            "label": _short(paper.get("title") or doc.get("filename")),
            "title": paper.get("title"),
            "filename": doc.get("filename"),
            "authors": paper.get("authors") or [],
            "year": paper.get("year"),
            "venue": paper.get("venue"),
            "kind": paper.get("kind"),
            "abstract": paper.get("abstract"),
            "abstract_source": (paper.get("provenance") or {}).get("abstract"),
            "analyzed": bool(paper.get("analyzed_at")),
            "cited_by": cited_by.get(doc["document_id"], 0),
            "cites": cites.get(doc["document_id"], 0),
            "superseded_by": sup_live,
            "superseded_by_filename": doc.get("superseded_by_filename") if sup_live else None,
        })

    external_nodes: List[dict] = []
    if include_external:
        groups: Dict[str, dict] = {}
        for ref in references:
            matched = ref.get("matched_document_id")
            if matched in ids or matched in hidden:
                continue
            # A source of the collection left out of the selection: grouped
            # by its id, and drawn as "in your collection".
            key = f"lib:{matched}" if matched else _external_key(ref)
            if not key:
                continue
            group = groups.setdefault(key, {"citers": set(), "refs": []})
            group["citers"].add(ref["document_id"])
            group["refs"].append(ref)
        outside = store.get_papers([k[4:] for k in groups if k.startswith("lib:")])
        ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]["citers"]), kv[0]))
        for key, group in ranked:
            if len(group["citers"]) < max(1, min_citations):
                continue
            if len(external_nodes) >= MAX_EXTERNAL_NODES:
                break
            first = group["refs"][0]
            in_collection = key.startswith("lib:")
            known = (outside.get(key[4:]) or {}) if in_collection else {}
            # A registry title when one was verified; otherwise the reference
            # as printed, flagged so the view does not present it as a title.
            title = known.get("title") or first.get("title")
            label = title or title_guess(first.get("raw_text") or "")
            node_id = "ext:" + key
            external_nodes.append({
                "id": node_id,
                "type": "external",
                "in_collection": in_collection,
                "document_id": key[4:] if in_collection else None,
                "authors": known.get("authors") or [],
                "abstract": known.get("abstract"),
                "abstract_source": (known.get("provenance") or {}).get("abstract"),
                "label": _short(label),
                "title": title,
                "as_cited": first.get("raw_text"),
                "year": first.get("year"),
                "doi": first.get("doi"),
                "arxiv_id": first.get("arxiv_id"),
                "cited_by": len(group["citers"]),
                "reference_ids": [r["id"] for r in group["refs"]],
                "downloadable": not in_collection and any(
                    r.get("resolved_kind") == "pdf" or r.get("doi") or r.get("arxiv_id") for r in group["refs"]),
            })
            reason = first.get("match_reason") if in_collection else {
                "doi": "same DOI", "arxiv": "same arXiv id", "title": "same registry title",
                "cited": "same cited title"}[key.split(":", 1)[0]]
            for citer in sorted(group["citers"]):
                edges.append({"source": citer, "target": node_id, "reason": reason,
                              "reference_id": next(r["id"] for r in group["refs"] if r["document_id"] == citer),
                              "external": True})

    if include_external:
        external_nodes += _link_targets(written, ids, names, store, MAX_EXTERNAL_NODES - len(external_nodes), edges)

    return {
        "nodes": nodes + external_nodes,
        "edges": edges,
        "stats": {
            "papers": len(nodes),
            "analyzed": sum(1 for n in nodes if n["analyzed"]),
            "internal_edges": sum(1 for e in edges if not e["external"]),
            "external_nodes": len(external_nodes),
            "link_edges": sum(1 for e in edges if e.get("kind") == "link"),
            "supersede_edges": supersede_edges,
            "missing_files": sum(1 for n in external_nodes if n.get("missing_file")),
        },
    }


def _link_targets(written: List[dict], ids: set, names: Dict[str, str], store: ResearchStore,
                  room: int, edges: List[dict]) -> List[dict]:
    """Nodes for what links name off the map: a document of the collection
    that is not on it (a spreadsheet, or one outside the selection), a file
    that is not in the collection (a broken link), or a name the front matter
    gives that no document has ("VP of Technology"). Each is drawn once,
    however many sources link to it; ``edges`` gains one per source."""
    groups: Dict[str, dict] = {}
    for link in written:
        if link["document_id"] not in ids:
            continue
        target = link.get("matched_document_id")
        if target in ids:
            continue
        if target:
            key = "lib:" + target
        else:
            key = ("missing:" if link.get("missing_file") else "named:") + doclinks.slug(
                re.sub(r"^\[\[|\]\]$", "", link["target"]) if link["kind"] != "link" else link["target"])
        group = groups.setdefault(key, {"sources": {}, "first": link})
        group["sources"].setdefault(link["document_id"], link)
    known = store.get_papers([k[4:] for k in groups if k.startswith("lib:")])
    ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]["sources"]), kv[0]))
    out: List[dict] = []
    for key, group in ranked[:max(0, room)]:
        first = group["first"]
        in_collection = key.startswith("lib:")
        did = key[4:] if in_collection else None
        if in_collection:
            label = (known.get(did) or {}).get("title") or names.get(did) or did
        else:
            label = first.get("label") if first["kind"] == "link" and first.get("label") else first["target"]
            label = re.sub(r"^\[\[|\]\]$", "", label)
        node_id = "link:" + key
        out.append({
            "id": node_id, "type": "external", "in_collection": in_collection, "document_id": did,
            "link_target": True, "missing_file": key.startswith("missing:"), "named_only": key.startswith("named:"),
            "label": _short(label), "title": label if in_collection else None, "as_written": first["target"],
            "authors": [], "abstract": None, "abstract_source": None, "year": None, "doi": None, "arxiv_id": None,
            "cited_by": len(group["sources"]), "reference_ids": [], "downloadable": False,
        })
        for source, link in sorted(group["sources"].items()):
            edges.append({"source": source, "target": node_id, "kind": "link", "says": link["says"],
                          "relations": [link["says"]], "reason": link.get("match_reason") or "",
                          "link_id": link["id"], "external": True})
    return out
