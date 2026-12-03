"""Links between a collection's own sources (services/research/doclinks.py).

A folder of Markdown job descriptions says how its files relate: Markdown
and wiki links, and front matter such as ``reports_to``. These tests read
such a folder end to end: the parser, matching to the collection's files,
the Library's API, the map, and the MCP tool. Every file here is invented.
"""

import sqlite3

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import config
from services.research import doclinks, extract, library, lookup
from services.research.graph import build_graph
from tests.coverage_support import build_collection


ENGINEER = """---
title: Platform Engineer
department: Platform
level: IC3
reports_to: Engineering Manager
skills: [Go, SQL]
location: Remote
---
# Platform Engineer

Builds the platform. Works with the [Security team](security_head-of-security.md)
and follows the [onboarding guide](onboarding.md).

See also [[Engineering Manager|your manager]] and the `[not a link](x.md)` example.

```
[also not a link](y.md)
```
"""

MANAGER = """---
title: Engineering Manager
aliases: [EM]
department: Platform
level: M2
reports_to: VP of Technology
---
# Engineering Manager

Leads the platform engineers.
"""

SECURITY = """---
title: Head of Security
department: Security
level: M3
---
# Head of Security

Runs security. Works with the [[EM]].
"""

ANALYST = """---
title: Security Analyst
department: Security
reports_to: "[[Head of Security]]"
---
# Security Analyst

Watches the alerts.
"""


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(config.settings, "research_lookup_enabled", False, raising=False)
    monkeypatch.setattr(config.settings, "enable_reranker", False, raising=False)
    lookup.clear_cache()


@pytest.fixture()
def indexer(tmp_path, monkeypatch):
    from services.collection_service import collection_service
    directory = tmp_path / "documents"
    directory.mkdir()
    monkeypatch.setattr(collection_service, "get_documents_path", lambda cid: directory)
    # A folder upload flattens security/head-of-security.md to security_head-of-security.md.
    files = {"platform-engineer.md": [ENGINEER], "engineering-manager.md": [MANAGER],
             "security_head-of-security.md": [SECURITY], "security_analyst.md": [ANALYST],
             "budget.xlsx": ["Quarter, Amount"]}
    ix = build_collection(tmp_path, files)
    ix.document_extractor.extract_text.side_effect = OSError("no file in tests")
    with sqlite3.connect(ix.vector_store.metadata_store.db_path) as conn:
        conn.execute("UPDATE documents SET source_format = 'md' WHERE filename LIKE '%.md'")
        conn.execute("UPDATE documents SET source_format = 'xlsx' WHERE filename LIKE '%.xlsx'")
    for name in files:
        (directory / name).write_text("test", encoding="utf-8")
    return ix


def _ids(ix):
    return {d["filename"]: d["document_id"] for d in ix.list_documents()}


def _analyze_all(ix):
    store = library.research_store(ix)
    for doc in ix.list_documents():
        library.analyze_document("c1", ix, doc["document_id"], store=store)
    papers = [d for d in ix.list_documents() if library.is_paper(d)]
    library.match_library(store, papers, ix.list_documents())
    return store


# ── reading the front matter and the links ──────────────────────────────

def test_front_matter_reads_strings_lists_and_quotes():
    props, body = doclinks.split_front_matter(ENGINEER)
    assert props == {"title": "Platform Engineer", "department": "Platform", "level": "IC3",
                     "reports_to": "Engineering Manager", "skills": ["Go", "SQL"], "location": "Remote"}
    assert body.lstrip().startswith("# Platform Engineer")
    props, _ = doclinks.split_front_matter(ANALYST)
    assert props["reports_to"] == "[[Head of Security]]"
    block, _ = doclinks.split_front_matter("---\ntags:\n  - one\n  - two\n---\nbody")
    assert block == {"tags": ["one", "two"]}
    toml, _ = doclinks.split_front_matter('+++\ntitle = "A page"\n+++\nbody')
    assert toml == {"title": "A page"}


def test_front_matter_is_not_a_yaml_loader():
    # An alias bomb is text to this parser, not a structure to expand.
    bomb = "---\na: &a [x, x, x]\nb: &b [*a, *a, *a]\nc: [*b, *b, *b]\n---\nbody"
    props, _ = doclinks.split_front_matter(bomb)
    assert all(len(str(v)) < 100 for v in props.values())
    assert doclinks.split_front_matter("no front matter here") == ({}, "no front matter here")
    huge = "---\n" + "".join(f"k{i}: v\n" for i in range(500)) + "---\nbody"
    assert len(doclinks.split_front_matter(huge)[0]) <= doclinks.MAX_PROPERTIES


def test_markdown_links_skip_code_and_outside_addresses():
    links = doclinks.links_from_markdown({1: ENGINEER + "\n[Site](https://example.org) [top](#intro) [mail](mailto:a@b)"})
    assert [(l["kind"], l["target"], l["label"]) for l in links] == [
        ("link", "security_head-of-security.md", "Security team"),
        ("link", "onboarding.md", "onboarding guide"),
        ("wiki", "Engineering Manager", "your manager"),
    ]


