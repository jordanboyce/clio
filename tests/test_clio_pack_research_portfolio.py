"""End-to-end verification tests for:
1. 5-tier access governance lattice (document + chunk level, fail-closed)
2. Modular adapters/research_portfolio/ (configurable LWRS taxonomy, dual-tier
   ResearchMilestone authoring, citation-locked value metrics, pre-export
   persona briefs, evolution graph, capability matrix)
3. Ceiling-gated .clio-pack v2 exporter (PUBLIC_RELEASED vs LAB_INTERNAL)
   proving zero leakage of restricted docs, chunks, vectors, FTS5 rows,
   filenames, or internal notes (verified even at raw SQLite file byte level)
4. Automated Leakage Pre-Flight Validator hard-abort & signed
   security_attestation.json tamper detection
5. Zero-reindex ClioPackReader hybrid FTS5 + Float32 dense search, PDF bbox
   evidence lookup, and deterministic Research Gap vs Evidence Density scoring
6. Versioned manifest.json semantic diff (added milestones, superseded reports,
   invalidated citations)
7. CLI scripts/export_pack.py and REST API /api/portfolio/* endpoints
"""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

import config
from adapters.research_portfolio.store import ResearchPortfolioStore
from adapters.research_portfolio.synthesis import (
    build_capability_matrix,
    build_evolution_graph,
    generate_persona_briefs,
)
from adapters.research_portfolio.taxonomy import load_preset_taxonomy
from services import clio_pack
from services import collection_bundle as cb
from services import governance
from services.access_tiers import (
    ACCESS_TIERS,
    effective_chunk_tier,
    effective_document_tier,
    is_permitted,
    normalize_access_tier,
    validate_ceiling,
)
from services.app_database import SQLiteBackend, app_db
from services.clio_pack import (
    LeakageCheckFailedError,
    export_clio_pack,
    verify_pack_attestation,
)
from services.clio_pack_reader import ClioPackReader
from services.collection_service import collection_service
from services.epistemic import (
    COVERAGE_GAP,
    EpistemicVerificationError,
    TRUST_BADGE_MISMATCH,
    TRUST_BADGE_UNVERIFIED,
    TRUST_BADGE_VERIFIED,
    score_retrieval_coverage,
    verify_claim_citations,
)
from services.indexer_manager import indexer_manager


class _DeterministicEmbedder:
    """Offline deterministic 16-dim semantic embedder for testing without downloading models."""

    model_name = "test-lwrs-embed-16d"
    embedding_dim = 16
    signature = "local::test-lwrs-embed-16d"

    _TOPICS = (
        ("operator", "rounds", "wireless", "sensor", "monitoring"),
        ("work", "package", "maintenance", "backlog", "scheduling"),
        ("digital", "obsolescence", "business", "case", "savings"),
        ("saphire", "pra", "risk", "generation", "licensing"),
        ("llm", "governance", "hallucination", "citation", "procedure"),
    )

    def _vec(self, text: str) -> np.ndarray:
        low = (text or "").lower()
        v = np.full(self.embedding_dim, 0.05, dtype=np.float32)
        for idx, kws in enumerate(self._TOPICS):
            hits = sum(1.0 for kw in kws if kw in low)
            v[idx] = 0.05 + hits
        v[15] = 0.2
        norm = float(np.linalg.norm(v))
        return (v / norm).astype(np.float32) if norm > 0 else v

    def embed_texts(self, texts, progress_callback=None):
        return np.vstack([self._vec(t) for t in texts]) if texts else np.zeros((0, self.embedding_dim), dtype=np.float32)

    def embed_query(self, query: str):
        return self._vec(query)


def _make_pdf(path: Path, lines: list[str]) -> Path:
    """Create a valid single-page PDF with real text layer (pypdfium2 + pdfplumber compatible)."""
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


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    """Isolated Clio data directory with deterministic offline embedder."""
    for s in {id(config.settings): config.settings, id(cb.settings): cb.settings}.values():
        monkeypatch.setattr(s, "data_dir", tmp_path)
        monkeypatch.setattr(s, "embedding_provider", "local")
        monkeypatch.setattr(s, "embedding_model", "test-lwrs-embed-16d")
    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    monkeypatch.setattr(indexer_manager, "_indexers", {})
    monkeypatch.setattr(indexer_manager, "_get_embedding_service", lambda model: _DeterministicEmbedder())
    return tmp_path


