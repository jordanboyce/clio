"""Hardening tests for Library analysis stability, document-title renaming,
and R&D / nuclear technical report workflows (NUREG, INL, EPRI, NEI, ADAMS)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from services.research import doclinks, extract, jobs, library, naming
from services.research.store import ResearchStore
from tests.coverage_support import build_collection
from tests.test_research import _quiet, client, docs_dir, indexer  # noqa: F401


def _store(path: Path) -> ResearchStore:
    from services.metadata_store import MetadataStore
    MetadataStore(path)
    return ResearchStore(path)


# ── analysis & store stability ──────────────────────────────────────────

def test_store_recovers_when_metadata_db_is_recreated_at_same_path(tmp_path):
    db_path = tmp_path / "metadata.db"
    store = _store(db_path)
    store.upsert_paper("d1", title="Original Title", analyzed_at="2026-12-01T00:00:00+00:00")
    assert store.get_paper("d1")["title"] == "Original Title"

    # Simulate deleting and recreating a collection with the same ID/path.
    db_path.unlink()
    from services.metadata_store import MetadataStore
    MetadataStore(db_path)

    # Even an existing ResearchStore handle or fresh instance recovers schema cleanly.
    rebuilt = ResearchStore(db_path)
    rebuilt.upsert_paper("d2", title="Fresh Title", analyzed_at="2026-12-02T00:00:00+00:00")
    assert rebuilt.get_paper("d2")["title"] == "Fresh Title"


def test_analyze_jobs_are_not_blocked_by_slow_llm_review_jobs(tmp_path):
    """Model-free analyze jobs run on their own slot pool so an overnight
    review job never starves fast metadata extraction."""
    store = _store(tmp_path / "m.db")
    review_started = threading.Event()
    release_review = threading.Event()
    analyze_done = threading.Event()

    def slow_review(_doc, _jid):
        review_started.set()
        release_review.wait(timeout=5.0)

    def fast_analyze(_doc, _jid):
        analyze_done.set()

    review_job = jobs.start_job(
        collection_id="c-slow", store=store, kind="brief",
        documents=[{"document_id": "r1", "filename": "r1.pdf"}],
        work=slow_review, params={},
    )
    assert review_started.wait(timeout=3.0)

    analyze_job = jobs.start_job(
        collection_id="c-fast", store=store, kind="analyze",
        documents=[{"document_id": "a1", "filename": "a1.pdf"}],
        work=fast_analyze, params={},
    )
    try:
        assert analyze_done.wait(timeout=3.0), "analyze job was starved by slow review job"
        jobs.wait_for(analyze_job["job_id"], timeout=5.0)
        assert store.get_job(analyze_job["job_id"])["status"] == "done"
    finally:
        release_review.set()
        jobs.wait_for(review_job["job_id"], timeout=5.0)


def test_mid_document_job_cancellation_marks_cancelled_not_failed(tmp_path):
    store = _store(tmp_path / "m.db")
    started = threading.Event()

    def work(_doc, job_id):
        started.set()
        for _ in range(50):
            if jobs.is_cancelled(job_id):
                raise jobs.JobCancelled()
            time.sleep(0.02)

    job = jobs.start_job(
        collection_id="c-cancel", store=store, kind="analyze",
        documents=[{"document_id": "d1", "filename": "big.pdf"}],
        work=work, params={},
    )
    assert started.wait(timeout=3.0)
    jobs.cancel_job(store, job["job_id"])
    jobs.wait_for(job["job_id"], timeout=5.0)
    final = store.get_job(job["job_id"])
    assert final["status"] == "cancelled"
    assert final["failed"] == 0
    assert final["errors"] == []


def test_analyze_many_deduplicates_documents_already_in_flight(client, monkeypatch):
    gate = threading.Event()
    started = threading.Event()

    def slow_analyze(collection_id, ix, doc_id, use_registry=True, store=None, cancel_check=None):
        started.set()
        gate.wait(timeout=5.0)
        return {}

    monkeypatch.setattr(library, "analyze_document", slow_analyze)
    first = client.post("/api/research/analyze?collection_id=c1", json={"only_new": False})
    assert first.status_code == 202
    job_id = first.json()["job"]["job_id"]
    assert started.wait(timeout=3.0)

    # Second request for the same collection while first is active reuses the live job.
    second = client.post("/api/research/analyze?collection_id=c1", json={"only_new": False})
    assert second.status_code == 202
    assert second.json().get("already_running") is True
    assert second.json()["job"]["job_id"] == job_id

    gate.set()
    jobs.wait_for(job_id, timeout=5.0)


def test_paper_pages_skips_rereading_oversized_files(tmp_path, monkeypatch):
    from services.collection_service import collection_service

    docs_path = tmp_path / "docs"
    docs_path.mkdir()
    big = docs_path / "huge.pdf"
    big.write_bytes(b"x" * 1024)
    monkeypatch.setattr(collection_service, "get_documents_path", lambda cid: docs_path)
    monkeypatch.setattr(library, "MAX_REREAD_BYTES", 512)

    ix = MagicMock()
    ix.vector_store.metadata_store.get_chunks_by_document.return_value = [
        {"page_number": 1, "text": "Fallback chunk text from index"}
    ]
    doc = {"document_id": "d1", "filename": "huge.pdf", "extraction_method": "text"}
    pages = library.paper_pages("c1", ix, doc)
    assert pages == {1: "Fallback chunk text from index"}
    ix.document_extractor.extract_text.assert_not_called()


def test_request_shutdown_cancels_and_drains_live_jobs(tmp_path):
    store = _store(tmp_path / "m.db")
    started = threading.Event()

    def work(_doc, job_id):
        started.set()
        while not jobs.is_cancelled(job_id):
            time.sleep(0.02)
        raise jobs.JobCancelled()

    job = jobs.start_job(
        collection_id="c-shut", store=store, kind="analyze",
        documents=[{"document_id": "d1", "filename": "d1.pdf"}],
        work=work, params={},
    )
    assert started.wait(timeout=3.0)
    jobs.request_shutdown(timeout=3.0)
    assert not jobs.is_live(job["job_id"])
    assert store.get_job(job["job_id"])["status"] == "cancelled"


# ── R&D / NIVA technical report extraction, cross-linking & naming ──────

NUREG_COVER = """U.S. Nuclear Regulatory Commission
NUREG/CR-6850
EPRI 1011989
Revision 2
Fire PRA Methodology for Nuclear Power Facilities
Final Report
September 2005

