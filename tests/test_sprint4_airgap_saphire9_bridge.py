"""Sprint 4 verification tests:
- Pillar 5: Fail-closed CLIO_AIRGAP_MODE egress guard (blocks external hosts, allows loopback/enclave),
  local asset readiness verifier, GET /api/workbench/airgap/status, and offline CycloneDX 1.5 SBOM
- Pillar 2 (SAPHIRE 9 readiness): Clean-room read-only SAPHIRE 9 SQLite project reader +
  end-to-end SAPHIRE 8 (MAR-D) -> SAPHIRE 9 (SQLite) upgrade continuity preserving NQA-1
  verified entity_evidence_links and hash-chained audit_verifications
- Pillar 6: SAPHIRE desktop clio:// URI parser + WebSocket /api/workbench/ws &
  POST /api/workbench/bridge/focus live focus push
"""

from __future__ import annotations

import json
import socket
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from adapters.pra_saphire import basis_linker
from adapters.pra_saphire.readers.saphire9_sqlite import (
    looks_like_saphire9_sqlite_path,
    read_saphire9_sqlite,
)
from scripts.generate_sbom import build_cyclonedx_sbom, write_sbom
from scripts.saphire_bridge.clio_uri_handler import parse_clio_uri
from services import airgap
from services.chunker import TextChunker
from services.document_extractor import DocumentExtractor
from services.indexing.indexer import DocumentIndexer
from services.pra.readers import is_pra_file, read_pra_file
from services.vector_store import VectorStore
from tests.test_sprint1_traceability_workbench import (
    _NullEmbedder,
    _make_minimal_pdf,
    _make_sample_mard_zip,
)