def _build_mixed_lwrs_collection(tmp_path: Path):
    """Populate a mixed-tier master LWRS workspace with 5 access tiers + dual-tier milestones."""
    col = collection_service.create_collection(
        name="LWRS Plant Optimization",
        description="Master workspace mixing public DOE reports and internal lab drafts.",
        embedding_model="test-lwrs-embed-16d",
        chunk_size=350,
        chunk_overlap=30,
    )
    cid = col["id"]
    indexer = indexer_manager.get_indexer(cid)
    docs_dir = collection_service.get_documents_path(cid)
    store = indexer.vector_store.metadata_store

    # 1. PUBLIC_RELEASED PDF report (INL/RPT-24-77001)
    pub_pdf = _make_pdf(
        docs_dir / "INL_RPT_24_77001_automated_operator_rounds.pdf",
        [
            "INL/RPT-24-77001 Automated Operator Rounds and Continuous Monitoring",
            "Utility pilots demonstrated a 35% reduction in manual operator rounds labor hours.",
            "Wireless vibration sensors saved 4200 labor hours per plant year and $1.8 million in O&M costs.",
            "NRC 10 CFR 50.59 screening confirmed non-safety monitoring sensors require no license amendment.",
            "The digital infrastructure architecture feeds continuous telemetry into the plant data lake.",
        ],
    )
    pub_doc_id = indexer.index_document(pub_pdf, pub_pdf.name, collection_id=cid).document_id
    store.set_document_access_tier(pub_doc_id, "PUBLIC_RELEASED")

    # 2. Second PUBLIC_RELEASED text report with one chunk explicitly tightened to LAB_INTERNAL
    pub_txt = docs_dir / "INL_RPT_24_77002_digital_ic_business_case.txt"
    pub_txt.write_text(
        (
            "INL/RPT-24-77002 Digital I&C Modernization Business Case referencing INL/RPT-24-77001.\n"
            "Digital I&C modernization reduces obsolescence O&M spending by $3.2 million annually with 4.5 year payback. "
            "NRC licensing guidance aligns with 10 CFR 50.59 and NQA-1 software verification.\n\n"
            + ("Background engineering data for digital instrumentation systems. " * 12)
            + "\n\nCANARY_CHUNK_INTERNAL_9911 Secret lab-only sensitivity benchmark table for internal review only."
        ),
        encoding="utf-8",
    )
    pub_doc_2_id = indexer.index_document(pub_txt, pub_txt.name, collection_id=cid).document_id
    store.set_document_access_tier(pub_doc_2_id, "PUBLIC_RELEASED")

    # Tighten ONLY the chunk containing CANARY_CHUNK_INTERNAL_9911 to LAB_INTERNAL!
    tightened_chunk_id = None
    with sqlite3.connect(store.db_path) as conn:
        for row in conn.execute(
            "SELECT chunk_id, text FROM chunks WHERE document_id = ?", (pub_doc_2_id,)
        ).fetchall():
            if "CANARY_CHUNK_INTERNAL_9911" in row[1]:
                tightened_chunk_id = row[0]
    assert tightened_chunk_id is not None
    store.set_chunk_access_tier(tightened_chunk_id, "LAB_INTERNAL")

    # 3. LAB_INTERNAL working report
    lab_txt = docs_dir / "INL_DRAFT_25_internal_pilot_telemetry.txt"
    lab_txt.write_text(
        "CANARY_LAB_INTERNAL_7742 Internal working draft for AI work-package generation pilot telemetry.",
        encoding="utf-8",
    )
    lab_doc_id = indexer.index_document(lab_txt, lab_txt.name, collection_id=cid).document_id
    store.set_document_access_tier(lab_doc_id, "LAB_INTERNAL")

    # 4. UTILITY_PARTNER_PROPRIETARY report
    prop_txt = docs_dir / "exelon_proprietary_cost_model.txt"
    prop_txt.write_text(
        "CANARY_UTILITY_PROP_5521 Proprietary utility outage cost model and unit-specific O&M financials.",
        encoding="utf-8",
    )
    prop_doc_id = indexer.index_document(prop_txt, prop_txt.name, collection_id=cid).document_id
    store.set_document_access_tier(prop_doc_id, "UTILITY_PARTNER_PROPRIETARY")

    # 5. OUO_CUI report (tested via legacy classification='cui' fail-closed mapping!)
    cui_txt = docs_dir / "cui_cyber_assessment.txt"
    cui_txt.write_text(
        "CANARY_OUO_CUI_8834 Controlled unclassified cybersecurity architecture findings.",
        encoding="utf-8",
    )
    cui_doc_id = indexer.index_document(cui_txt, cui_txt.name, collection_id=cid).document_id
    store.set_document_governance(cui_doc_id, classification="cui")

    # 6. EXPORT_CONTROLLED report
    exp_txt = docs_dir / "itar_810_digital_ic.txt"
    exp_txt.write_text(
        "CANARY_EXPORT_CTRL_6609 Export controlled 10 CFR 810 reactor core protection specifications.",
        encoding="utf-8",
    )
    exp_doc_id = indexer.index_document(exp_txt, exp_txt.name, collection_id=cid).document_id
    store.set_document_access_tier(exp_doc_id, "EXPORT_CONTROLLED")

    indexer.save_index()

    # Configure LWRS taxonomy & dual-tier ResearchMilestones via ResearchPortfolioStore
    pstore = ResearchPortfolioStore(store.db_path)
    pstore.set_taxonomy(load_preset_taxonomy("lwrs_plant_optimization"))

    with sqlite3.connect(store.db_path) as conn:
        conn.row_factory = sqlite3.Row
        pub_span = dict(
            conn.execute(
                "SELECT * FROM citation_spans WHERE document_id = ? LIMIT 1", (pub_doc_id,)
            ).fetchone()
        )
        lab_span = dict(
            conn.execute(
                "SELECT * FROM citation_spans WHERE document_id = ? LIMIT 1", (lab_doc_id,)
            ).fetchone()
        )

    # Milestone 1: PUBLIC_RELEASED with public PDF + verified ROI metric + persona briefs
    ms1 = pstore.upsert_milestone(
        milestone_id="ms_operator_rounds",
        title="Automated Operator Rounds & Continuous Sensor Monitoring",
        report_number="INL/RPT-24-77001",
        fiscal_year=2024,
        status="PUBLISHED",
        transformation_horizon="NEAR_TERM",
        research_pillar="Data Architecture & Analytics",
        plant_function="Operations",
        trl_level=7,
        utility_partners=["Constellation Energy", "Southern Nuclear"],
        pi_authors=["Dr. Jane Rivera", "Dr. Thomas K. Hall"],
        access_tier="PUBLIC_RELEASED",
        public_summary="Wireless continuous monitoring reduced manual operator rounds by 35% and saved $1.8M/yr.",
        public_evidence_links=[{"citation_span_id": pub_span["citation_id"], "document_id": pub_doc_id}],
    )
    pstore.approve_public_summary(ms1["milestone_id"], approved_by="pi-reviewer@inl.gov")
    pstore.add_deliverable(
        milestone_id=ms1["milestone_id"],
        document_id=pub_doc_id,
        report_number="INL/RPT-24-77001",
        title="Automated Operator Rounds Technical Report",
        fiscal_year=2024,
        status="PUBLISHED",
        access_tier="PUBLIC_RELEASED",
    )
    pstore.add_value_metric(
        milestone_id=ms1["milestone_id"],
        metric_category="OM_COST_REDUCTION",
        label="Annual O&M Savings",
        value_numeric=1.8,
        unit="USD_MILLIONS_PER_YEAR",
        value_display="$1.8 million/year",
        baseline_context="Versus manual periodic operator rounds",
        citation_span_id=pub_span["citation_id"],
        access_tier="PUBLIC_RELEASED",
        verification_status="ENGINEER_VERIFIED",
        verified_by="pi-reviewer@inl.gov",
    )

    # Milestone 2: Dual-tier PUBLIC_RELEASED milestone backed by LAB_INTERNAL working report
    ms2 = pstore.upsert_milestone(
        milestone_id="ms_ai_work_packages",
        title="AI-Assisted Work-Package Generation Utility Pilot",
        report_number="INL/RPT-25-78110",
        fiscal_year=2025,
        status="PILOTED",
        transformation_horizon="HORIZON_2028",
        research_pillar="Integrated Operations",
        plant_function="Maintenance",
        trl_level=6,
        utility_partners=["Duke Energy"],
        pi_authors=["Dr. Casey Lin"],
        access_tier="PUBLIC_RELEASED",
        internal_notes="CANARY_INTERNAL_NOTE_DO_NOT_LEAK_4412 Raw pilot latency logs under review with host station.",
        internal_document_ids=[lab_doc_id],
        public_summary="Pilot evaluating AI-assisted maintenance work-package drafting for plant maintenance planners.",
        public_evidence_links=[],
        consortium_available=True,
    )
    pstore.approve_public_summary(ms2["milestone_id"], approved_by="pathway-lead@inl.gov")
    # Also attach an internal-only value metric citing lab_span -> must be stripped from PUBLIC_RELEASED!
    pstore.add_value_metric(
        milestone_id=ms2["milestone_id"],
        metric_category="LABOR_HOURS_SAVED",
        label="Draft Internal Planner Hours Saved",
        value_numeric=900.0,
        unit="HOURS",
        value_display="900 hours",
        citation_span_id=lab_span["citation_id"],
        access_tier="LAB_INTERNAL",
        verification_status="DRAFT_AI_PROPOSED",
    )

    # Milestone 3: Public 2028 Digital I&C milestone referencing INL/RPT-24-77001
    ms3 = pstore.upsert_milestone(
        milestone_id="ms_digital_ic",
        title="Digital I&C Modernization Business Case & Obsolescence Roadmap",
        report_number="INL/RPT-24-77002",
        fiscal_year=2025,
        status="PUBLISHED",
        transformation_horizon="HORIZON_2028",
        research_pillar="Data Architecture & Analytics",
        plant_function="Operations",
        trl_level=6,
        utility_partners=["Vistra"],
        pi_authors=["Dr. Alan Brooks"],
        access_tier="PUBLIC_RELEASED",
        public_summary="Digital I&C modernization business case delivering $3.2M annual obsolescence savings.",
        public_evidence_links=[{"document_id": pub_doc_2_id}],
    )
    pstore.approve_public_summary(ms3["milestone_id"], approved_by="pathway-lead@inl.gov")
    pstore.add_deliverable(
        milestone_id=ms3["milestone_id"],
        document_id=pub_doc_2_id,
        report_number="INL/RPT-24-77002",
        title="Digital I&C Business Case",
        fiscal_year=2025,
        status="PUBLISHED",
        access_tier="PUBLIC_RELEASED",
    )

    # Milestone 4: Strictly LAB_INTERNAL milestone (must NEVER appear in PUBLIC_RELEASED export)
    pstore.upsert_milestone(
        milestone_id="ms_internal_autonomous_2035",
        title="Internal Autonomous Control Room Prototype",
        report_number="INL/LTD-26-99001",
        fiscal_year=2026,
        status="IN_PROGRESS",
        transformation_horizon="HORIZON_2035",
        research_pillar="Human & Technology Integration",
        plant_function="Compliance",
        trl_level=3,
        access_tier="LAB_INTERNAL",
        internal_notes="CANARY_STRICTLY_INTERNAL_MILESTONE_3301",
        internal_document_ids=[lab_doc_id],
    )

    # Run pre-export synthesis pipelines + human verification
    briefs_ms1 = generate_persona_briefs(store.db_path, ms1["milestone_id"], collection=col, auto_verify_by="pi-reviewer@inl.gov")
    assert len(briefs_ms1) == 3
    generate_persona_briefs(store.db_path, ms3["milestone_id"], collection=col, auto_verify_by="pathway-lead@inl.gov")
    edges = build_evolution_graph(store.db_path, collection=col, auto_verify_by="pathway-lead@inl.gov")
    assert len(edges) >= 1
    cap_entries = build_capability_matrix(store.db_path, collection=col, auto_verify_by="pathway-lead@inl.gov")
    assert any(e["maturity_stage"] == "RESEARCH_GAP" for e in cap_entries)

    return {
        "collection_id": cid,
        "pub_doc_id": pub_doc_id,
        "pub_doc_2_id": pub_doc_2_id,
        "tightened_chunk_id": tightened_chunk_id,
        "lab_doc_id": lab_doc_id,
        "prop_doc_id": prop_doc_id,
        "cui_doc_id": cui_doc_id,
        "exp_doc_id": exp_doc_id,
        "pub_span": pub_span,
        "lab_span": lab_span,
        "db_path": store.db_path,
    }