def test_html_links_are_relative_anchors_only():
    html = b'<a href="policy-4.html">Policy</a><a href="https://example.org">x</a><a href="#top">t</a>'
    assert [(l["target"], l["label"]) for l in doclinks.links_from_html(html)] == [("policy-4.html", "Policy")]


def test_extract_takes_the_record_from_front_matter():
    found = extract.extract_paper({1: MANAGER}, fmt="md", filename="engineering-manager.md")
    assert found["title"] == "Engineering Manager"
    assert found["properties"]["level"] == "M2"
    assert found["properties"]["aliases"] == ["EM"]


# ── matching links to the collection's files ────────────────────────────

def test_links_match_by_file_name_title_alias_and_flattened_folder(indexer):
    store = _analyze_all(indexer)
    ids = _ids(indexer)
    by_target = {(l["document_id"], l["target"]): l for l in store.list_links()}
    eng, mgr, sec, ana = (ids[n] for n in ("platform-engineer.md", "engineering-manager.md",
                                            "security_head-of-security.md", "security_analyst.md"))
    # A path to a folder file, flattened on upload.
    assert by_target[(eng, "security_head-of-security.md")]["matched_document_id"] == sec
    # A wiki link by title, and one by an alias.
    assert by_target[(eng, "Engineering Manager")]["matched_document_id"] == mgr
    assert by_target[(sec, "EM")]["matched_document_id"] == mgr
    # Front matter: an exact title, and a wiki-style value.
    reports = {l["document_id"]: l for l in store.list_links() if l["relation"] == "reports_to"}
    assert reports[eng]["matched_document_id"] == mgr
    assert reports[ana]["matched_document_id"] == sec
    # A name nothing here has, and a file that is not in the collection.
    assert reports[mgr]["matched_document_id"] is None
    assert by_target[(eng, "onboarding.md")]["matched_document_id"] is None


def test_a_plain_value_does_not_match_a_file_by_a_word_in_its_name(indexer):
    # "department: Security" is a property, not a link to security_head-of-security.md.
    store = _analyze_all(indexer)
    department = [l for l in store.list_links() if l["relation"] == "department"]
    assert department and all(l["matched_document_id"] is None for l in department)
    relations = doclinks.relation_keys(store.list_links())
    assert "reports_to" in relations
    assert not relations & {"department", "level", "location", "skills"}


def test_written_links_say_what_they_are_and_flag_missing_files(indexer):
    store = _analyze_all(indexer)
    visible = {d["document_id"] for d in indexer.list_documents()}
    written = doclinks.written_links(store.list_links(), visible)
    eng = _ids(indexer)["platform-engineer.md"]
    mine = {l["target"]: l for l in written if l["document_id"] == eng}
    assert mine["Engineering Manager"]["says"] in ("links to", "reports to")
    assert mine["onboarding.md"]["missing_file"] is True
    assert "department" not in {l.get("relation") for l in written}
    counts = doclinks.link_counts(written)
    assert counts["missing_files"][eng] == 1
    assert counts["linked_from"][_ids(indexer)["engineering-manager.md"]] >= 2


def test_a_hidden_source_drops_out_of_the_links(indexer):
    store = _analyze_all(indexer)
    ids = _ids(indexer)
    visible = {d for n, d in ids.items() if n != "engineering-manager.md"}
    written = doclinks.written_links(store.list_links(), visible)
    assert all(l["document_id"] in visible for l in written)
    assert all(l.get("matched_document_id") in (None, *visible) for l in written)


def test_deleting_a_source_removes_its_links_and_unmatches_links_to_it(indexer):
    store = _analyze_all(indexer)
    ids = _ids(indexer)
    mgr = ids["engineering-manager.md"]
    indexer.vector_store.metadata_store.delete_document(mgr)
    store.prune_orphans()
    links = store.list_links()
    assert all(l["document_id"] != mgr for l in links)
    assert all(l["matched_document_id"] != mgr for l in links)


def test_a_markdown_note_is_a_document_not_a_paper(indexer):
    store = _analyze_all(indexer)
    ids = _ids(indexer)
    doc = next(d for d in indexer.list_documents() if d["document_id"] == ids["engineering-manager.md"])
    paper = store.get_paper(doc["document_id"])
    assert library.source_form(doc, paper) == "document"
    assert library.source_form(doc, {**paper, "doi": "10.5555/x"}) == "paper"


# ── the map ─────────────────────────────────────────────────────────────

