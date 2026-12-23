"""Sprint 2 verification tests:
- Extended SAPHIRE MAR-D readers (.END, .CSD, .BEA, .BEG CCF groups, .BEH SPAR-H)
- OpenPRA JSON reader & serializer (openpra-exchange.v1) + non-PRA JSON isolation
- 4-tier classification lattice & enclave-trusted MCP token ceiling clamping
- Full 5-tool engineering MCP contract (search_evidence, lookup_pra_entity_basis,
  propose_basis_citations, evaluate_change_impact, record_verified_trace)
"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path

import pytest

from adapters.pra_saphire import registry_sync
from adapters.pra_saphire.readers.openpra_json import export_openpra_json, read_openpra_json
from services import mcp_server as mcp
from services import mcp_tokens
from services.chunker import TextChunker
from services.document_extractor import DocumentExtractor
from services.indexing.indexer import DocumentIndexer
from services.pra.readers import is_pra_file, read_pra_file
from services.vector_store import VectorStore


class _StubEmbedder:
    model_name = "test-sprint2-stub"
    embedding_dim = 8

    def embed_texts(self, texts, progress_callback=None):
        import numpy as np

        vecs = np.zeros((len(texts), self.embedding_dim), dtype=np.float32)
        for i, t in enumerate(texts):
            low = (t or "").lower()
            vecs[i, 0] = 1.0 if ("edg" in low or "diesel" in low) else 0.1
            vecs[i, 1] = 1.0 if ("surveillance" in low or "tech spec" in low or "lco" in low) else 0.1
            vecs[i, 2] = 1.0 if ("afw" in low or "pump" in low or "mdp" in low) else 0.1
            vecs[i, 3] = 1.0 if ("safeguards" in low or "security" in low) else 0.1
            vecs[i, 4] = 1.0 if ("proprietary" in low or "export" in low) else 0.1
            vecs[i, 5] = 0.25
        return vecs

    def embed_query(self, text):
        return self.embed_texts([text])[0]


def test_extended_mard_parses_bea_beg_beh_end_csd(tmp_path):
    zip_path = tmp_path / "EXT-PWR.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "EXT-PWR.FTL",
            "EXT-PWR, EDG-FT =\n"
            "EDG-FT OR EDG-1A-FR EDG-1B-FR EDG-CCF-FR HPI-OP-FAIL\n"
            "^EOS\n",
        )
        zf.writestr(
            "EXT-PWR.BEI",
            "EXT-PWR =\n"
            "* Name, FdT, UdC, UdT, UdValue, Prob, Lambda, Tau, Mission, Init, PF, UdValue2, Calc. Prob\n"
            "EDG-1A-FR, 3, , L, 3, , 8.0E-04, , 24, , , , 1.90E-02\n"
            "EDG-1B-FR, 3, , L, 3, , 8.0E-04, , 24, , , , 1.90E-02\n"
            "EDG-CCF-FR, R, , B, 100, 1.2E-03, , , 24, , , , 1.20E-03\n"
            "HPI-OP-FAIL, X, , L, 5, 5.0E-03, , , , , , , 5.00E-03\n"
            "^EOS\n",
        )
        zf.writestr(
            "EXT-PWR.BEA",
            "EXT-PWR =\n"
            "* Name, System, Component, FailureMode, Train\n"
            "EDG-1A-FR, EDG, EDG-1A, FR, A\n"
            "EDG-1B-FR, EDG, EDG-1B, FR, B\n"
            "^EOS\n",
        )
        zf.writestr(
            "EXT-PWR.BEG",
            "EXT-PWR =\n"
            "EDG-CCF-FR, alpha_factor, 0.05, EDG-1A-FR, EDG-1B-FR\n"
            "^EOS\n",
        )
        zf.writestr(
            "EXT-PWR.BEH",
            "EXT-PWR =\n"
            "* Name, Method, AvailableTime, Stress, Complexity\n"
            "HPI-OP-FAIL, SPAR-H, Nominal, High, Moderate\n"
            "^EOS\n",
        )
        zf.writestr(
            "EXT-PWR.END",
            "EXT-PWR =\n"
            'CD, "Core Damage", 0, 0\n'
            "^EOS\n",
        )
        zf.writestr(
            "EXT-PWR.CSD",
            "EXT-PWR, EDG-FT =\n"
            "EDG-CCF-FR +\n"
            "EDG-1A-FR * EDG-1B-FR .\n"
            "^EOS\n",
        )

    assert is_pra_file(zip_path)
    model = read_pra_file(zip_path)
    assert model.end_states.get("CD") == "Core Damage"
    assert model.cut_sets_for("EDG-FT") is not None
    assert model.basic_events["EDG-1A-FR"].attributes["component_tag"] == "EDG-1A"
    assert model.basic_events["EDG-1A-FR"].attributes["ccf_group_id"] == "EDG-CCF-FR"
    assert model.basic_events["EDG-CCF-FR"].attributes["is_ccf_group"] is True
    assert model.basic_events["HPI-OP-FAIL"].attributes["hep_method"] == "SPAR-H"
    assert model.basic_events["HPI-OP-FAIL"].attributes["hra_psf"]["stress"] == "High"

    # Verify registry_sync emits CCFGroup + HumanErrorEvent + explicit BEA tags
    from services.metadata_store import MetadataStore

    store = MetadataStore(tmp_path / "metadata.db")
    registry_sync.sync_pra_model_entities(store.db_path, "doc_ext", model)
    ccf = registry_sync.get_pra_entity(store.db_path, project_id="EXT-PWR", native_id="EDG-CCF-FR")
    assert ccf is not None and ccf["entity_type"] == "CCFGroup"
    hra = registry_sync.get_pra_entity(store.db_path, project_id="EXT-PWR", native_id="HPI-OP-FAIL")
    assert hra is not None and hra["entity_type"] == "HumanErrorEvent" and hra["hep_method"] == "SPAR-H"
    edg = registry_sync.get_pra_entity(store.db_path, project_id="EXT-PWR", native_id="EDG-1A-FR")
    assert edg is not None and edg["ccf_group_id"] == "EDG-CCF-FR" and edg["component_tag"] == "EDG-1A"


def test_openpra_json_sniff_roundtrip_and_non_pra_json_isolation(tmp_path):
    normal_json = tmp_path / "package.json"
    normal_json.write_text(json.dumps({"name": "web-app", "version": "1.0.0"}), encoding="utf-8")
    assert not is_pra_file(normal_json)

    openpra_payload = {
        "schema_version": "openpra-exchange.v1",
        "project_id": "OPENPRA-UNIT1",
        "model_name": "OPENPRA-UNIT1",
        "source_format": "openpra-json",
        "entities": {
            "initiating_events": [
                {"native_id": "IE-LOOP", "entity_type": "InitiatingEvent", "description": "Loss of Offsite Power", "mean_probability": 0.035}
            ],
            "basic_events": [
                {
                    "native_id": "EDG-1B-FS",
                    "entity_type": "BasicEvent",
                    "description": "Emergency Diesel Generator 1B Fail to Start",
                    "system_tag": "EDG",
                    "component_tag": "EDG-1B",
                    "failure_mode": "FS",
                    "mean_probability": 0.0029,
                    "mission_time_hr": 24,
                    "distribution": {"type": "beta", "params": {"alpha": 1.2, "beta": 412.0}},
                }
            ],
            "fault_trees": [
                {
                    "native_id": "EDG-TOP",
                    "top_gate": "EDG-TOP",
                    "gates": [{"native_id": "EDG-TOP", "gate_type": "or", "inputs": ["EDG-1B-FS"]}],
                }
            ],
            "ccf_groups": [
                {"native_id": "EDG-CCF-FS", "model_type": "alpha_factor", "member_events": ["EDG-1B-FS"]}
            ],
            "minimal_cut_sets": [
                {"context": "EDG-TOP", "kind": "fault_tree", "rank": 1, "events": ["EDG-1B-FS"]}
            ],
        },
    }
    pra_json = tmp_path / "unit1_model.json"
    pra_json.write_text(json.dumps(openpra_payload), encoding="utf-8")
    assert is_pra_file(pra_json)

    model = read_pra_file(pra_json)
    assert model.source_format == "openpra-json"
    assert model.name == "OPENPRA-UNIT1"
    assert "IE-LOOP" in model.initiating_events
    assert "EDG-1B-FS" in model.basic_events
    assert model.basic_events["EDG-1B-FS"].attributes["ccf_group_id"] == "EDG-CCF-FS"

    exported = export_openpra_json(model)
    assert exported["schema_version"] == "openpra-exchange.v1"
    reloaded = read_openpra_json([("reloaded.json", json.dumps(exported).encode("utf-8"))])
    assert reloaded.counts()["basic_events"] == model.counts()["basic_events"]


def test_enclave_mcp_classification_ceiling_and_five_tools(tmp_path, monkeypatch):
    from config import settings
    from services.indexer_manager import indexer_manager

    monkeypatch.setattr(settings, "enable_pra", True)
    mcp.sync_pra_tools()

    index_dir = tmp_path / "enclave_col" / "indexes"
    docs_dir = tmp_path / "enclave_col" / "documents"
    index_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)

    embedder = _StubEmbedder()
    vs = VectorStore(index_dir=index_dir, embedding_dim=embedder.embedding_dim)
    indexer = DocumentIndexer(
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(chunk_size=600, chunk_overlap=100),
        embedding_service=embedder,
        vector_store=vs,
    )
    indexer.collection_id = "enclave_col"

    # Ingest 4 documents at each classification tier
    docs_spec = [
        ("TechSpec_EDG_Rev12.txt", "tech_spec", "PUBLIC",
         "Technical Specification LCO 3.8.1 and SR 3.8.1.2: Emergency Diesel Generator EDG-1B surveillance interval 31 days; fail to start probability 2.90E-03."),
        ("UFSAR_EDG_Prop.txt", "ufsar", "PROPRIETARY",
         "UFSAR Section 8.3.1 Proprietary EDG-1B vendor qualification data and 24-hour mission time basis."),
        ("Calc_EDG_810.txt", "calc_note", "EXPORT_CONTROLLED_810",
         "Export Controlled 10 CFR 810 calculation note for EDG-1B diesel generator loading margin."),
        ("Security_EDG_SGI.txt", "procedure", "SAFEGUARDS",
         "SAFEGUARDS security response boundary for EDG-1B vital area physical protection."),
    ]
    doc_ids = {}
    for fname, dtype, tier, body in docs_spec:
        fpath = docs_dir / fname
        fpath.write_text(body, encoding="utf-8")
        meta = indexer.index_document(fpath, fname, collection_id="enclave_col")
        doc_ids[tier] = meta.document_id
        vs.metadata_store.traceability.upsert_document_revision(
            document_id=meta.document_id,
            filename=fname,
            content_sha256=meta.content_hash or ("f" * 64),
            doc_type=dtype,
            classification=tier,
        )

    # Ingest OpenPRA JSON model
    pra_json = docs_dir / "UNIT1.json"
    pra_json.write_text(
        json.dumps({
            "schema_version": "openpra-exchange.v1",
            "project_id": "UNIT1",
            "model_name": "UNIT1",
            "source_format": "openpra-json",
            "entities": {
                "basic_events": [{
                    "native_id": "EDG-1B-FS",
                    "entity_type": "BasicEvent",
                    "description": "Emergency Diesel Generator EDG-1B Fail to Start",
                    "system_tag": "EDG",
                    "component_tag": "EDG-1B",
                    "failure_mode": "FS",
                    "mean_probability": 0.0029,
                    "mission_time_hr": 24,
                }],
                "fault_trees": [{
                    "native_id": "EDG-FT",
                    "top_gate": "EDG-FT",
                    "gates": [{"native_id": "EDG-FT", "gate_type": "or", "inputs": ["EDG-1B-FS"]}],
                }],
                "minimal_cut_sets": [{"context": "EDG-FT", "kind": "fault_tree", "rank": 1, "events": ["EDG-1B-FS"]}],
            },
        }),
        encoding="utf-8",
    )
    pra_meta = indexer.index_document(pra_json, pra_json.name, collection_id="enclave_col")
    assert pra_meta.source_format == "pra-openpra"

    monkeypatch.setattr(mcp, "_resolve_collection_id", lambda cid=None: "enclave_col")
    monkeypatch.setattr(indexer_manager, "get_indexer", lambda cid: indexer)

    # 1. Verify token creation policy: untrusted cannot request > PUBLIC
    with pytest.raises(ValueError, match="enclave_trusted"):
        mcp_tokens.generate_token("alice", "bad-tok", enclave_trusted=False, classification_ceiling="PROPRIETARY")

    trusted_tok = mcp_tokens.generate_token(
        "alice", "saphire-enclave", can_write=True, enclave_trusted=True, classification_ceiling="EXPORT_CONTROLLED_810"
    )
    assert trusted_tok["enclave_trusted"] is True
    assert trusted_tok["classification_ceiling"] == "EXPORT_CONTROLLED_810"

    # 2. Untrusted MCP context -> strictly PUBLIC even if caller asks for SAFEGUARDS
    t1 = mcp._request_mcp_enclave_trusted.set(False)
    t2 = mcp._request_mcp_classification_ceiling.set("PUBLIC")
    try:
        untrusted_res = mcp.search_evidence(query="EDG-1B", classification_ceiling="SAFEGUARDS", top_k=10)
        assert untrusted_res["effective_classification_ceiling"] == "PUBLIC"
        returned_tiers = {r["classification_tier"] for r in untrusted_res["results"]}
        assert returned_tiers <= {"PUBLIC"}
        assert doc_ids["SAFEGUARDS"] not in {r["document_id"] for r in untrusted_res["results"]}
        assert doc_ids["PROPRIETARY"] not in {r["document_id"] for r in untrusted_res["results"]}
    finally:
        mcp._request_mcp_enclave_trusted.reset(t1)
        mcp._request_mcp_classification_ceiling.reset(t2)

    # 3. Enclave-trusted MCP context capped at EXPORT_CONTROLLED_810 -> sees PUBLIC/PROPRIETARY/810, NEVER SAFEGUARDS
    t1 = mcp._request_mcp_enclave_trusted.set(True)
    t2 = mcp._request_mcp_classification_ceiling.set("EXPORT_CONTROLLED_810")
    t3 = mcp._request_mcp_can_write.set(True)
    try:
        enclave_res = mcp.search_evidence(query="EDG-1B", classification_ceiling="SAFEGUARDS", top_k=10)
        assert enclave_res["effective_classification_ceiling"] == "EXPORT_CONTROLLED_810"
        returned_doc_ids = {r["document_id"] for r in enclave_res["results"]}
        assert doc_ids["PUBLIC"] in returned_doc_ids
        assert doc_ids["PROPRIETARY"] in returned_doc_ids
        assert doc_ids["EXPORT_CONTROLLED_810"] in returned_doc_ids
        assert doc_ids["SAFEGUARDS"] not in returned_doc_ids

        # 4. propose_basis_citations + record_verified_trace + lookup_pra_entity_basis
        prop = mcp.propose_basis_citations(
            entity_metadata={
                "project_id": "UNIT1",
                "entity_type": "BasicEvent",
                "native_id": "EDG-1B-FS",
                "description": "Emergency Diesel Generator EDG-1B Fail to Start",
                "mean_probability": 0.0029,
                "mission_time_hr": 24,
            },
            classification_ceiling="EXPORT_CONTROLLED_810",
            persist_drafts=True,
        )
        assert prop["candidates"]
        cit_id = prop["candidates"][0]["citation"]["citation_id"]

        ver = mcp.record_verified_trace(
            entity_id="pra:UNIT1:BasicEvent:EDG-1B-FS",
            citation_id=cit_id,
            reviewer_id="eng.smith@plant.local",
            rationale="Verified EDG-1B fail-to-start surveillance and reliability basis.",
            target_state="ENGINEER_VERIFIED",
        )
        assert ver["link"]["lifecycle_state"] == "ENGINEER_VERIFIED"
        assert ver["verification"]["record_sha256"]

        basis = mcp.lookup_pra_entity_basis(
            project_id="UNIT1",
            entity_type="BasicEvent",
            entity_id="EDG-1B-FS",
            classification_ceiling="EXPORT_CONTROLLED_810",
        )
        assert basis["basis_summary"]["status"] == "VERIFIED"
        assert basis["workbench_url"].startswith("/workbench/pra/UNIT1/event/EDG-1B-FS")

        # 5. evaluate_change_impact -> Tech Specs + UFSAR + linked PRA entities + 8-criterion 50.59 checklist
        impact = mcp.evaluate_change_impact(
            proposed_change_text="Extend EDG-1B monthly surveillance test interval from 31 days to 60 days",
            target_system_tags=["EDG", "EDG-1B"],
            pra_project_id="UNIT1",
            classification_ceiling="EXPORT_CONTROLLED_810",
        )
        assert impact["lifecycle_state"] == "DRAFT_AI_PROPOSED"
        assert len(impact["screening_checklist_5059"]) == 8
        assert any(d["document_id"] == doc_ids["PUBLIC"] for d in impact["affected_tech_specs"])
        assert any(e["native_id"] == "EDG-1B-FS" for e in impact["affected_pra_entities"])
        assert doc_ids["SAFEGUARDS"] not in {
            d["document_id"] for d in (*impact["affected_tech_specs"], *impact["affected_ufsar_commitments"])
        }
    finally:
        mcp._request_mcp_can_write.reset(t3)
        mcp._request_mcp_classification_ceiling.reset(t2)
        mcp._request_mcp_enclave_trusted.reset(t1)

    # Confirm every new tool satisfies FastMCP title/annotations contract
    tools = {t.name: t for t in asyncio.run(mcp._clio_mcp.list_tools())}
    for name in (
        "search_evidence",
        "record_verified_trace",
        "lookup_pra_entity_basis",
        "propose_basis_citations",
        "evaluate_change_impact",
    ):
        assert name in tools
        assert tools[name].title
        assert tools[name].annotations is not None
        assert tools[name].annotations.title == tools[name].title