# ── 1. Multi-tier access lattice tests ───────────────────────────────────────


def test_access_tier_lattice_and_fail_closed_rules():
    assert ACCESS_TIERS == (
        "PUBLIC_RELEASED",
        "LAB_INTERNAL",
        "UTILITY_PARTNER_PROPRIETARY",
        "OUO_CUI",
        "EXPORT_CONTROLLED",
    )
    assert is_permitted("PUBLIC_RELEASED", "PUBLIC_RELEASED")
    assert not is_permitted("LAB_INTERNAL", "PUBLIC_RELEASED")
    assert is_permitted("LAB_INTERNAL", "LAB_INTERNAL")
    assert not is_permitted("UTILITY_PARTNER_PROPRIETARY", "LAB_INTERNAL")
    assert not is_permitted("OUO_CUI", "UTILITY_PARTNER_PROPRIETARY")
    assert not is_permitted("EXPORT_CONTROLLED", "OUO_CUI")

    # Unknown markings MUST fail closed to EXPORT_CONTROLLED
    assert normalize_access_tier("MYSTERY_SECRET_LABEL", fail_closed=True) == "EXPORT_CONTROLLED"
    with pytest.raises(ValueError):
        validate_ceiling("")
    with pytest.raises(ValueError):
        validate_ceiling("UNKNOWN_TIER")

    # Classification tightens even when access_tier was set to PUBLIC_RELEASED
    assert effective_document_tier(None, {"access_tier": "PUBLIC_RELEASED", "classification": "cui"}) == "OUO_CUI"
    assert effective_document_tier(None, {"access_tier": "PUBLIC_RELEASED", "classification": "export_controlled"}) == "EXPORT_CONTROLLED"

    # Chunk tier can tighten, never loosen below parent doc tier
    assert effective_chunk_tier("PUBLIC_RELEASED", "LAB_INTERNAL") == "LAB_INTERNAL"
    assert effective_chunk_tier("OUO_CUI", "PUBLIC_RELEASED") == "OUO_CUI"


