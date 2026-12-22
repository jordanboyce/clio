"""Tests for profile-driven custom_schema validation and deterministic field_coverage reporting.

Covers:
  1. Export Profile ``custom_schema`` validation (key normalization, all 6 types,
     ``ordered_enum`` order preservation, ``labels``, ``role``, legacy aliases).
  2. Non-fatal ``--check`` pre-flight warnings for missing or out-of-enum values.
  3. Canonical custom metadata flowing deterministically into ``works.json`` and
     ``manifest.json`` ``field_coverage`` (Draft 2020-12 schema-validated,
     byte-identical across re-exports, quarantined and excluded roles omitted).
  4. ``GET /documents/facets`` and ``MetadataStore.get_filter_facets`` additive
     ``field_coverage`` with quarantined sources excluded and best-effort profile
     schema attachment, plus empty/untagged collection fallbacks.
  5. ``POST /documents/metadata/batch`` and ``clio_cli.py metadata-sync`` end-to-end.
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Tuple

import jsonschema
import numpy as np
import pytest

from models.schemas import ChunkMetadata
from services import static_export as se
from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from services.metadata_store import MetadataStore
from services.static_export import profiles, record_schemas
from services.static_export.common import StaticExportError
from tests.test_collection_bundle import env  # noqa: F401
from tests.test_governance import FakeEmbedder


@pytest.fixture()
def site(env, monkeypatch):  # noqa: F811
    monkeypatch.setitem(se.BROWSER_MODELS, "fake-embed", {"model": "Xenova/fake-embed", "pooling": "mean"})
    monkeypatch.setattr("services.indexer_manager.local_model_cached", lambda _m: True)
    return env


def _build_collection(
    name: str,
    files: List[Tuple[str, str]],
    *,
    sensitivity: str = "public",
) -> Tuple[str, Dict[str, str]]:
    cid = collection_service.create_collection(
        name, f"{name} description", embedding_model="fake-embed"
    )["id"]
    app_db.update_collection(cid, sensitivity=sensitivity)
    indexer = indexer_manager.get_indexer(cid)
    docs_dir = collection_service.get_documents_path(cid)
    doc_ids: Dict[str, str] = {}

    for fname, body in files:
        did = f"doc_{hashlib.sha256(fname.encode('utf-8')).hexdigest()[:10]}"
        doc_ids[fname] = did
        (docs_dir / fname).write_text(body, encoding="utf-8")
        content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        chunk = ChunkMetadata(
            chunk_id=f"{did}_c000",
            document_id=did,
            filename=fname,
            page_number=1,
            chunk_index=0,
            text=body,
            source_format=Path(fname).suffix.lstrip(".") or "txt",
            extraction_method="text",
        )
        indexer.vector_store.metadata_store.add_document(
            document_id=did,
            filename=fname,
            num_pages=1,
            num_chunks=1,
            upload_timestamp="2026-12-20T00:00:00Z",
            source_format=Path(fname).suffix.lstrip(".") or "txt",
            extraction_method="text",
            embedding_model="fake-embed",
            content_hash=content_hash,
            file_size=len(body.encode("utf-8")),
        )
        vecs = np.asarray(FakeEmbedder().embed_texts([chunk.text]), dtype=np.float32)
        indexer.vector_store.add_chunks([chunk], vecs)

    indexer.vector_store.save()
    return cid, doc_ids


def _validate_manifest_and_works(out_dir: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    works = json.loads((out_dir / "works.json").read_text(encoding="utf-8"))
    manifest_schema = json.loads((out_dir / "schemas" / "manifest.schema.json").read_text(encoding="utf-8"))
    works_schema = json.loads((out_dir / "schemas" / "works.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(manifest_schema).validate(manifest)
    jsonschema.Draft202012Validator(works_schema).validate(works)
    return manifest, works


# ── 1. custom_schema validation ──────────────────────────────────────────────


def test_custom_schema_validation_and_ordered_enum_order():
    assert profiles.validate_custom_schema({}) == {}
    assert profiles.validate_custom_schema(None) == {}

    schema = profiles.validate_custom_schema({
        "Lifecycle Stage": {
            "type": "ordered_enum",
            "values": ["Concept", "Prototype", "Pilot", "Production"],
            "labels": {"Concept": "Stage 1: Concept", "Production": "Stage 4: Production"},
            "role": "stage",
        },
        "Department": {
            "type": "enum",
            "values": ["Operations", "Engineering", "Finance"],
            "role": "sector",
        },
        "Tags": {"type": "string_list", "role": "tag"},
        "Published On": {"type": "date"},
        "Score": {"type": "number"},
        "Legacy Year": {"type": "integer"},
        "Legacy Status": {"type": "string", "enum": ["Open", "Closed"]},
    })

    # Normalized keys, sorted deterministically, ordered_enum preserves exact declared order.
    assert list(schema.keys()) == [
        "department",
        "legacy_status",
        "legacy_year",
        "lifecycle_stage",
        "published_on",
        "score",
        "tags",
    ]
    assert schema["lifecycle_stage"]["values"] == ["Concept", "Prototype", "Pilot", "Production"]
    assert schema["lifecycle_stage"]["role"] == "stage"
    assert schema["lifecycle_stage"]["labels"]["Concept"] == "Stage 1: Concept"
    assert schema["legacy_year"]["type"] == "number"
    assert schema["legacy_status"]["values"] == ["Open", "Closed"]


@pytest.mark.parametrize(
    "bad_schema",
    [
        "not-a-dict",
        {"bad$key!": {"type": "string"}},
        {"stage": "not-an-object"},
        {"stage": {"type": "bogus_type"}},
        {"stage": {"type": "ordered_enum"}},
        {"stage": {"type": "ordered_enum", "values": []}},
        {"stage": {"type": "enum", "values": [""]}},
        {"stage": {"type": "string", "role": "not_a_role"}},
        {"stage": {"type": "string", "labels": ["not", "a", "dict"]}},
        {"Stage": {"type": "string"}, "stage": {"type": "string"}},
    ],
)
def test_custom_schema_rejects_invalid_specs(bad_schema):
    with pytest.raises(StaticExportError):
        profiles.validate_custom_schema(bad_schema)


def test_validate_custom_value_across_types():
    stage_spec = {"type": "ordered_enum", "values": ["Alpha", "Beta", "Gamma"]}
    assert profiles.validate_custom_value("Beta", stage_spec)[0] is True
    assert profiles.validate_custom_value("Delta", stage_spec)[0] is False

    date_spec = {"type": "date"}
    assert profiles.validate_custom_value("2026-06-15", date_spec)[0] is True
    assert profiles.validate_custom_value("2026-06", date_spec)[0] is True
    assert profiles.validate_custom_value("2026", date_spec)[0] is True
    assert profiles.validate_custom_value("2026-13-40", date_spec)[0] is False
    assert profiles.validate_custom_value("not-a-date", date_spec)[0] is False

    num_spec = {"type": "number"}
    assert profiles.validate_custom_value("42.5", num_spec)[0] is True
    assert profiles.validate_custom_value(0, num_spec)[0] is True
    assert profiles.validate_custom_value("nan", num_spec)[0] is False
    assert profiles.validate_custom_value("abc", num_spec)[0] is False
    assert profiles.validate_custom_value(True, num_spec)[0] is False

    list_spec = {"type": "string_list", "values": ["Red", "Blue"]}
    assert profiles.validate_custom_value(["Red", "Blue"], list_spec)[0] is True
    assert profiles.validate_custom_value(["Red", "Green"], list_spec)[0] is False


# ── 2 & 3. Record export field_coverage, warnings, quarantine & determinism ──


def test_record_export_field_coverage_quarantine_roles_and_determinism(site, tmp_path):
    cid, doc_ids = _build_collection(
        "Coverage Record Test",
        [
            ("RPT-2026-001.pdf", "First public technical brief on scheduling."),
            ("RPT-2026-002.pdf", "Second public technical brief on logistics."),
            ("RPT-2026-003.pdf", "Third public technical brief on telemetry."),
            ("RPT-2026-004-held.pdf", "Fourth source that will be quarantined."),
            ("CCN-26-001 Cover Letter.pdf", "Transmittal cover letter excluded by role policy."),
        ],
    )
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store

    # Quarantine the fourth source.
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE documents SET policy_status = 'quarantined' WHERE document_id = ?",
            (doc_ids["RPT-2026-004-held.pdf"],),
        )
        conn.commit()

    # Tag sources via bulk_set_document_metadata (canonical metadata path).
    store.bulk_set_document_metadata({
        doc_ids["RPT-2026-001.pdf"]: {
            "stage": "Concept",
            "sector": "North",
            "tags": ["analytics", "ops"],
            "budget": "1200",
            "published_on": "2026-01-15",
            "adhoc_note": "alpha",
        },
        doc_ids["RPT-2026-002.pdf"]: {
            "stage": "Pilot",
            "sector": "South",
            "tags": ["ops"],
            "budget": "not-a-number",
            "published_on": "2026-03-10",
        },
        doc_ids["RPT-2026-003.pdf"]: {
            "stage": "UnknownStage",
            "sector": "North",
        },
        # Quarantined and role-excluded sources carry values that must NOT leak into coverage.
        doc_ids["RPT-2026-004-held.pdf"]: {
            "stage": "Production",
            "secret_only_key": "must-not-appear",
        },
        doc_ids["CCN-26-001 Cover Letter.pdf"]: {
            "stage": "Production",
            "letter_only_key": "must-not-appear",
        },
    })

    profile = profiles.default_profile("portal")
    profile["custom_schema"] = {
        "stage": {
            "type": "ordered_enum",
            "values": ["Concept", "Prototype", "Pilot", "Production"],
            "labels": {"Concept": "Phase 1"},
            "role": "stage",
        },
        "sector": {
            "type": "enum",
            "values": ["North", "South", "East", "West"],
            "role": "sector",
        },
        "tags": {"type": "string_list", "role": "tag"},
        "budget": {"type": "number"},
        "published_on": {"type": "date"},
        "unused_declared": {"type": "string", "role": "label"},
    }
    profiles.save_profile(cid, "portal", profile)

    # Pre-flight --check reports non-fatal warnings for invalid & missing custom_schema fields,
    # without blocking export (ready remains True).
    preview = se.preview_record(cid, profile_name="portal")
    assert preview["ready"] is True
    warning_codes = {w["code"] for w in preview["warnings"]}
    assert "invalid_custom_values" in warning_codes
    assert "incomplete_custom_fields" in warning_codes
    invalid_fields = {(item["work_id"], item["field"]) for item in preview["invalid_custom_values"]}
    assert ("RPT-2026-002", "budget") in invalid_fields
    assert ("RPT-2026-003", "stage") in invalid_fields
    assert preview["missing_custom_fields"]["unused_declared"]["missing"] == 3
    assert preview["field_coverage"]["total_works"] == 3

    # Export twice at different release timestamps -> manifest.json & works.json byte-identical.
    out1 = tmp_path / "exp1"
    out2 = tmp_path / "exp2"
    se.write_record_export(cid, out1, confirm_public=True, profile_name="portal", released_at="2026-12-20T01:00:00Z")
    se.write_record_export(cid, out2, confirm_public=True, profile_name="portal", released_at="2026-12-21T02:00:00Z")

    assert (out1 / "manifest.json").read_bytes() == (out2 / "manifest.json").read_bytes()
    assert (out1 / "works.json").read_bytes() == (out2 / "works.json").read_bytes()

    manifest, works_doc = _validate_manifest_and_works(out1)

    # Canonical custom metadata flowed into works.json with sorted keys.
    works_by_id = {w["id"]: w for w in works_doc["works"]}
    assert set(works_by_id.keys()) == {"RPT-2026-001", "RPT-2026-002", "RPT-2026-003"}
    assert list(works_by_id["RPT-2026-001"]["custom"].keys()) == sorted(works_by_id["RPT-2026-001"]["custom"].keys())
    assert works_by_id["RPT-2026-001"]["custom"]["stage"] == "Concept"
    assert works_by_id["RPT-2026-001"]["custom"]["tags"] == ["analytics", "ops"]

    # Check manifest.json field_coverage accuracy & quarantine/role exclusion.
    fc = manifest["field_coverage"]
    assert fc["total_works"] == 3
    fields = fc["fields"]
    assert "secret_only_key" not in fields
    assert "letter_only_key" not in fields
    assert "adhoc_note" in fields
    assert fields["adhoc_note"] == {
        "populated": 1,
        "coverage": round(1 / 3, 4),
        "distinct_values": 1,
        "invalid_values": 0,
    }
    assert fields["stage"] == {
        "populated": 3,
        "coverage": 1.0,
        "distinct_values": 3,
        "type": "ordered_enum",
        "role": "stage",
        "ordered_values": ["Concept", "Prototype", "Pilot", "Production"],
        "labels": {"Concept": "Phase 1"},
        "invalid_values": 1,
    }
    assert fields["sector"]["populated"] == 3
    assert fields["sector"]["distinct_values"] == 2
    assert fields["sector"]["invalid_values"] == 0
    assert fields["budget"]["populated"] == 2
    assert fields["budget"]["invalid_values"] == 1
    assert fields["unused_declared"] == {
        "populated": 0,
        "coverage": 0.0,
        "distinct_values": 0,
        "type": "string",
        "role": "label",
        "invalid_values": 0,
    }


def test_untagged_collection_record_export_degrades_cleanly(site, tmp_path):
    cid, _ = _build_collection(
        "Untagged Record Test",
        [("DOC-2026-100.pdf", "Plain untagged source body.")],
    )
    preview = se.preview_record(cid)
    assert preview["ready"] is True
    assert preview["field_coverage"] == {"total_works": 1, "fields": {}}

    out = tmp_path / "untagged_out"
    se.write_record_export(cid, out, confirm_public=True, released_at="2026-12-20T00:00:00Z")
    manifest, _ = _validate_manifest_and_works(out)
    assert manifest["field_coverage"] == {"total_works": 1, "fields": {}}


# ── 4. GET /documents/facets + MetadataStore.get_filter_facets ───────────────


def test_facets_field_coverage_excludes_quarantined_and_attaches_profile(site, monkeypatch):
    from fastapi.testclient import TestClient
    from api import deps
    from main import app

    monkeypatch.setattr(deps, "_initialized", True)

    cid, doc_ids = _build_collection(
        "Facets Coverage Test",
        [
            ("alpha.pdf", "First document body."),
            ("beta.pdf", "Second document body."),
            ("gamma.pdf", "Third document body."),
            ("quarantined.pdf", "Quarantined document body."),
        ],
    )
    store = indexer_manager.get_indexer(cid).vector_store.metadata_store

    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE documents SET policy_status = 'quarantined' WHERE document_id = ?",
            (doc_ids["quarantined.pdf"],),
        )
        conn.commit()

    client = TestClient(app)

    # Confirm POST /documents/metadata/batch works for arbitrary keys without changes.
    batch_resp = client.post(
        "/documents/metadata/batch",
        params={"collection_id": cid},
        json={
            "updates": {
                doc_ids["alpha.pdf"]: {"stage": "Draft", "region": "West", "tags": ["core", "v2"]},
                doc_ids["beta.pdf"]: {"stage": "Approved", "region": "East"},
                doc_ids["gamma.pdf"]: {"stage": "Bogus"},
                doc_ids["quarantined.pdf"]: {"stage": "Published", "hidden_key": "secret"},
            },
            "merge": True,
        },
    )
    assert batch_resp.status_code == 200, batch_resp.text

    # Before any profile is saved: /documents/facets still works and returns coverage without profile schema.
    r1 = client.get("/documents/facets", params={"collection_id": cid})
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert set(b1["source_formats"]) == {"pdf"}
    assert "hidden_key" not in b1["metadata"]
    fc1 = b1["field_coverage"]
    assert fc1["total_documents"] == 3  # quarantined source excluded!
    assert "hidden_key" not in fc1["fields"]
    assert fc1["fields"]["stage"] == {"populated": 3, "coverage": 1.0, "distinct_values": 3}
    assert fc1["fields"]["region"] == {"populated": 2, "coverage": round(2 / 3, 4), "distinct_values": 2}
    assert fc1["fields"]["tags"] == {"populated": 1, "coverage": round(1 / 3, 4), "distinct_values": 2}

    # Save a named profile with custom_schema -> best-effort attachment on /documents/facets.
    prof = profiles.default_profile("viz")
    prof["custom_schema"] = {
        "stage": {
            "type": "ordered_enum",
            "values": ["Draft", "Review", "Approved", "Published"],
            "role": "stage",
        },
        "region": {"type": "enum", "values": ["East", "West"], "role": "sector"},
        "missing_key": {"type": "string", "role": "group"},
    }
    profiles.save_profile(cid, "viz", prof)

    r2 = client.get("/documents/facets", params={"collection_id": cid, "profile": "viz"})
    assert r2.status_code == 200, r2.text
    fc2 = r2.json()["field_coverage"]
    assert fc2["profile"] == {"name": "viz", "version": "1.0.0"}
    assert fc2["fields"]["stage"] == {
        "populated": 3,
        "coverage": 1.0,
        "distinct_values": 3,
        "type": "ordered_enum",
        "role": "stage",
        "ordered_values": ["Draft", "Review", "Approved", "Published"],
        "invalid_values": 1,
    }
    assert fc2["fields"]["missing_key"] == {
        "populated": 0,
        "coverage": 0.0,
        "distinct_values": 0,
        "type": "string",
        "role": "group",
        "invalid_values": 0,
    }

    # Unknown profile query never fails /documents/facets.
    r3 = client.get("/documents/facets", params={"collection_id": cid, "profile": "does-not-exist"})
    assert r3.status_code == 200
    assert "profile" not in r3.json()["field_coverage"]


def test_empty_store_facets_coverage_fallback(tmp_path):
    store = MetadataStore(tmp_path / "empty.db")
    facets = store.get_filter_facets()
    assert facets["source_formats"] == []
    assert facets["metadata"] == {}
    assert facets["field_coverage"] == {"total_documents": 0, "fields": {}}


# ── 5. clio_cli.py metadata-sync helper ──────────────────────────────────────


def test_cli_metadata_sync_csv_and_dry_run(tmp_path, monkeypatch, capsys):
    script = Path(__file__).resolve().parent.parent / "skills" / "clio" / "scripts" / "clio_cli.py"
    spec = importlib.util.spec_from_file_location("clio_cli_sync_test", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    posted: List[Dict[str, Any]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, payload):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/api/collections":
                return self._send(200, {"collections": [{"id": "col1", "name": "Catalog"}]})
            if self.path.startswith("/documents/facets"):
                return self._send(200, {
                    "collection_id": "col1",
                    "documents": [
                        {"document_id": "d1", "filename": "alpha.pdf"},
                        {"document_id": "d2", "filename": "dup.pdf"},
                        {"document_id": "d3", "filename": "dup.pdf"},
                    ],
                })
            return self._send(404, {"detail": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            posted.append(body)
            return self._send(200, {"collection_id": "col1", "updated": body["updates"]})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        csv_file = tmp_path / "tags.csv"
        csv_file.write_text(
            "filename,stage,tags\n"
            "alpha.pdf,Pilot,core;analytics\n"
            "dup.pdf,Draft,x\n"
            "missing.pdf,Draft,y\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("CLIO_URL", f"http://127.0.0.1:{port}")
        monkeypatch.delenv("CLIO_TOKEN", raising=False)

        # Dry run makes zero POST requests.
        rc_dry = cli.main(["--json", "metadata-sync", str(csv_file), "-c", "col1", "--list-sep", ";", "--dry-run"])
        assert rc_dry == 0
        dry_out = json.loads(capsys.readouterr().out)
        assert dry_out["dry_run"] is True
        assert dry_out["matched"] == 1
        assert dry_out["unmatched"] == ["missing.pdf"]
        assert dry_out["ambiguous"] == ["dup.pdf"]
        assert posted == []

        # Live sync posts matched document with split list values.
        rc = cli.main(["--json", "metadata-sync", str(csv_file), "-c", "col1", "--list-sep", ";"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["updated"] == 1
        assert len(posted) == 1
        assert posted[0] == {
            "updates": {"d1": {"stage": "Pilot", "tags": ["core", "analytics"]}},
            "merge": True,
        }
    finally:
        srv.shutdown()
        srv.server_close()
