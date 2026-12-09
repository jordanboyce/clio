"""Tests for the static knowledge graph (include=graph), showcase/insights
(include=showcase), portable showcase JSON export, and the browser components
(<clio-source-map>, <clio-graph>, <clio-chat>) in headless Chromium."""

import json
import sqlite3
import time

from services import static_export as se
from services.collection_service import collection_service
from services.portable_export import build_portable_export
from services.static_export import answers as static_answers
from tests.browser_harness import static_server
from tests.test_collection_bundle import env  # noqa: F401
from tests.test_static_export import _public, kit, site  # noqa: F401
from tests.test_static_reader import _add


def _first_chunk_id(cid: str, doc_id: str) -> str:
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT chunk_id FROM chunks WHERE document_id=? ORDER BY id LIMIT 1",
            (doc_id,),
        ).fetchone()[0]


def test_graph_and_showcase_exports_are_rich_deterministic_and_gate_safe(kit, site, tmp_path):
    cid, ids = _public(site)
    # Add extra sources with distinctive shared concepts and a held/non-public source to test leakage.
    pub_a = _add(
        cid,
        "leave-guide.txt",
        "The Regional Analysis Unit approves 25 days of annual leave each year for full-time staff. "
        "Staff submit leave requests through the Regional Analysis Unit portal.",
    )
    pub_b = _add(
        cid,
        "travel-guide.txt",
        "The Regional Analysis Unit reimburses train fares and hotel stays within 14 days of submission. "
        "Staff attach receipts to the Regional Analysis Unit travel claim.",
    )
    held_doc = _add(
        cid,
        "secret-held-file.txt",
        "TOPSECRET_HELD_TOKEN_XYZ belongs exclusively to a quarantined source.",
    )
    internal_doc = _add(
        cid,
        "internal-only-memo.txt",
        "INTERNAL_STRICT_TOKEN_ABC is restricted to internal staff only.",
    )
    db = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE documents SET filename='policies/leave-guide.txt' WHERE document_id=?", (pub_a,))
        conn.execute("UPDATE documents SET filename='policies/travel-guide.txt' WHERE document_id=?", (pub_b,))
        conn.execute("UPDATE documents SET policy_status='quarantined' WHERE document_id=?", (held_doc,))
        conn.execute("UPDATE documents SET sensitivity='internal' WHERE document_id=?", (internal_doc,))

    # Save and approve a verified Q&A with follow-up questions and tags.
    chunk_a = _first_chunk_id(cid, pub_a)
    row = static_answers.add_answer(
        cid,
        "How many days of annual leave do staff get?",
        "Full-time staff receive 25 days of annual leave each year [Source 1].",
        [chunk_a],
        actor="owner",
        followups=["How do staff submit leave requests?", "How quickly are travel claims reimbursed?"],
        tags=["leave", "policy"],
    )
    static_answers.approve_answer(cid, row["id"], actor="owner", approved=True)

    # Also save an UNAPPROVED answer — must never leak into insights.json.
    static_answers.add_answer(
        cid,
        "UNAPPROVED_SECRET_QUESTION?",
        "Full-time staff receive 25 days of annual leave [Source 1].",
        [chunk_a],
        actor="owner",
    )

    out_a = tmp_path / "a"
    out_b = tmp_path / "b"
    m_a, detail = se.write_export(cid, out_a, confirm_public=True, site=True, include="reader,graph,showcase,answers")
    time.sleep(1.1)
    se.write_export(cid, out_b, confirm_public=True, site=True, include="reader,graph,showcase,answers")

    assert "graph" in detail["include"] and "showcase" in detail["include"]
    # Byte-for-byte determinism for graph.json and insights.json (no timestamps inside).
    assert (out_a / "search/graph.json").read_bytes() == (out_b / "search/graph.json").read_bytes()
    assert (out_a / "search/insights.json").read_bytes() == (out_b / "search/insights.json").read_bytes()

    # Verify manifest entries & enriched document metadata (format, folder).
    by_id = {d["id"]: d for d in m_a["documents"]}
    assert by_id[pub_a]["format"] == "txt"
    assert by_id[pub_a]["folder"] == "policies"
    assert by_id[pub_a]["reader"].startswith("read/")

    # Verify graph.json structure.
    graph = json.loads((out_a / "search/graph.json").read_text(encoding="utf-8"))
    assert graph["schema"] == "clio-static-graph/1"
    assert "sources" in graph["available_lenses"]
    assert "concepts" in graph["available_lenses"]
    src_nodes = {n["id"]: n for n in graph["lenses"]["sources"]["nodes"]}
    assert pub_a in src_nodes and pub_b in src_nodes
    assert held_doc not in src_nodes and internal_doc not in src_nodes
    for n in src_nodes.values():
        assert 0.0 <= n["x"] <= 1.0 and 0.0 <= n["y"] <= 1.0
    concept_labels = [n["label"] for n in graph["lenses"]["concepts"]["nodes"]]
    assert any("Regional Analysis Unit" in lbl for lbl in concept_labels)

    # Verify insights.json structure (sources, themes, highlights, simulated chat).
    insights = json.loads((out_a / "search/insights.json").read_text(encoding="utf-8"))
    assert insights["schema"] == "clio-static-insights/1"
    assert len(insights["sources"]) == len(m_a["documents"])
    assert len(insights["highlights"]) >= 2
    assert any("Regional Analysis Unit" in t["label"] for t in insights["themes"])
    assert insights["graph"]["file"] == "graph.json"
    assert len(insights["chat"]["answers"]) == 1
    qa = insights["chat"]["answers"][0]
    assert qa["question"] == "How many days of annual leave do staff get?"
    assert qa["followups"] == ["How do staff submit leave requests?", "How quickly are travel claims reimbursed?"]
    assert qa["tags"] == ["leave", "policy"]
    assert any(s["kind"] == "verified_answer" for s in insights["chat"]["starters"])

    # Strict gate verification: held, non-public, and unapproved content appears in NO exported file.
    for path in (out_a / "search").rglob("*"):
        if not path.is_file() or path.suffix == ".bin":
            continue
        blob = path.read_text(encoding="utf-8", errors="ignore")
        for forbidden in (
            held_doc, internal_doc, "secret-held-file", "internal-only-memo",
            "TOPSECRET_HELD_TOKEN_XYZ", "INTERNAL_STRICT_TOKEN_ABC", "UNAPPROVED_SECRET_QUESTION",
        ):
            assert forbidden not in blob, f"{forbidden} leaked into {path.name}"