def test_the_map_draws_links_and_what_they_name(indexer):
    store = _analyze_all(indexer)
    ids = _ids(indexer)
    docs = indexer.list_documents()
    papers = [d for d in docs if library.is_paper(d)]
    graph = build_graph(store, papers, linkable=docs)
    links = [e for e in graph["edges"] if e.get("kind") == "link" and not e["external"]]
    pair = {(e["source"], e["target"]): e for e in links}
    reports = pair[(ids["platform-engineer.md"], ids["engineering-manager.md"])]
    assert reports["says"] == "reports to"     # the relation wins over a plain link
    assert (ids["security_analyst.md"], ids["security_head-of-security.md"]) in pair
    targets = {n["id"]: n for n in graph["nodes"] if n.get("link_target")}
    missing = [n for n in targets.values() if n["missing_file"]]
    named = [n for n in targets.values() if n["named_only"]]
    assert [n["as_written"] for n in missing] == ["onboarding.md"]
    assert [n["label"] for n in named] == ["VP of Technology"]
    assert graph["stats"]["missing_files"] == 1 and graph["stats"]["link_edges"] >= 4
    node = next(n for n in graph["nodes"] if n["id"] == ids["platform-engineer.md"])
    assert node["form"] == "document" and node["properties"]["department"] == "Platform"
    # Without externals, only the links between drawn sources remain.
    bare = build_graph(store, papers, include_external=False, linkable=docs)
    assert not [n for n in bare["nodes"] if n.get("link_target")]


# ── the API and the MCP tool ────────────────────────────────────────────

@pytest.fixture()
def client(indexer, monkeypatch):
    from api import research as api

    def access(collection_id, user_id, write=False, owner=False):
        if collection_id != "c1":
            raise HTTPException(404, "not found")
        return "owner"

    monkeypatch.setattr(api, "get_indexer", lambda cid: (access(cid, None), indexer)[1])
    monkeypatch.setattr(api, "require_collection_access", access)
    monkeypatch.setattr(api.governance, "require_aup", lambda user: None)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_api_lists_documents_with_their_details_and_links(client, indexer):
    _analyze_all(indexer)
    ids = _ids(indexer)
    listed = client.get("/api/research/papers?collection_id=c1").json()
    stats = listed["stats"]
    assert stats["forms"]["document"] == 4
    assert stats["missing_files"] == 1
    assert "reports_to" in stats["relation_keys"]
    assert {"department", "level"} <= set(stats["property_keys"])
    row = next(p for p in listed["papers"] if p["document_id"] == ids["platform-engineer.md"])
    assert row["form"] == "document"
    assert row["needs_checking"] == {} and row["missing"] == [] and row["suggested_filename"] is None
    assert row["links_out"] >= 2 and row["missing_files"] == 1

    detail = client.get(f"/api/research/papers/{ids['engineering-manager.md']}?collection_id=c1").json()
    froms = {(l["document_id"], l["says"]) for l in detail["linked_from_list"]}
    assert (ids["platform-engineer.md"], "reports to") in froms
    assert (ids["security_head-of-security.md"], "links to") in froms
    to = {l["target"]: l for l in detail["links_to"]}
    assert to["VP of Technology"]["document_id"] is None and to["VP of Technology"]["missing_file"] is False


def test_mcp_document_metadata_carries_a_sources_links(indexer, monkeypatch):
    from services import mcp_server as mcp

    _analyze_all(indexer)
    ids = _ids(indexer)
    monkeypatch.setattr(mcp, "_resolve_collection_id", lambda cid: "c1")
    monkeypatch.setattr(mcp.indexer_manager, "get_indexer", lambda cid: indexer)
    monkeypatch.setattr(mcp.collection_service, "get_collection", lambda cid: {"id": cid})
    out = mcp.get_document_metadata(ids["platform-engineer.md"])
    links = out["links"]
    assert links["read_by_library"] is True
    assert links["properties"]["department"] == "Platform"
    says = {(l["title"], l["says"]) for l in links["links_to"]}
    assert ("Engineering Manager", "reports to") in says
    assert any(l["missing_file"] and l["as_written"] == "onboarding.md" for l in links["links_to"])
    back = mcp.get_document_metadata(ids["engineering-manager.md"])["links"]["linked_from"]
    assert {l["document_id"] for l in back} >= {ids["platform-engineer.md"], ids["security_head-of-security.md"]}
    with pytest.raises(ValueError):
        mcp.get_document_metadata("no-such-document")


def test_the_network_of_notes_speaks_of_links_not_citations(indexer):
    from services.research import network

    store = _analyze_all(indexer)
    docs = indexer.list_documents()
    graph = build_graph(store, [d for d in docs if library.is_paper(d)], linkable=docs)
    out = network.citation_network(graph)
    assert out["graph"] == "links"
    assert "linked from" in out["definitions"]["pagerank"]
    assert "points and" in out["reliability"]["note"]           # a missing file is no "work"
    sentences = " ".join(row["sentence"] for row in out["brokers"] + out["key_nodes"] if row.get("sentence"))
    assert sentences and "cited" not in sentences.lower()
    papers_only = {**graph, "edges": [{**e, "kind": "citation"} for e in graph["edges"]]}
    assert network.citation_network(papers_only)["graph"] == "citation"
