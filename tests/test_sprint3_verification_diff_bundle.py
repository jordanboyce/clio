"""Sprint 3 verification tests:
- Pillar 4: Claim-level citation_id verification ledger (annotate_claim_verification)
- Pillar 1: Section-aligned cross-revision diff engine + quantitative delta extraction
  (Tech Spec Rev 12 vs Rev 14, NUREG Rev 1 vs Rev 2) + classification ceiling enforcement
  + compare_document_revisions MCP tool + GET /api/workbench/revisions/diff
- Pillar 4: Immutable Verification Bundle v2 (clio.evidence-packet.v2) JSON / Markdown /
  pure-Python offline PDF + SHA-256 tamper verification + workbench bundle export endpoint
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from adapters.pra_saphire import basis_linker
from adapters.regulatory_nrc.revision_diff import (
    diff_document_revisions,
    diff_family_revisions,
    extract_numeric_deltas,
)
from services.answer_check import annotate_claim_verification
from services.chunker import TextChunker
from services.document_extractor import DocumentExtractor
from services.evidence_packet import (
    SCHEMA_VERSION_V2,
    build_verification_bundle,
    render_bundle_markdown,
    render_bundle_pdf,
    verify_packet,
)
from services.indexing.indexer import DocumentIndexer
from services.vector_store import VectorStore
from tests.test_sprint1_traceability_workbench import (
    _NullEmbedder,
    _make_minimal_pdf,
    _make_sample_mard_zip,
)


@pytest.fixture()
def sprint3_indexer(tmp_path: Path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "enable_pra", True)
    index_dir = tmp_path / "indexes"
    docs_dir = tmp_path / "documents"
    index_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)

    embedder = _NullEmbedder()
    store = VectorStore(index_dir=index_dir, embedding_dim=embedder.embedding_dim)
    indexer = DocumentIndexer(
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(chunk_size=1200, chunk_overlap=80),
        embedding_service=embedder,
        vector_store=store,
    )
    indexer.collection_id = "default"
    return indexer, docs_dir


def test_claim_level_verification_binds_citation_ids_and_flags_unverified_synthesis():
    sources = [
        {
            "filename": "NUREG-CR-6928_Rev1.pdf",
            "page_number": 1,
            "citation_id": "cit_1111222233334444",
            "text_snippet": "AFW Motor-Driven Pump AFW-MDP-A-FS demand probability is 7.94E-04 with 24 hr mission time.",
        }
    ]
    answer = (
        "Pump AFW-MDP-A-FS has a 24 hour mission time [Source 1]. "
        "Diesel generator EDG-9Z requires 999 hours of runtime without a citation. "
        "Pump AFW-MDP-A-FS must not be credited [Source 1]."
    )
    ledger = annotate_claim_verification(answer, sources)
    assert len(ledger) == 3

    assert ledger[0]["status"] == "verified"
    assert ledger[0]["citation_ids"] == ["cit_1111222233334444"]
    assert ledger[0]["missing"] == []

    assert ledger[1]["status"] == "unverified_synthesis"
    assert ledger[1]["citation_ids"] == []
    assert "999" in ledger[1]["missing"] or "EDG-9Z" in ledger[1]["missing"]

    assert ledger[2]["status"] == "mismatch"
    assert ledger[2]["reason"] == "polarity_mismatch"
    assert ledger[2]["citation_ids"] == ["cit_1111222233334444"]


def test_extract_numeric_deltas_detects_surveillance_intervals_and_probabilities():
    deltas = extract_numeric_deltas(
        "SR 3.8.1.2 Verify EDG-1B starts every 31 days. Failure probability 7.94E-04/d.",
        "SR 3.8.1.2 Verify EDG-1B starts every 60 days. Failure probability 1.09E-03/d.",
    )
    summaries = {d["summary"] for d in deltas}
    assert "31 days -> 60 days" in summaries
    assert any("7.94E-04" in s and "1.09E-03" in s for s in summaries)


def test_cross_revision_diff_family_and_classification_ceiling(sprint3_indexer):
    indexer, docs_dir = sprint3_indexer

    ts_r12 = _make_minimal_pdf(
        docs_dir / "TechSpec_3.8.1_Rev12.pdf",
        [
            "Section 3.8.1 AC Sources - Operating",
            "SR 3.8.1.2 Verify Emergency Diesel Generator EDG-1B starts every 31 days.",
            "LCO 3.8.1 Completion Time is 72 hours.",
        ],
    )
    ts_r14 = _make_minimal_pdf(
        docs_dir / "TechSpec_3.8.1_Rev14.pdf",
        [
            "Section 3.8.1 AC Sources - Operating",
            "SR 3.8.1.2 Verify Emergency Diesel Generator EDG-1B starts every 60 days.",
            "LCO 3.8.1 Completion Time is 72 hours.",
        ],
    )

    doc_r12 = indexer.index_document(
        document_path=ts_r12,
        filename=ts_r12.name,
        collection_id="default",
    )
    doc_r14 = indexer.index_document(
        document_path=ts_r14,
        filename=ts_r14.name,
        collection_id="default",
    )
    store = indexer.vector_store.metadata_store
    # Ensure classification tier is persisted as PROPRIETARY on revisions
    store.traceability.upsert_document_revision(
        document_id=doc_r12.document_id,
        filename=ts_r12.name,
        content_sha256=store.traceability.get_document_revision(doc_r12.document_id)["content_sha256"],
        classification="PROPRIETARY",
    )
    store.traceability.upsert_document_revision(
        document_id=doc_r14.document_id,
        filename=ts_r14.name,
        content_sha256=store.traceability.get_document_revision(doc_r14.document_id)["content_sha256"],
        classification="PROPRIETARY",
    )

    rev12 = store.traceability.get_document_revision(doc_r12.document_id)
    rev14 = store.traceability.get_document_revision(doc_r14.document_id)
    assert rev12["doc_family_id"] == rev14["doc_family_id"]

    # Classification ceiling MUST block PUBLIC callers from diffing PROPRIETARY revisions
    with pytest.raises(PermissionError):
        diff_document_revisions(store, doc_r12.document_id, doc_r14.document_id, classification_ceiling="PUBLIC")

    diff = diff_family_revisions(
        store,
        rev12["doc_family_id"],
        from_rev="Rev 12",
        to_rev="Rev 14",
        classification_ceiling="PROPRIETARY",
    )
    assert diff["from_revision"]["revision_label"] == "Rev 12"
    assert diff["to_revision"]["revision_label"] == "Rev 14"
    assert diff["summary"]["modified"] >= 1
    assert any("31 days" in d["from"] and "60 days" in d["to"] for d in diff["numeric_deltas"])
    assert diff["sections"][0]["from_citation_id"].startswith("cit_")
    assert diff["sections"][0]["to_citation_id"].startswith("cit_")


def test_verification_bundle_v2_json_markdown_offline_pdf_and_tamper_detection(sprint3_indexer):
    indexer, docs_dir = sprint3_indexer

    nureg_r1 = _make_minimal_pdf(
        docs_dir / "NUREG-CR-6928_Rev1.pdf",
        [
            "Table A-1 Motor-Driven Pump Reliability Parameters",
            "NUREG/CR-6928 AFW-MDP-A-FS Motor-Driven Pump Fail to Start Mean = 7.94E-04.",
            "Mission time 24 hr.",
        ],
    )
    mard_zip = _make_sample_mard_zip(docs_dir / "DEMO-PWR.zip")
    doc_r1 = indexer.index_document(document_path=nureg_r1, filename=nureg_r1.name, collection_id="default")
    indexer.index_document(document_path=mard_zip, filename=mard_zip.name, collection_id="default")

    spans = indexer.vector_store.metadata_store.traceability.list_spans_for_document(doc_r1.document_id)
    assert spans
    cit_id = spans[0]["citation_id"]

    basis_linker.record_verified_trace(
        indexer,
        entity_id="pra:DEMO-PWR:BasicEvent:AFW-MDP-A-FS",
        citation_id=cit_id,
        reviewer_id="eng-alice",
        rationale="Verified against NUREG/CR-6928 Table A-1.",
        collection_id="default",
    )
    basis = basis_linker.lookup_pra_entity_basis(
        indexer,
        project_id="DEMO-PWR",
        entity_type="BasicEvent",
        entity_id="AFW-MDP-A-FS",
        collection_id="default",
    )
    chain = indexer.vector_store.metadata_store.traceability.verify_audit_chain()

    bundle = build_verification_bundle(
        bundle_kind="pra_entity_basis",
        collection="default",
        entity=basis["entity"],
        basis_summary=basis["basis_summary"],
        links=basis["links"],
        verifications=basis["verifications"],
        audit_chain=chain,
        prompt_model_meta={"embedding_model": "bge-small", "reranker_model": "bge-reranker"},
        exported_by="eng-alice",
    )
    assert bundle["schema"] == SCHEMA_VERSION_V2
    verified = verify_packet(bundle)
    assert verified["valid"] is True
    assert verified["audit_chain_valid"] is True

    # Tamper detection: alter rationale after export -> verify_packet fails closed
    tampered = json.loads(json.dumps(bundle))
    tampered["payload"]["links"][0]["rationale"] = "Tampered rationale"
    assert verify_packet(tampered)["valid"] is False

    # Markdown output contains hashes, entity ID, reviewer sign-off, and verbatim excerpt
    md = render_bundle_markdown(bundle)
    assert "# Clio Engineering Verification Bundle" in md
    assert "AFW-MDP-A-FS" in md
    assert bundle["integrity"]["digest"] in md
    assert "eng-alice" in md
    assert cit_id in md

    # Offline pure-Python PDF renders valid PDF 1.4 bytes readable by pdfplumber
    pdf_bytes = render_bundle_pdf(bundle)
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_bytes
    pdf_path = docs_dir / "bundle_out.pdf"
    pdf_path.write_bytes(pdf_bytes)
    import pdfplumber

    with pdfplumber.open(pdf_path) as pdf:
        assert len(pdf.pages) >= 1
        extracted = "\n".join(p.extract_text() or "" for p in pdf.pages)
        assert "AFW-MDP-A-FS" in extracted
        assert bundle["integrity"]["digest"][:16] in extracted


def test_workbench_rest_diff_bundle_and_mcp_compare_revisions(sprint3_indexer, monkeypatch):
    import main
    from services import mcp_server

    indexer, docs_dir = sprint3_indexer

    r1 = _make_minimal_pdf(
        docs_dir / "NUREG-CR-6928_Rev1.pdf",
        ["Table A-1 Pump Data", "AFW-MDP-A-FS mean probability 7.94E-04 with 24 hr mission."],
    )
    r2 = _make_minimal_pdf(
        docs_dir / "NUREG-CR-6928_Rev2.pdf",
        ["Table A-1 Pump Data", "AFW-MDP-A-FS mean probability 1.09E-03 with 24 hr mission."],
    )
    mard_zip = _make_sample_mard_zip(docs_dir / "DEMO-PWR.zip")
    doc_r1 = indexer.index_document(document_path=r1, filename=r1.name, collection_id="default")
    doc_r2 = indexer.index_document(document_path=r2, filename=r2.name, collection_id="default")
    indexer.index_document(document_path=mard_zip, filename=mard_zip.name, collection_id="default")

    monkeypatch.setattr("api.workbench.get_indexer", lambda cid="default": indexer)
    monkeypatch.setattr(mcp_server.indexer_manager, "get_indexer", lambda cid="default": indexer)
    monkeypatch.setattr(mcp_server, "_resolve_collection_id", lambda cid=None: "default")

    client = TestClient(main.app)

    # REST revision diff
    diff_resp = client.get(
        "/api/workbench/revisions/diff",
        params={"collection_id": "default", "from_doc_id": doc_r1.document_id, "to_doc_id": doc_r2.document_id},
    )
    assert diff_resp.status_code == 200
    diff_body = diff_resp.json()
    assert diff_body["summary"]["modified"] >= 1
    assert any("7.94E-04" in d["from"] and "1.09E-03" in d["to"] for d in diff_body["numeric_deltas"])

    # REST bundle exports: json, md, pdf
    for fmt, expected_ct in [
        ("json", "application/json"),
        ("md", "text/markdown"),
        ("pdf", "application/pdf"),
    ]:
        resp = client.get(
            "/api/workbench/pra/DEMO-PWR/entities/AFW-MDP-A-FS/bundle",
            params={"collection_id": "default", "format": fmt},
        )
        assert resp.status_code == 200
        assert expected_ct in resp.headers["content-type"]
        if fmt == "json":
            parsed = resp.json()
            assert verify_packet(parsed)["valid"] is True
        elif fmt == "pdf":
            assert resp.content.startswith(b"%PDF-1.4")

    # MCP compare_document_revisions tool
    mcp_res = mcp_server.compare_document_revisions(
        from_doc_id=doc_r1.document_id,
        to_doc_id=doc_r2.document_id,
        classification_ceiling="PUBLIC",
        collection_id="default",
    )
    assert mcp_res["summary"]["modified"] >= 1
    assert any("7.94E-04" in d["from"] for d in mcp_res["numeric_deltas"])