# ── 2. Hard Ceiling Gate & Zero-Leakage Proof ────────────────────────────────


def test_public_released_pack_never_leaks_restricted_data(workspace):
    fx = _build_mixed_lwrs_collection(workspace)
    signing_key = "test-hmac-secret-key-2026"
    out_pack = workspace / "releases" / "lwrs-public-v2.0.0.clio-pack"

    res = export_clio_pack(
        fx["collection_id"],
        ceiling="PUBLIC_RELEASED",
        out_path=out_pack,
        bundle_version="2.0.0",
        exported_by="release-mgr@inl.gov",
        signing_key=signing_key,
        signing_key_id="inl-2026-key-1",
    )

    assert out_pack.is_file()
    manifest = res["manifest"]
    att = res["attestation"]
    assert manifest["format"] == "clio-pack/2"
    assert manifest["ceiling"] == "PUBLIC_RELEASED"
    assert manifest["counts"]["documents"] == 2
    assert manifest["counts"]["excluded_documents"] == 4
    assert manifest["counts"]["excluded_chunks"] >= 5  # 4 restricted docs + 1 tightened chunk in pub_doc_2
    assert manifest["counts"]["vectors"] == manifest["counts"]["chunks"]
    assert att["payload"]["preflight"]["status"] == "PASSED"
    assert att["signature"]["signed"] is True

    # Verify cryptographic attestation passes with right key and fails with wrong key
    v_ok = verify_pack_attestation(out_pack, signing_key=signing_key, require_signed=True)
    assert v_ok["valid"] is True
    v_bad = verify_pack_attestation(out_pack, signing_key="wrong-key", require_signed=True)
    assert v_bad["valid"] is False

    # Inspect RAW BYTES of EVERY file in the zip archive (including bundle.db + FTS5 shadow tables!)
    forbidden_needles = [
        b"CANARY_CHUNK_INTERNAL_9911",
        b"CANARY_LAB_INTERNAL_7742",
        b"CANARY_UTILITY_PROP_5521",
        b"CANARY_OUO_CUI_8834",
        b"CANARY_EXPORT_CTRL_6609",
        b"CANARY_INTERNAL_NOTE_DO_NOT_LEAK_4412",
        b"CANARY_STRICTLY_INTERNAL_MILESTONE_3301",
        fx["lab_doc_id"].encode("utf-8"),
        fx["prop_doc_id"].encode("utf-8"),
        fx["cui_doc_id"].encode("utf-8"),
        fx["exp_doc_id"].encode("utf-8"),
        fx["tightened_chunk_id"].encode("utf-8"),
        fx["lab_span"]["citation_id"].encode("utf-8"),
        b"INL_DRAFT_25_internal_pilot_telemetry",
        b"exelon_proprietary_cost_model",
        b"cui_cyber_assessment",
        b"itar_810_digital_ic",
        b"ms_internal_autonomous_2035",
    ]

    with zipfile.ZipFile(out_pack, "r") as zf:
        names = zf.namelist()
        assert "manifest.json" in names
        assert "security_attestation.json" in names
        assert "bundle.db" in names
        assert any(n.startswith("assets/sha256/") and n.endswith(".pdf") for n in names)
        assert any(n.startswith("previews/sha256/") and n.endswith("/page_1.png") for n in names)

        for name in names:
            raw = zf.read(name)
            for needle in forbidden_needles:
                assert needle not in raw, f"LEAK DETECTED: {needle!r} found inside archive member {name}"

    # Mount read-only with ClioPackReader and verify dual-tier milestone + zero-reindex hybrid search
    with ClioPackReader(out_pack, verify_attestation=True, signing_key=signing_key, require_signed=True) as reader:
        # Dual-tier milestone 2: public summary + consortium card present, internal fields wiped!
        cards = {m["milestone_id"]: m for m in reader.list_navigator_milestones(persona="UTILITY_EXECUTIVE")}
        assert "ms_operator_rounds" in cards
        assert "ms_ai_work_packages" in cards
        assert "ms_digital_ic" in cards
        assert "ms_internal_autonomous_2035" not in cards

        ms2_card = cards["ms_ai_work_packages"]
        assert ms2_card["has_internal_backing"] is True
        assert ms2_card["consortium_available"] is True
        assert "maintenance work-package drafting" in ms2_card["public_summary"]
        assert ms2_card["value_metrics"] == []  # internal-only metric was stripped

        ms1_card = cards["ms_operator_rounds"]
        assert len(ms1_card["value_metrics"]) == 1
        assert ms1_card["value_metrics"][0]["value_display"] == "$1.8 million/year"
        assert len(ms1_card["persona_briefs"]) == 1
        assert ms1_card["persona_briefs"][0]["persona"] == "UTILITY_EXECUTIVE"
        assert ms1_card["persona_briefs"][0]["claims"][0]["trust_badge"] == TRUST_BADGE_VERIFIED

        # Zero-reindex hybrid search (FTS5 + Float32 cosine similarity)
        q_vec = _DeterministicEmbedder().embed_query("automated operator rounds wireless sensors")
        hits = reader.hybrid_search("automated operator rounds wireless sensors", query_vector=q_vec, top_k=5)
        assert len(hits["results"]) >= 1
        top = hits["results"][0]
        assert top["document_id"] == fx["pub_doc_id"]
        assert top["citation_span_id"] == fx["pub_span"]["citation_id"]
        assert top["bbox"] is not None and len(top["bbox"]) >= 1
        assert hits["coverage"]["is_research_gap"] is False

        # Exact evidence span lookup
        span = reader.get_evidence_span(top["citation_span_id"])
        assert span is not None
        assert span["page_number"] == 1
        assert span["asset_relpath"].startswith("assets/sha256/")
        assert len(span["preview_pages"]) >= 1

        # Deterministic Research Gap detection for uncovered topic
        gap_hits = reader.hybrid_search(
            "tokamak superconducting divertor plasma tritium breeding",
            query_vector=None,
            top_k=5,
        )
        assert gap_hits["coverage"]["level"] == COVERAGE_GAP
        assert gap_hits["coverage"]["is_research_gap"] is True
        assert gap_hits["coverage"]["research_gap"] is not None
        assert "Research Gap" in gap_hits["coverage"]["label"]

    # Contrast: LAB_INTERNAL export DOES include LAB_INTERNAL doc & milestone, still excludes PROPRIETARY/OUO/EXPORT!
    internal_pack = workspace / "releases" / "lwrs-internal-v2.0.0.clio-pack"
    int_res = export_clio_pack(
        fx["collection_id"],
        ceiling="LAB_INTERNAL",
        out_path=internal_pack,
        bundle_version="2.0.0-internal",
        render_previews=False,
    )
    assert int_res["manifest"]["counts"]["documents"] == 3  # 2 public + 1 lab_internal
    assert int_res["manifest"]["counts"]["excluded_documents"] == 3  # prop, cui, export_controlled
    with zipfile.ZipFile(internal_pack, "r") as zf:
        db_bytes = zf.read("bundle.db")
        assert b"CANARY_LAB_INTERNAL_7742" in db_bytes
        assert b"CANARY_CHUNK_INTERNAL_9911" in db_bytes
        assert b"ms_internal_autonomous_2035" in db_bytes
        assert b"CANARY_UTILITY_PROP_5521" not in db_bytes
        assert b"CANARY_OUO_CUI_8834" not in db_bytes
        assert b"CANARY_EXPORT_CTRL_6609" not in db_bytes