def test_portable_showcase_json_export_supports_scoping(kit, site):
    cid, ids = _public(site)
    extra = _add(cid, "briefing.txt", "The Atlas Committee oversees safety reviews across all stations.")
    raw, filename, media_type, detail = build_portable_export(cid, "showcase_json", document_ids=[extra])
    assert filename.endswith(".insights.json")
    assert media_type == "application/json; charset=utf-8"
    assert detail["scoped"] is True and detail["sources"] == 1
    payload = json.loads(raw.decode("utf-8"))
    assert payload["schema"] == "clio-static-insights/1"
    assert [s["id"] for s in payload["sources"]] == [extra]
    assert "knowledge_graph" in payload
    assert [n["id"] for n in payload["knowledge_graph"]["lenses"]["sources"]["nodes"]] == [extra]


def test_showcase_web_components_work_in_browser_under_strict_csp(kit, site, browser, tmp_path):
    cid, ids = _public(site)
    pub_a = _add(
        cid,
        "leave.txt",
        "The Regional Analysis Unit approves 25 days of annual leave each year for full-time staff. "
        "Staff submit leave requests through the Regional Analysis Unit portal.",
    )
    _add(
        cid,
        "xss-check.txt",
        "The Regional Analysis Unit checks <img src=x onerror=window.__xss=1> payloads as plain text.",
    )
    chunk_a = _first_chunk_id(cid, pub_a)
    row = static_answers.add_answer(
        cid,
        "How many days of annual leave do staff get?",
        "Full-time staff receive 25 days of annual leave each year [Source 1].",
        [chunk_a],
        actor="owner",
        followups=["What does the Regional Analysis Unit do?"],
    )
    static_answers.approve_answer(cid, row["id"], actor="owner", approved=True)

    out = tmp_path / "site"
    se.write_export(cid, out, confirm_public=True, site=True, include="reader,graph,showcase,answers")

    with static_server(out) as server:
        page = browser.page()
        page.goto(server.url("index.html"))

        # 1. Search + live curved-arc <clio-source-map>
        page.wait_for("document.querySelector('clio-source-map')?.shadowRoot?.querySelectorAll('.tile').length >= 3")
        page.wait_for("!document.querySelector('clio-search').shadowRoot.querySelector('input').disabled")
        page.type_into("document.querySelector('clio-search').shadowRoot.querySelector('input')", "annual leave")
        matched_tiles = page.wait_for(
            "document.querySelector('clio-source-map').shadowRoot.querySelectorAll('.tile.matched').length || null"
        )
        assert matched_tiles >= 1
        arcs = page.wait_for(
            "document.querySelector('clio-source-map').shadowRoot.querySelectorAll('path.arc').length || null"
        )
        assert arcs >= 1

        # 2. Simulated Chat (<clio-chat>) synced with <clio-source-map>
        page.eval("document.querySelector('button[data-view=\"chat\"]').click()")
        page.wait_for("document.querySelector('clio-chat')?.shadowRoot?.querySelectorAll('.chip.verified').length >= 1")
        page.eval("document.querySelector('clio-chat').shadowRoot.querySelector('.chip.verified').click()")
        answer_text = page.wait_for(
            "document.querySelector('clio-chat').shadowRoot.querySelector('.turn-assistant .answer-body')?.textContent || null"
        )
        assert "25 days of annual leave" in answer_text
        # Follow-up question chip renders inside the assistant turn.
        followups = page.eval(
            "document.querySelector('clio-chat').shadowRoot.querySelectorAll('.followups .chip').length"
        )
        assert followups == 1
        # The paired source map highlights the cited source for that chat turn.
        chat_map_matched = page.wait_for(
            "document.querySelector('#panel-chat clio-source-map').shadowRoot.querySelectorAll('.tile.matched').length || null"
        )
        assert chat_map_matched >= 1

        # 3. Interactive Knowledge Graph (<clio-graph>)
        page.eval("document.querySelector('button[data-view=\"graph\"]').click()")
        node_count = page.wait_for(
            "document.querySelector('clio-graph')?.shadowRoot?.querySelectorAll('g.node').length || null"
        )
        assert node_count >= 3
        # Switch to Concepts lens and click a node to open the inspector.
        page.eval("document.querySelector('clio-graph').shadowRoot.querySelector('button[data-lens=\"concepts\"]').click()")
        concept_nodes = page.wait_for(
            "document.querySelector('clio-graph').shadowRoot.querySelectorAll('g.node').length || null"
        )
        assert concept_nodes >= 1
        page.eval("document.querySelector('clio-graph').shadowRoot.querySelector('g.node').dispatchEvent(new MouseEvent('click', { bubbles: true }))")
        inspector_title = page.wait_for(
            "document.querySelector('clio-graph').shadowRoot.querySelector('.inspector-title')?.textContent || null"
        )
        assert inspector_title

        # 4. Highlights view
        page.eval("document.querySelector('button[data-view=\"highlights\"]').click()")
        hl_cards = page.wait_for("document.querySelectorAll('#panel-highlights .hl-card').length || null")
        assert hl_cards >= 2

        # 5. Strict CSP, zero JS errors, zero XSS, zero external requests.
        assert page.eval("window.__xss") is None
        assert page.dialogs() == []
        assert page.console() == []
        assert all(u.startswith(server.url()) for u in page.requested())
        page.close()
