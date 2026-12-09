"""Tests for portable collection exports (Markdown vault, Knowledge Graph, JSONL, CSV)."""

import csv
import io
import json
import xml.etree.ElementTree as ET
import zipfile

import pytest
from fastapi.testclient import TestClient

from api import deps
from main import app
from services import portable_export
from services.app_database import app_db
from tests.test_collection_bundle import _source_collection, env  # noqa: F401
from tests.test_static_export import _audit
from tests.test_static_reader import LONG, _add


def _zip_files(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name).decode("utf-8") for name in zf.namelist()}


def test_markdown_vault_exports_index_frontmatter_and_graph_and_skips_held(env):
    cid, _ = _source_collection(env, quarantine=True)
    _add(cid, "travel-policy.txt", LONG)

    data, filename, media_type, detail = portable_export.build_portable_export(
        cid, "markdown_vault", include_frontmatter=True, include_graph=True,
    )
    assert filename == "handbooks.vault.zip"
    assert media_type == "application/zip"
    assert detail["sources"] == 2

    files = _zip_files(data)
    assert "handbooks/INDEX.md" in files
    assert "handbooks/GRAPH.md" in files
    assert "handbooks/knowledge-graph.json" in files
    assert "handbooks/sources/holidays.md" in files
    assert "handbooks/sources/travel-policy.md" in files

    # Held/quarantined source never appears in any file.
    combined = "\n".join(files.values())
    assert "expenses" not in combined and "reimbursed" not in combined
    assert files["handbooks/sources/holidays.md"].startswith("---\n")
    assert "```mermaid" in files["handbooks/GRAPH.md"]


def test_knowledge_graph_json_and_graphml(env):
    cid, _ = _source_collection(env)
    jdata, jname, jtype, _ = portable_export.build_portable_export(cid, "graph_json")
    assert jname == "handbooks.graph.json"
    assert jtype.startswith("application/json")
    parsed = json.loads(jdata.decode("utf-8"))
    assert parsed["collection"]["id"] == cid
    assert len(parsed["graph"]["nodes"]) >= 1
    assert "networks" in parsed

    gdata, gname, gtype, _ = portable_export.build_portable_export(cid, "graph_graphml")
    assert gname == "handbooks.graphml"
    assert "graphml" in gtype
    root = ET.fromstring(gdata.decode("utf-8"))
    assert root.tag.endswith("graphml")


def test_jsonl_and_formula_safe_csv_and_selection_scoping(env):
    cid, ids = _source_collection(env)
    _add(cid, "=cmd.txt", "Safe content from formula-named file.")

    # Full JSONL
    jdata, jname, _, detail = portable_export.build_portable_export(cid, "jsonl")
    assert jname == "handbooks.passages.jsonl"
    rows = [json.loads(line) for line in jdata.decode("utf-8").splitlines() if line.strip()]
    assert len(rows) == detail["passages"]
    assert all("text" in r and "document_id" in r for r in rows)

    # Scoped to a single source
    only_id = ids[0]
    scoped_data, _, _, scoped_detail = portable_export.build_portable_export(
        cid, "jsonl", document_ids=[only_id],
    )
    scoped_rows = [json.loads(line) for line in scoped_data.decode("utf-8").splitlines() if line.strip()]
    assert scoped_detail["scoped"] is True
    assert scoped_detail["sources"] == 1
    assert all(r["document_id"] == only_id for r in scoped_rows)

    # CSV neutralizes formula-leading filenames
    cdata, cname, _, _ = portable_export.build_portable_export(cid, "csv")
    assert cname == "handbooks.sources.csv"
    parsed = list(csv.DictReader(io.StringIO(cdata.decode("utf-8"))))
    formula_row = next(r for r in parsed if "cmd.txt" in r["filename"])
    assert formula_row["filename"].startswith("'=")


def test_portable_preview_and_http_routes_audit(env, monkeypatch):
    cid, ids = _source_collection(env, quarantine=True)
    monkeypatch.setattr(deps, "_initialized", True)
    client = TestClient(app)

    preview = client.get(f"/api/collections/{cid}/export/portable/preview")
    assert preview.status_code == 200
    body = preview.json()
    assert body["documents"] == 1
    assert body["held_excluded"] == 1
    assert body["skill"]["available"] is True

    # Local-only classification disables the external agent skill while portable
    # owner exports still report markings clearly.
    app_db.update_collection(cid, classification="cui")
    cui_preview = client.get(f"/api/collections/{cid}/export/portable/preview").json()
    assert cui_preview["skill"]["available"] is False
    assert cui_preview["markings"]["local_only"] is True

    r = client.get(
        f"/api/collections/{cid}/export/portable",
        params={"format": "markdown_vault", "document_ids": ids[0]},
    )
    assert r.status_code == 200
    assert "handbooks.vault.zip" in r.headers["content-disposition"]
    events = _audit("collection.portable_export")
    assert events and events[0]["detail"]["format"] == "markdown_vault"
    assert events[0]["detail"]["scoped"] is True

    bad = client.get(f"/api/collections/{cid}/export/portable", params={"format": "nope"})
    assert bad.status_code == 422