def _make_saphire9_sqlite_project(path: Path, *, project_name: str = "DEMO-PWR", afw_prob: float = 1.09e-3) -> Path:
    """Create a clean-room synthetic SAPHIRE 9 SQLite project database."""
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE projects (
                project_id TEXT PRIMARY KEY,
                description TEXT
            );
            CREATE TABLE basic_events (
                name TEXT PRIMARY KEY,
                description TEXT,
                calc_prob REAL,
                failure_rate REAL,
                mission_time_hr REAL,
                distribution TEXT,
                dist_param REAL,
                system_tag TEXT,
                component_tag TEXT,
                failure_mode TEXT,
                is_initiating INTEGER DEFAULT 0
            );
            CREATE TABLE fault_trees (
                name TEXT PRIMARY KEY,
                top_gate TEXT,
                description TEXT
            );
            CREATE TABLE gates (
                name TEXT PRIMARY KEY,
                fault_tree TEXT,
                gate_type TEXT,
                inputs TEXT,
                description TEXT
            );
            CREATE TABLE event_trees (
                name TEXT PRIMARY KEY,
                initiating_event TEXT,
                description TEXT
            );
            CREATE TABLE sequences (
                name TEXT PRIMARY KEY,
                event_tree TEXT,
                end_state TEXT,
                description TEXT
            );
            CREATE TABLE cut_sets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fault_tree TEXT,
                events TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO projects (project_id, description) VALUES (?, ?)",
            (project_name, "Upgraded SAPHIRE 9 SQLite PWR PRA Project"),
        )
        conn.executemany(
            """
            INSERT INTO basic_events
            (name, description, calc_prob, failure_rate, mission_time_hr, distribution, dist_param, system_tag, component_tag, failure_mode, is_initiating)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("IE-LOOP", "Loss of Offsite Power Initiating Event", 3.5e-2, None, None, "Lognormal", 3.0, "ELEC", "GRID", "IE", 1),
                ("AFW-MDP-A-FS", "AFW MOTOR-DRIVEN PUMP A FAILS TO START", afw_prob, None, 24.0, "Beta", 1950.0, "AFW", "AFW-MDP-A", "FS", 0),
                ("MOV-101A-FO", "AFW ISOLATION VALVE MOV-101A FAILS TO OPEN", 1.20e-3, None, None, "Lognormal", 3.0, "AFW", "MOV-101A", "FO", 0),
                ("EDG-1B-FR", "EMERGENCY DIESEL GENERATOR EDG-1B FAILS TO RUN", 2.00e-2, 8.40e-4, 24.0, "Gamma", 2.5, "EDG", "EDG-1B", "FR", 0),
            ],
        )
        conn.execute(
            "INSERT INTO fault_trees (name, top_gate, description) VALUES (?, ?, ?)",
            ("AFW-FT", "AFW-FT", "Auxiliary Feedwater Top Fault Tree"),
        )
        conn.executemany(
            "INSERT INTO gates (name, fault_tree, gate_type, inputs, description) VALUES (?, ?, ?, ?, ?)",
            [
                ("AFW-FT", "AFW-FT", "or", "AFW-TRAIN-A AFW-TRAIN-B", "Top OR gate"),
                ("AFW-TRAIN-A", "AFW-FT", "or", "AFW-MDP-A-FS MOV-101A-FO", "Train A"),
                ("AFW-TRAIN-B", "AFW-FT", "or", "EDG-1B-FR", "Train B"),
            ],
        )
        conn.execute(
            "INSERT INTO event_trees (name, initiating_event, description) VALUES (?, ?, ?)",
            ("LOOP-ET", "IE-LOOP", "Loss of Offsite Power Event Tree"),
        )
        conn.execute(
            "INSERT INTO sequences (name, event_tree, end_state, description) VALUES (?, ?, ?, ?)",
            ("LOOP-01", "LOOP-ET", "CD", "Core Damage on AFW failure"),
        )
        conn.executemany(
            "INSERT INTO cut_sets (fault_tree, events) VALUES (?, ?)",
            [
                ("AFW-FT", "AFW-MDP-A-FS * EDG-1B-FR"),
                ("AFW-FT", "MOV-101A-FO * EDG-1B-FR"),
            ],
        )
        conn.commit()
    return path


def test_airgap_egress_guard_blocks_external_hosts_and_allows_loopback():
    try:
        allowed = airgap.install_egress_guard(allowed_hosts={"ollama"})
        assert "127.0.0.1" in allowed
        assert "ollama" in allowed
        assert airgap.is_egress_guard_installed() is True

        # External hosts MUST fail closed before any packet is sent
        with pytest.raises(airgap.AirgapEgressBlockedError):
            socket.create_connection(("api.openai.com", 443), timeout=0.2)
        with pytest.raises(airgap.AirgapEgressBlockedError):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.connect(("8.8.8.8", 53))
            finally:
                s.close()

        # Loopback socket creation is permitted (bind a local ephemeral listener and connect)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            cli = socket.create_connection(("127.0.0.1", port), timeout=1.0)
            cli.close()
        finally:
            srv.close()
    finally:
        airgap.uninstall_egress_guard()
        assert airgap.is_egress_guard_installed() is False


def test_airgap_readiness_endpoint_and_cyclonedx_sbom(tmp_path: Path):
    import main

    client = TestClient(main.app)
    resp = client.get("/api/workbench/airgap/status")
    assert resp.status_code == 200
    body = resp.json()
    assert "checks" in body and len(body["checks"]) >= 4
    assert "allowed_hosts" in body

    repo_root = Path(__file__).resolve().parent.parent
    sbom = build_cyclonedx_sbom(repo_root)
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    assert any(c["purl"].startswith("pkg:pypi/") for c in sbom["components"])
    assert any(c["purl"].startswith("pkg:npm/") for c in sbom["components"])

    out_path = tmp_path / "sbom.cdx.json"
    written = write_sbom(repo_root, out_path)
    assert out_path.exists()
    assert written["component_count"] == len(sbom["components"])
    assert len(written["sha256"]) == 64


def test_saphire9_sqlite_reader_and_saphire8_to_9_upgrade_preserves_verified_traces(tmp_path: Path, monkeypatch):
    import config

    monkeypatch.setattr(config.settings, "enable_pra", True)

    # 1. Generic non-PRA SQLite DB is NOT sniffed as a PRA model
    unrelated_db = tmp_path / "notes.sqlite"
    with sqlite3.connect(unrelated_db) as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.commit()
    assert looks_like_saphire9_sqlite_path(unrelated_db) is False
    assert is_pra_file(unrelated_db) is False

    # 2. SAPHIRE 9 SQLite project (.saph) IS sniffed and parsed read-only
    s9_path = _make_saphire9_sqlite_project(tmp_path / "DEMO-PWR.saph", project_name="DEMO-PWR", afw_prob=1.09e-3)
    assert looks_like_saphire9_sqlite_path(s9_path) is True
    assert is_pra_file(s9_path) is True
    model = read_pra_file(s9_path)
    assert model.source_format == "saphire9-sqlite"
    assert model.name == "DEMO-PWR"
    assert "AFW-MDP-A-FS" in model.basic_events
    assert "IE-LOOP" in model.initiating_events
    assert "AFW-FT" in model.fault_trees
    assert "LOOP-ET" in model.event_trees
    assert model.basic_events["AFW-MDP-A-FS"].probability == pytest.approx(1.09e-3)

    # 3. End-to-end SAPHIRE 8 (MAR-D) -> SAPHIRE 9 (.saph SQLite) upgrade preserves verified NQA-1 links!
    index_dir = tmp_path / "indexes"
    docs_dir = tmp_path / "documents"
    index_dir.mkdir()
    docs_dir.mkdir()
    embedder = _NullEmbedder()
    vs = VectorStore(index_dir=index_dir, embedding_dim=embedder.embedding_dim)
    indexer = DocumentIndexer(
        document_extractor=DocumentExtractor(),
        text_chunker=TextChunker(chunk_size=1000, chunk_overlap=80),
        embedding_service=embedder,
        vector_store=vs,
    )
    indexer.collection_id = "default"

    nureg_pdf = _make_minimal_pdf(
        docs_dir / "NUREG-CR-6928_Rev2.pdf",
        ["Table A-1 Motor-Driven Pump Reliability", "AFW-MDP-A-FS Fail to Start Mean = 1.09E-03, 24 hr."],
    )
    doc_pdf = indexer.index_document(document_path=nureg_pdf, filename=nureg_pdf.name, collection_id="default")

    # Index SAPHIRE 8 MAR-D first and record an engineer-verified trace
    mard_zip = _make_sample_mard_zip(docs_dir / "DEMO-PWR.zip")
    indexer.index_document(document_path=mard_zip, filename=mard_zip.name, collection_id="default")
    spans = vs.metadata_store.traceability.list_spans_for_document(doc_pdf.document_id)
    cit_id = spans[0]["citation_id"]

    basis_linker.record_verified_trace(
        indexer,
        entity_id="pra:DEMO-PWR:BasicEvent:AFW-MDP-A-FS",
        citation_id=cit_id,
        reviewer_id="eng-bob",
        rationale="Verified on SAPHIRE 8 MAR-D model.",
        collection_id="default",
    )

    # Now ingest the upgraded SAPHIRE 9 SQLite project (.saph) for the same DEMO-PWR plant
    s9_in_docs = _make_saphire9_sqlite_project(docs_dir / "DEMO-PWR_v9.saph", project_name="DEMO-PWR", afw_prob=1.09e-3)
    indexer.index_document(document_path=s9_in_docs, filename=s9_in_docs.name, collection_id="default")

    # Lookup basis after upgrade: updated SAPHIRE 9 parameter (1.09E-03) + EXISTING VERIFIED LINK preserved!
    basis = basis_linker.lookup_pra_entity_basis(
        indexer,
        project_id="DEMO-PWR",
        entity_type="BasicEvent",
        entity_id="AFW-MDP-A-FS",
        collection_id="default",
    )
    assert basis["entity"]["mean_probability"] == pytest.approx(1.09e-3)
    assert basis["basis_summary"]["status"] == "VERIFIED"
    assert basis["basis_summary"]["verified_count"] == 1
    assert basis["links"][0]["verified_by"] == "eng-bob"
    assert basis["verifications"]
    assert vs.metadata_store.traceability.verify_audit_chain()["valid"] is True


def test_clio_uri_handler_and_websocket_focus_bridge(monkeypatch):
    import config
    import main

    monkeypatch.setattr(config.settings, "enable_pra", True)

    parsed = parse_clio_uri(
        "clio://pra/DEMO-PWR/event/AFW-MDP-A-FS?collection=nuclear&citation=cit_1234&host=http://127.0.0.1:8473"
    )
    assert parsed["project_id"] == "DEMO-PWR"
    assert parsed["entity_type"] == "BasicEvent"
    assert parsed["native_id"] == "AFW-MDP-A-FS"
    assert parsed["collection_id"] == "nuclear"
    assert parsed["citation_id"] == "cit_1234"
    assert parsed["deep_link"] == "http://127.0.0.1:8473/workbench/pra/DEMO-PWR/event/AFW-MDP-A-FS?c=nuclear&citation=cit_1234"

    ft_parsed = parse_clio_uri("clio://pra/DEMO-PWR/ft/AFW-FT")
    assert ft_parsed["entity_type"] == "FaultTree"
    assert "/workbench/pra/DEMO-PWR/ft/AFW-FT?c=default" in ft_parsed["deep_link"]

    with pytest.raises(ValueError):
        parse_clio_uri("https://example.com/not-clio")

    # Live WebSocket + POST /api/workbench/bridge/focus round-trip
    client = TestClient(main.app)
    with client.websocket_connect("/api/workbench/ws?collection_id=default") as ws:
        hello = ws.receive_json()
        assert hello == {"type": "connected", "collection_id": "default"}

        push_resp = client.post(
            "/api/workbench/bridge/focus",
            json={
                "collection_id": "default",
                "project_id": "DEMO-PWR",
                "entity_type": "BasicEvent",
                "native_id": "AFW-MDP-A-FS",
            },
        )
        assert push_resp.status_code == 200
        assert push_resp.json()["delivered"] == 1

        received = ws.receive_json()
        assert received["type"] == "focus_entity"
        assert received["project_id"] == "DEMO-PWR"
        assert received["native_id"] == "AFW-MDP-A-FS"
