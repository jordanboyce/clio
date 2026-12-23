"""Sprint 1 Demo MVP end-to-end verification tests:
- Clean-room adapter scaffold & Schema v4.0 (incl. append-only triggers)
- Structure- & coordinate-aware PDF ingestion (char offsets + pdfplumber bboxes + tags)
- FTS5 v4 multi-column weighted lexical boosting
- SAPHIRE MAR-D ingest -> pra_entities sync -> hybrid candidate discovery
- Human verification -> immutable SHA-256 hash-chained audit_verifications
- Document supersession -> automatic SUPERSEDED_BY_DOC_UPDATE stale-assumption drift
- Engineering Workbench REST API & /workbench/pra/* deep-link SPA route
"""

from __future__ import annotations

import io
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from adapters.pra_saphire import basis_linker, registry_sync
from services.bm25_service import BM25Index
from services.indexing.indexer import DocumentIndexer
from services.metadata_store import MetadataStore
from services.vector_store import VectorStore


def _make_minimal_pdf(path: Path, lines: list[str]) -> Path:
    """Create a valid single-page PDF with a real text layer (readable by pypdfium2 & pdfplumber)."""
    def _esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content_lines = ["BT", "/F1 11 Tf", "72 720 Td", "16 TL"]
    for idx, line in enumerate(lines):
        if idx == 0:
            content_lines.append(f"({_esc(line)}) Tj")
        else:
            content_lines.append(f"T* ({_esc(line)}) Tj")
    content_lines.append("ET")
    stream = "\n".join(content_lines).encode("latin-1", errors="replace")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream\nendobj\n",
    ]
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(buf.getvalue())
    return path