# ── 3. Leakage Pre-Flight Abort & Tamper Detection ───────────────────────────


def test_leakage_preflight_aborts_on_withheld_filename_or_banner_in_public_summary(workspace):
    fx = _build_mixed_lwrs_collection(workspace)
    pstore = ResearchPortfolioStore(fx["db_path"])
    # Accidentally paste a restricted filename AND an OUO banner into an approved public summary!
    pstore.approve_public_summary(
        "ms_ai_work_packages",
        approved_by="careless-editor@inl.gov",
        public_summary=(
            "OFFICIAL USE ONLY: Summary referencing INL_DRAFT_25_internal_pilot_telemetry results."
        ),
    )

    bad_out = workspace / "should-not-exist.clio-pack"
    with pytest.raises(LeakageCheckFailedError) as exc_info:
        export_clio_pack(
            fx["collection_id"],
            ceiling="PUBLIC_RELEASED",
            out_path=bad_out,
            render_previews=False,
        )
    assert not bad_out.exists()
    rules = {f["rule"] for f in exc_info.value.findings}
    assert "banner.ouo" in rules or "withheld_filename" in rules


def test_attestation_detects_bundle_tampering(workspace):
    fx = _build_mixed_lwrs_collection(workspace)
    pack_path = workspace / "tamper-test.clio-pack"
    export_clio_pack(
        fx["collection_id"],
        ceiling="PUBLIC_RELEASED",
        out_path=pack_path,
        render_previews=False,
        signing_key="seal-key",
    )
    assert verify_pack_attestation(pack_path, signing_key="seal-key", require_signed=True)["valid"] is True

    # Tamper with manifest.json inside the zip
    tampered = workspace / "tampered.clio-pack"
    with zipfile.ZipFile(pack_path, "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "manifest.json":
                data = data.replace(b"2.0.0", b"2.0.9")
            zout.writestr(info, data)

    res = verify_pack_attestation(tampered, signing_key="seal-key", require_signed=True)
    assert res["valid"] is False
    assert "SHA-256 mismatch" in res["reason"]


# ── 4. Epistemic Claim-Locked Verification ───────────────────────────────────


def test_epistemic_strict_claim_verification():
    spans = {
        "cit_1111111111111111": {
            "citation_id": "cit_1111111111111111",
            "document_id": "doc_pub_1",
            "chunk_id": "chk_1",
            "page_number": 3,
            "char_start": 0,
            "char_end": 120,
            "bbox_json": None,
            "section_path": "Section 2.1",
            "excerpt_text": "Pilot sensors reduced annual O&M costs by $1.8 million and saved 4200 labor hours.",
        }
    }

    # Verified claim matching exact numbers passes
    ok = verify_claim_citations(
        [{
            "text": "Pilot sensors saved $1.8 million in annual O&M costs.",
            "citation_span_ids": ["cit_1111111111111111"],
            "verification_status": "ENGINEER_VERIFIED",
        }],
        spans,
        strict=True,
    )
    assert ok["valid"] is True
    assert ok["claims"][0]["trust_badge"] == TRUST_BADGE_VERIFIED

    # Hallucinated number fails strict check
    with pytest.raises(EpistemicVerificationError) as exc_num:
        verify_claim_citations(
            [{
                "text": "Pilot sensors saved $99.5 million per year.",
                "citation_span_ids": ["cit_1111111111111111"],
                "verification_status": "ENGINEER_VERIFIED",
            }],
            spans,
            strict=True,
        )
    assert exc_num.value.violations[0]["badge"] == TRUST_BADGE_MISMATCH

    # Uncited synthesis fails strict check
    with pytest.raises(EpistemicVerificationError) as exc_uncited:
        verify_claim_citations(
            [{"text": "This claim has no citation span.", "citation_span_ids": []}],
            spans,
            strict=True,
        )
    assert exc_uncited.value.violations[0]["badge"] == TRUST_BADGE_UNVERIFIED

    # Coverage scoring with 3 distinct strong docs -> HIGH_EVIDENCE_DENSITY
    cov = score_retrieval_coverage(
        "operator rounds sensors",
        [
            {"document_id": "d1", "score": 0.85, "text": "operator rounds wireless sensors"},
            {"document_id": "d2", "score": 0.62, "text": "automated operator rounds"},
            {"document_id": "d3", "score": 0.48, "text": "continuous sensors monitoring"},
        ],
    )
    assert cov["level"] == "HIGH_EVIDENCE_DENSITY"
    assert cov["verified_document_count"] == 3


# ── 5. Versioned Manifest Semantic Diff ──────────────────────────────────────


def test_versioned_manifest_diff_tracks_milestones_supersession_and_citations(workspace):
    fx = _build_mixed_lwrs_collection(workspace)
    pack_v1 = workspace / "pack-v1.clio-pack"
    export_clio_pack(
        fx["collection_id"],
        ceiling="PUBLIC_RELEASED",
        out_path=pack_v1,
        bundle_version="2.0.0",
        render_previews=False,
    )

    # Now add a new public milestone AND supersede pub_doc_id with pub_doc_2_id
    pstore = ResearchPortfolioStore(fx["db_path"])
    ms_new = pstore.upsert_milestone(
        milestone_id="ms_gra_pra_2028",
        title="Generation Risk Assessment PRA Integration",
        report_number="INL/RPT-26-80012",
        fiscal_year=2026,
        status="PUBLISHED",
        transformation_horizon="HORIZON_2028",
        research_pillar="Integrated Operations",
        plant_function="Compliance",
        trl_level=5,
        access_tier="PUBLIC_RELEASED",
        public_summary="Integrates Generation Risk Assessment models with SAPHIRE PRA cutsets.",
    )
    pstore.approve_public_summary(ms_new["milestone_id"], approved_by="pathway-lead@inl.gov")
    governance.set_document_superseded(
        fx["collection_id"], fx["pub_doc_id"], fx["pub_doc_2_id"], "Superseded by FY25 revision"
    )

    pack_v2 = workspace / "pack-v2.clio-pack"
    res2 = export_clio_pack(
        fx["collection_id"],
        ceiling="PUBLIC_RELEASED",
        out_path=pack_v2,
        bundle_version="2.1.0",
        previous=pack_v1,
        render_previews=False,
    )
    diff = res2["manifest"]["diff_from_previous"]
    assert diff is not None
    assert diff["previous_bundle_version"] == "2.0.0"
    assert any(m["milestone_id"] == "ms_gra_pra_2028" for m in diff["milestones"]["added"])
    assert any(d["document_id"] == fx["pub_doc_id"] for d in diff["documents"]["newly_superseded"])
    assert any(
        c["citation_id"] == fx["pub_span"]["citation_id"]
        and c["reason"] == "source_document_superseded"
        for c in diff["invalidated_citations"]
    )
    assert "milestone(s) added" in diff["human_summary"]
    assert "newly superseded" in diff["human_summary"]


# ── 6. CLI & REST API End-to-End Tests ───────────────────────────────────────


def test_cli_export_pack_and_verify(workspace, monkeypatch, capsys):
    from scripts import export_pack as cli

    fx = _build_mixed_lwrs_collection(workspace)
    monkeypatch.setenv("CLIO_PACK_SIGNING_KEY", "cli-test-secret")
    out_file = workspace / "cli-out.clio-pack"

    # Missing --ceiling must exit non-zero (argparse error -> SystemExit(2))
    with pytest.raises(SystemExit) as exc:
        cli.main([fx["collection_id"], "--out", str(out_file)])
    assert exc.value.code == 2

    rc = cli.main([
        fx["collection_id"],
        "--ceiling", "PUBLIC_RELEASED",
        "--version", "2.2.0",
        "--no-previews",
        "--out", str(out_file),
    ])
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["ceiling"] == "PUBLIC_RELEASED"
    assert out_json["attestation"]["signed"] is True

    rc_v = cli.main(["--verify", str(out_file), "--require-signed"])
    assert rc_v == 0
    verify_json = json.loads(capsys.readouterr().out)
    assert verify_json["valid"] is True


def test_portfolio_rest_api_endpoints(workspace):
    from main import app

    fx = _build_mixed_lwrs_collection(workspace)
    cid = fx["collection_id"]
    client = TestClient(app)

    r_tax = client.get(f"/api/portfolio/{cid}/taxonomy")
    assert r_tax.status_code == 200
    assert r_tax.json()["taxonomy"]["taxonomy_id"] == "lwrs_plant_optimization"

    r_ms = client.get(f"/api/portfolio/{cid}/milestones", params={"plant_function": "Operations"})
    assert r_ms.status_code == 200
    assert r_ms.json()["count"] == 2

    r_ov = client.get(f"/api/portfolio/{cid}/overview")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert len(ov["milestones"]) == 4
    assert len(ov["documents"]) == 6
    assert len(ov["citation_spans"]) >= 2

    r_prev = client.get(f"/api/portfolio/{cid}/export/pack/preview", params={"ceiling": "PUBLIC_RELEASED"})
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["documents_included"] == 2
    assert prev["documents_excluded"] == 4
    assert prev["partially_redacted_documents"] == 1

    r_tier = client.patch(
        f"/api/portfolio/{cid}/documents/{fx['lab_doc_id']}/access-tier",
        json={"access_tier": "OUO_CUI"},
    )
    assert r_tier.status_code == 200
    assert r_tier.json()["access_tier"] == "OUO_CUI"

    r_pack = client.post(
        f"/api/portfolio/{cid}/export/pack",
        json={"ceiling": "PUBLIC_RELEASED", "bundle_version": "2.3.0", "render_previews": False},
    )
    assert r_pack.status_code == 200
    pack_bytes = r_pack.content
    with zipfile.ZipFile(io.BytesIO(pack_bytes), "r") as zf:
        m = json.loads(zf.read("manifest.json"))
        assert m["ceiling"] == "PUBLIC_RELEASED"
        assert m["bundle_version"] == "2.3.0"