Abstract
This report documents state-of-the-art methods, tools, and data for conducting a fire probabilistic risk assessment for commercial nuclear power plant applications across operating modes.
"""

INL_REPORT = """Idaho National Laboratory
INL/EXT-21-64321
Rev. 1
Advanced Reactor Thermal Hydraulics Benchmark Evaluation
October 2021

Abstract
We evaluate coupled thermal-hydraulic and neutronics benchmark cases for sodium-cooled fast reactors under transient loss-of-flow conditions and compare results with historical EBR-II data.

References
[1] U.S. Nuclear Regulatory Commission, Fire PRA Methodology for Nuclear Power Facilities, NUREG/CR-6850, 2005.
[2] Nuclear Energy Institute, Diverse and Flexible Coping Strategies (FLEX) Implementation Guide, NEI 12-06, 2016.
"""


def test_extracts_technical_report_number_revision_and_issuing_org():
    rec = extract.extract_paper({1: NUREG_COVER}, fmt="pdf", filename="ML052580075.pdf")
    assert rec["kind"] == "report"
    assert rec["report_number"] == "NUREG/CR-6850"
    assert rec["revision"] == "Rev. 2"
    assert rec["organization"] == "U.S. Nuclear Regulatory Commission"
    assert rec["year"] == 2005
    assert rec["provenance"]["report_number"]["source"] == "paper"
    assert rec["provenance"]["revision"]["source"] == "paper"


def test_extracts_adams_accession_from_filename_when_not_in_text():
    rec = extract.extract_paper(
        {1: "Reactor Vessel Internals Inspection Summary\nAbstract\nSummary of ultrasonic inspection findings across weld zones and baffle-former bolts during refueling outage 24."},
        fmt="pdf",
        filename="ML21045A123.pdf",
    )
    assert rec["report_number"] == "ML21045A123"
    assert rec["kind"] == "report"
    assert rec["provenance"]["report_number"]["detail"] == "named in the file name"


def test_match_library_cross_links_reports_by_report_number(tmp_path, monkeypatch):
    from services.collection_service import collection_service

    directory = tmp_path / "documents"
    directory.mkdir()
    monkeypatch.setattr(collection_service, "get_documents_path", lambda cid: directory)
    ix = build_collection(tmp_path, {
        "nureg.pdf": [NUREG_COVER],
        "inl.pdf": [INL_REPORT],
    })
    ix.document_extractor.extract_text.side_effect = OSError("use chunks")
    store = library.research_store(ix)
    docs = ix.list_documents()
    by_name = {d["filename"]: d["document_id"] for d in docs}
    for d in docs:
        library.analyze_document("c1", ix, d["document_id"], use_registry=False, store=store)

    matched = library.match_library(store, docs)
    assert matched >= 1
    refs = store.list_references(by_name["inl.pdf"], kind="reference")
    nureg_ref = next(r for r in refs if "NUREG/CR-6850" in r["raw_text"])
    assert nureg_ref["matched_document_id"] == by_name["nureg.pdf"]
    assert nureg_ref["match_reason"] == "same report number"
    assert nureg_ref["status"] == "in_library"


def test_naming_supports_report_number_organization_and_title_presets():
    paper = {
        "title": "Fire PRA Methodology for Nuclear Power Facilities",
        "authors": [],
        "year": 2005,
        "details": {
            "report_number": "NUREG/CR-6850",
            "organization": "U.S. Nuclear Regulatory Commission",
        },
    }
    assert naming.suggest_title_filename(paper, "ML052580075.pdf") == \
        "Fire PRA Methodology for Nuclear Power Facilities.pdf"
    assert naming.suggest_filename(paper, "ML052580075.pdf", "{report_number} - {title}") == \
        "NUREG-CR-6850 - Fire PRA Methodology for Nuclear Power Facilities.pdf"
    assert naming.suggest_filename(paper, "ML052580075.pdf") == \
        "2005 - NRC - Fire PRA Methodology for Nuclear Power Facilities.pdf"
    assert naming.suggest_filename(paper, "ML052580075.pdf", "{organization} - {year} - {title}") == \
        "NRC - 2005 - Fire PRA Methodology for Nuclear Power Facilities.pdf"


def test_document_links_survive_renaming_source_to_title(tmp_path, monkeypatch):
    from services.collection_service import collection_service

    directory = tmp_path / "documents"
    directory.mkdir()
    monkeypatch.setattr(collection_service, "get_documents_path", lambda cid: directory)
    note_a = "---\ntitle: Coolant Chemistry Procedure\n---\n# Coolant Chemistry Procedure\nSee [pump guide](doc_002.md).\n"
    note_b = "---\ntitle: Primary Coolant Pump Maintenance\n---\n# Primary Coolant Pump Maintenance\nDetails.\n"
    ix = build_collection(tmp_path, {"doc_001.md": [note_a], "doc_002.md": [note_b]})
    ix.document_extractor.extract_text.side_effect = OSError("use chunks")
    import sqlite3
    with sqlite3.connect(ix.vector_store.metadata_store.db_path) as conn:
        conn.execute("UPDATE documents SET source_format = 'md'")
    for name in ("doc_001.md", "doc_002.md"):
        (directory / name).write_text("x", encoding="utf-8")

    store = library.research_store(ix)
    docs = ix.list_documents()
    by_name = {d["filename"]: d["document_id"] for d in docs}
    for d in docs:
        library.analyze_document("c1", ix, d["document_id"], use_registry=False, store=store)
    library.match_library(store, docs)

    # Rename doc_002.md to its actual document title.
    renamed = naming.rename_document("c1", ix, by_name["doc_002.md"],
                                     "Primary Coolant Pump Maintenance.md", store=store)
    assert renamed["filename"] == "Primary Coolant Pump Maintenance.md"

    # Re-matching keeps the Markdown link [pump guide](doc_002.md) resolved!
    docs_after = ix.list_documents()
    doclinks.match_links(store, docs_after)
    links = store.list_links(document_id=by_name["doc_001.md"])
    assert any(l["target"] == "doc_002.md" and l["matched_document_id"] == by_name["doc_002.md"] for l in links)


def test_api_exposes_title_filename_and_presets_and_renames_documents_by_title(client):
    # Analyze the collection first so records have titles.
    res = client.post("/api/research/analyze?collection_id=c1", json={"only_new": False})
    assert res.status_code == 202
    jobs.wait_for(res.json()["job"]["job_id"])

    listed = client.get("/api/research/papers?collection_id=c1").json()
    assert listed["naming"]["presets"]
    assert any(p["pattern"] == "{title}" for p in listed["naming"]["presets"])
    with_title = [p for p in listed["papers"] if p["title"]]
    assert with_title
    assert all(p["title_filename"] for p in with_title)

    # Batch rename using the {title} pattern works cleanly.
    target = with_title[0]
    dry = client.post("/api/research/rename?collection_id=c1", json={
        "document_ids": [target["document_id"]],
        "pattern": "{title}",
        "dry_run": True,
    }).json()
    assert len(dry["renamed"]) == 1
    assert dry["renamed"][0]["filename"] == target["title_filename"]