def _make_sample_mard_zip(path: Path) -> Path:
    """Create a realistic public-style SAPHIRE MAR-D model archive for project DEMO-PWR."""
    ftl = (
        "DEMO-PWR, AFW-FT =\n"
        "AFW-FT OR AFW-TRAIN-A AFW-TRAIN-B\n"
        "AFW-TRAIN-A OR AFW-MDP-A-FS MOV-101A-FO\n"
        "AFW-TRAIN-B OR EDG-1B-FR\n"
        "^EOS\n"
    )
    bei = (
        "DEMO-PWR =\n"
        "* Name, FdT, UdC, UdT, UdValue, Prob, Lambda, Tau, Mission, Init, PF, UdValue2, Calc. Prob\n"
        "AFW-MDP-A-FS, 1, , B, 2780, 7.94E-04, , , 24, , , , 7.94E-04\n"
        "MOV-101A-FO, 1, , L, 3, 1.20E-03, , , , , , , 1.20E-03\n"
        "EDG-1B-FR, 3, , G, 2.5, , 8.40E-04, , 24, , , , 2.00E-02\n"
        "^EOS\n"
    )
    bed = (
        "DEMO-PWR =\n"
        'AFW-MDP-A-FS, "AFW MOTOR-DRIVEN PUMP A FAILS TO START", 0\n'
        'MOV-101A-FO, "AFW ISOLATION VALVE MOV-101A FAILS TO OPEN", 0\n'
        'EDG-1B-FR, "EMERGENCY DIESEL GENERATOR EDG-1B FAILS TO RUN", 0\n'
        "^EOS\n"
    )
    ftc = (
        "DEMO-PWR, AFW-FT =\n"
        "AFW-MDP-A-FS * EDG-1B-FR +\n"
        "MOV-101A-FO * EDG-1B-FR .\n"
        "^EOS\n"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("DEMO-PWR.FTL", ftl)
        zf.writestr("DEMO-PWR.BEI", bei)
        zf.writestr("DEMO-PWR.BED", bed)
        zf.writestr("DEMO-PWR.FTC", ftc)
    return path


class _NullEmbedder:
    """Offline deterministic embedder stub so tests never download weights."""

    model_name = "test-offline-stub"
    embedding_dim = 8

    def embed_texts(self, texts, progress_callback=None):
        import numpy as np
        vecs = np.zeros((len(texts), self.embedding_dim), dtype=np.float32)
        for i, t in enumerate(texts):
            low = (t or "").lower()
            vecs[i, 0] = 1.0 if ("afw" in low or "motor-driven pump" in low or "mdp" in low) else 0.1
            vecs[i, 1] = 1.0 if ("fail to start" in low or "fts" in low or "7.94e-04" in low) else 0.1
            vecs[i, 2] = 1.0 if ("mov-101a" in low or "valve" in low) else 0.1
            vecs[i, 3] = 1.0 if ("edg-1b" in low or "diesel" in low) else 0.1
            vecs[i, 4] = 1.0 if ("50.59" in low or "ufsar" in low) else 0.1
            vecs[i, 5] = 0.25
        return vecs

    def embed_query(self, text):
        return self.embed_texts([text])[0]


def test_audit_verifications_is_append_only(tmp_path):
    store = MetadataStore(tmp_path / "metadata.db")
    with sqlite3.connect(store.db_path) as conn:
        rec = store.traceability.append_verification_record(
            conn,
            target_kind="entity_evidence_link",
            target_id="lnk_demo",
            new_state="ENGINEER_VERIFIED",
            reviewer_id="eng.alice",
            evidence_snapshot={"k": "v"},
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE audit_verifications SET rationale = 'tampered' WHERE verification_id = ?",
                (rec["verification_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "DELETE FROM audit_verifications WHERE verification_id = ?",
                (rec["verification_id"],),
            )
    chain = store.traceability.verify_audit_chain()
    assert chain["valid"] is True
    assert chain["count"] == 1


def test_bm25_v4_boosts_exact_regulatory_and_equipment_identifiers(tmp_path):
    idx = BM25Index(tmp_path / "bm25.db")
    idx.add_documents_batch([
        ("c_generic", "General pump maintenance overview for auxiliary cooling systems and valves."),
        (
            "c_exact",
            "UFSAR Section 6.3.2.1: Isolation valve MOV-101A complies with 10 CFR 50.59(c)(2) and NUREG/CR-6928.",
            "UFSAR Section 6.3.2.1",
            ["MOV-101A", "10 CFR 50.59(c)(2)", "NUREG/CR-6928"],
        ),
    ])
    hits = idx.search("MOV-101A 10 CFR 50.59(c)(2)", top_k=5)
    assert hits
    assert hits[0][0] == "c_exact"


def test_sprint1_end_to_end_pra_traceability_and_supersession_drift(tmp_path, monkeypatch):
    from config import settings
    from services import governance
    from services.indexer_manager import indexer_manager

    monkeypatch.setattr(settings, "enable_pra", True)

    index_dir = tmp_path / "col_demo" / "indexes"
    docs_dir = tmp_path / "col_demo" / "documents"
    index_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)

    from services.chunker import TextChunker
    from services.document_extractor import DocumentExtractor

    embedder = _NullEmbedder()
    vs = VectorStore(index_dir=index_dir, embedding_dim=embedder.embedding_dim)
    indexer = DocumentIndexer(
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(chunk_size=600, chunk_overlap=100),
        embedding_service=embedder,
        vector_store=vs,
    )
    indexer.collection_id = "col_demo"

    # 1. Ingest NUREG/CR-6928 Rev 1 PDF with real text layer
    nureg_rev1 = _make_minimal_pdf(
        docs_dir / "NUREG-CR-6928_Rev1.pdf",
        [
            "NUREG/CR-6928 Industry-Average Performance for Components",
            "UFSAR Section 6.3.2.1 Auxiliary Feedwater System",
            "Table A-1 Motor-Driven Pump Reliability Parameters",
            "AFW Motor-Driven Pump Fail to Start (FTS): Mean = 7.94E-04, Beta b=2780, Mission Time = 24 hours.",
            "Isolation valve MOV-101A fail to open reference per 10 CFR 50.59(c)(2).",
        ],
    )
    doc_rev1 = indexer.index_document(
        document_path=nureg_rev1,
        filename=nureg_rev1.name,
        collection_id="col_demo",
    )
    doc_rev1_id = doc_rev1.document_id
    assert doc_rev1.total_chunks >= 1

    # Verify v4.0 document_revisions & citation_spans (with PDF bboxes and extracted tags)
    rev1_row = vs.metadata_store.traceability.get_document_revision(doc_rev1_id)
    assert rev1_row is not None
    assert rev1_row["doc_type"] == "nureg"
    assert rev1_row["revision_label"] == "Rev 1"
    assert rev1_row["is_active"] is True
    assert len(rev1_row["content_sha256"]) == 64

    rev1_chunks = vs.metadata_store.get_chunks_by_document(doc_rev1_id)
    spans = vs.metadata_store.traceability.get_spans_by_chunk_ids([c["chunk_id"] for c in rev1_chunks])
    assert spans
    first_span = next(iter(spans.values()))
    assert first_span["citation_id"].startswith("cit_")
    assert first_span["char_end"] > first_span["char_start"]
    assert isinstance(first_span["bbox"], list) and len(first_span["bbox"]) >= 1
    assert first_span["bbox"][0]["page_w"] > 0 and first_span["bbox"][0]["page_h"] > 0
    assert any("NUREG/CR-6928" in t for t in first_span["extracted_tags"])
    assert any("MOV-101A" in t for t in first_span["extracted_tags"])

    # 2. Ingest SAPHIRE MAR-D model archive
    mard_zip = _make_sample_mard_zip(docs_dir / "DEMO-PWR.zip")
    pra_doc = indexer.index_document(
        document_path=mard_zip,
        filename=mard_zip.name,
        collection_id="col_demo",
    )
    assert pra_doc.source_format == "pra-mard"

    # Verify canonical pra_entities sync
    projects = registry_sync.list_pra_projects(vs.metadata_store.db_path)
    assert len(projects) == 1
    assert projects[0]["project_id"] == "DEMO-PWR"

    be = registry_sync.get_pra_entity(
        vs.metadata_store.db_path,
        project_id="DEMO-PWR",
        native_id="AFW-MDP-A-FS",
    )
    assert be is not None
    assert be["entity_type"] == "BasicEvent"
    assert be["component_tag"] == "AFW-MDP-A"
    assert be["failure_mode"] == "FS"
    assert be["distribution_type"] == "beta"
    assert pytest.approx(be["mean_probability"]) == 7.94e-4
    assert be["importance"] is not None

    # 3. Propose basis citations -> must hit NUREG Rev 1 span with numeric match
    proposed = basis_linker.propose_basis_citations(
        indexer,
        entity_metadata={
            "canonical_entity_id": be["entity_id"],
            "project_id": "DEMO-PWR",
            "entity_type": "BasicEvent",
            "native_id": "AFW-MDP-A-FS",
            "description": be["description"],
            "mean_probability": be["mean_probability"],
            "mission_time_hr": be["mission_time_hr"],
        },
        collection_id="col_demo",
        persist_drafts=True,
    )
    assert proposed["candidates"]
    top_cand = proposed["candidates"][0]
    assert top_cand["citation"]["document_id"] == doc_rev1_id
    assert top_cand["numeric_check"]["status"] == "numeric_match"
    citation_id = top_cand["citation"]["citation_id"]

    # 4. Record ENGINEER_VERIFIED trace -> immutable hash-chained audit record
    ver_res = basis_linker.record_verified_trace(
        indexer,
        entity_id=be["entity_id"],
        citation_id=citation_id,
        reviewer_id="eng.jordan@plant.local",
        rationale="Matches NUREG/CR-6928 Table A-1 MDP Fail-to-Start mean 7.94E-04 and 24-hr mission time.",
        relation_type=top_cand["proposed_relation_type"],
        target_state="ENGINEER_VERIFIED",
        collection_id="col_demo",
    )
    assert ver_res["link"]["lifecycle_state"] == "ENGINEER_VERIFIED"
    assert ver_res["verification"]["record_sha256"]

    basis_before = basis_linker.lookup_pra_entity_basis(
        indexer,
        project_id="DEMO-PWR",
        entity_type="BasicEvent",
        entity_id="AFW-MDP-A-FS",
        collection_id="col_demo",
    )
    assert basis_before["basis_summary"]["status"] == "VERIFIED"
    assert basis_before["basis_summary"]["verified_count"] == 1

    # 5. Ingest NUREG Rev 2 and supersede Rev 1 -> triggers automatic stale-assumption drift!
    nureg_rev2 = _make_minimal_pdf(
        docs_dir / "NUREG-CR-6928_Rev2.pdf",
        [
            "NUREG/CR-6928 2020 Update Rev 2 Industry-Average Performance",
            "Table A-1 Motor-Driven Pump Reliability Parameters",
            "AFW Motor-Driven Pump Fail to Start (FTS): Mean = 1.09E-03, Beta b=1301, Mission Time = 24 hours.",
        ],
    )
    doc_rev2 = indexer.index_document(
        document_path=nureg_rev2,
        filename=nureg_rev2.name,
        collection_id="col_demo",
    )
    doc_rev2_id = doc_rev2.document_id

    monkeypatch.setattr(indexer_manager, "get_indexer", lambda cid: indexer)
    sup_row = governance.set_document_superseded(
        "col_demo", doc_rev1_id, doc_rev2_id, note="2020 NUREG update", actor="admin.lead"
    )
    assert sup_row["drift_impact"]["pra_saphire"]["flagged_count"] == 1

    # Verify basis is now flagged STALE_BASIS_WARNING and hash chain remains valid!
    basis_after = basis_linker.lookup_pra_entity_basis(
        indexer,
        project_id="DEMO-PWR",
        entity_type="BasicEvent",
        entity_id="AFW-MDP-A-FS",
        collection_id="col_demo",
    )
    assert basis_after["basis_summary"]["status"] == "STALE_BASIS_WARNING"
    assert basis_after["basis_summary"]["stale_count"] == 1
    stale_link = basis_after["links"][0]
    assert stale_link["lifecycle_state"] == "SUPERSEDED_BY_DOC_UPDATE"
    assert stale_link["stale_warning"]["superseding_doc_id"] == doc_rev2_id

    # Attempting to re-verify against the superseded Rev 1 citation must fail closed
    with pytest.raises(ValueError, match="superseded"):
        basis_linker.record_verified_trace(
            indexer,
            entity_id=be["entity_id"],
            citation_id=citation_id,
            reviewer_id="eng.jordan@plant.local",
            rationale="Trying to verify stale citation",
            target_state="ENGINEER_VERIFIED",
            collection_id="col_demo",
        )

    chain = vs.metadata_store.traceability.verify_audit_chain()
    assert chain["valid"] is True
    assert chain["count"] >= 3  # draft + verified + stale drift

    # 6. Verify Workbench FastAPI routes and /workbench/pra/* deep-link SPA route
    import main
    from api import deps

    monkeypatch.setattr(deps, "_initialized", True)
    monkeypatch.setattr(deps, "get_indexer", lambda cid="default": indexer)
    monkeypatch.setattr("api.workbench.get_indexer", lambda cid="default": indexer)

    client = TestClient(main.app)
    r_proj = client.get("/api/workbench/pra/projects?collection_id=col_demo")
    assert r_proj.status_code == 200
    assert r_proj.json()["projects"][0]["stale_entity_count"] == 1

    r_stale = client.get("/api/workbench/pra/DEMO-PWR/entities?collection_id=col_demo&status=stale")
    assert r_stale.status_code == 200
    assert [e["native_id"] for e in r_stale.json()["entities"]] == ["AFW-MDP-A-FS"]

    r_basis = client.get("/api/workbench/pra/DEMO-PWR/entities/AFW-MDP-A-FS/basis?collection_id=col_demo")
    assert r_basis.status_code == 200
    assert r_basis.json()["basis_summary"]["status"] == "STALE_BASIS_WARNING"

    r_cit = client.get(f"/api/workbench/citations/{citation_id}?collection_id=col_demo")
    assert r_cit.status_code == 200
    assert r_cit.json()["citation"]["bbox"]

    r_chain = client.get("/api/workbench/audit/verify-chain?collection_id=col_demo")
    assert r_chain.status_code == 200
    assert r_chain.json()["valid"] is True

    r_spa = client.get("/workbench/pra/DEMO-PWR/event/AFW-MDP-A-FS?c=col_demo")
    assert r_spa.status_code == 200
    assert "text/html" in r_spa.headers["content-type"]
