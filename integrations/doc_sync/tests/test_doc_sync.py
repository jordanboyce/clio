"""End-to-end tests for integrations/doc_sync (folder, SharePoint, Confluence, revision detection)."""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
from pathlib import Path

from integrations.doc_sync.adapters import ConfluenceAdapter, FolderAdapter, SharePointAdapter
from integrations.doc_sync.clio_client import ClioV1Client
from integrations.doc_sync.revisions import detect_supersede_pairs, parse_revision
from integrations.doc_sync.sync import main as sync_main
from integrations.doc_sync.sync import run_sync


class _MockServer:
    """Tiny local HTTP mock server for Clio /api/v1, Microsoft Graph, and Confluence."""

    def __init__(self, handler_cls):
        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), handler_cls)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._httpd.shutdown()
        self._httpd.server_close()


def _make_clio_mock():
    uploaded = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            if self.path == "/api/v1/me":
                self._json(200, {"app": "qms-sync", "collections": ["quality"]})
            elif self.path.startswith("/api/v1/jobs/"):
                self._json(200, {"job_id": self.path.rsplit("/", 1)[-1], "status": "completed"})
            else:
                self._json(404, {"detail": "not found"})

        def do_POST(self):
            assert self.headers.get("Authorization") == "Bearer clio_app_test"
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            uploaded.append({"path": self.path, "body": body})
            self._json(202, {"job_id": f"job-{len(uploaded)}", "status": "queued"})

        def _json(self, code, data):
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler, uploaded


def test_revision_parser_and_supersede_chain_detection():
    assert parse_revision("QP-8.7 rev C.pdf").rev_label == "C"
    assert parse_revision("WI-2140_RevG.pdf").rev_label == "G"
    assert parse_revision("SOP-102-R3.docx").rev_label == "3"
    assert parse_revision("Policy_v1.10.md").rev_label == "1.10"
    assert parse_revision("notes.txt") is None

    pairs = detect_supersede_pairs([
        "QP-8.7 rev C.pdf",
        "QP-8.7 rev D.pdf",
        "WI-2140_RevF.pdf",
        "WI-2140_RevG.pdf",
        "Policy_v1.2.md",
        "Policy_v1.10.md",
        "NCR-log.csv",
    ])
    assert len(pairs) == 3
    by_family = {p["family"]: p for p in pairs}
    assert by_family["qp-8.7"]["older"] == "QP-8.7 rev C.pdf"
    assert by_family["qp-8.7"]["newer"] == "QP-8.7 rev D.pdf"
    assert by_family["wi-2140"]["older"] == "WI-2140_RevF.pdf"
    assert by_family["wi-2140"]["newer"] == "WI-2140_RevG.pdf"
    assert by_family["policy"]["older"] == "Policy_v1.2.md"
    assert by_family["policy"]["newer"] == "Policy_v1.10.md"


def test_folder_sync_idempotency_audit_log_and_revision_report(tmp_path):
    src = tmp_path / "qms_drop"
    src.mkdir()
    (src / "WI-2140_RevF.md").write_text("Torque 28 in-lb", encoding="utf-8")
    (src / "WI-2140_RevG.md").write_text("Torque 32 in-lb starting Lot 2611", encoding="utf-8")
    (src / "~$locked.docx").write_text("office lock file", encoding="utf-8")
    state_dir = tmp_path / "state"

    handler_cls, uploaded = _make_clio_mock()
    with _MockServer(handler_cls) as srv:
        client = ClioV1Client(srv.base_url, "clio_app_test")
        adapter = FolderAdapter(str(src))

        # Dry-run uploads nothing and writes no state
        dry = run_sync(adapter=adapter, client=client, collection_id="quality", state_dir=state_dir, dry_run=True)
        assert dry["discovered"] == 2
        assert dry["uploaded"] == 2
        assert len(uploaded) == 0
        assert not (state_dir / "state.json").exists()

        # First real run uploads both files and writes state + audit.jsonl
        first = run_sync(adapter=adapter, client=client, collection_id="quality", state_dir=state_dir, poll_seconds=0.01)
        assert first["uploaded"] == 2
        assert first["skipped"] == 0
        assert first["failed"] == 0
        assert len(uploaded) == 2
        assert len(first["supersede_candidates"]) == 1
        assert first["supersede_candidates"][0]["newer"] == "WI-2140_RevG.md"

        audit_lines = (state_dir / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(audit_lines) == 2
        assert json.loads(audit_lines[0])["sha256"]

        # Second run with no changes uploads nothing
        second = run_sync(adapter=adapter, client=client, collection_id="quality", state_dir=state_dir, poll_seconds=0.01)
        assert second["uploaded"] == 0
        assert second["skipped"] == 2
        assert len(uploaded) == 2

        # Editing one file triggers a single re-upload
        (src / "WI-2140_RevG.md").write_text("Torque 32 +/- 2 in-lb starting Lot 2611 (ECN-0419)", encoding="utf-8")
        third = run_sync(adapter=adapter, client=client, collection_id="quality", state_dir=state_dir, poll_seconds=0.01)
        assert third["uploaded"] == 1
        assert third["skipped"] == 1
        assert len(uploaded) == 3


def test_sharepoint_and_confluence_adapters_end_to_end(tmp_path):
    clio_handler, clio_uploads = _make_clio_mock()

    class GraphHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            if self.path.endswith("/children"):
                payload = {
                    "value": [
                        {
                            "id": "item-1",
                            "name": "QP-8.7 rev D.md",
                            "eTag": '"etag-v1"',
                            "file": {"mimeType": "text/markdown"},
                            "webUrl": "https://contoso.sharepoint.com/QP-8.7",
                        }
                    ]
                }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)
            elif self.path.endswith("/content"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"# QP-8.7 Rev D\nControl of Nonconforming Outputs.")
            else:
                self.send_response(404)
                self.end_headers()

    class ConfHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            payload = {
                "results": [
                    {
                        "id": "101",
                        "title": "MRB Disposition Runbook",
                        "version": {"number": 4, "when": "2026-12-01T10:00:00Z"},
                        "body": {"storage": {"value": "<h2>Scope</h2><p>Applies to <b>AS9100</b> lots.</p>"}},
                        "_links": {"webui": "/spaces/QMS/pages/101"},
                    }
                ]
            }
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

    with _MockServer(clio_handler) as clio_srv, _MockServer(GraphHandler) as graph_srv, _MockServer(ConfHandler) as conf_srv:
        client = ClioV1Client(clio_srv.base_url, "clio_app_test")

        sp = SharePointAdapter(drive_id="drv-1", access_token="tok", graph_base_url=graph_srv.base_url)
        sp_res = run_sync(adapter=sp, client=client, collection_id="quality", state_dir=tmp_path / "sp", poll_seconds=0.01)
        assert sp_res["uploaded"] == 1
        assert sp_res["failed"] == 0

        conf = ConfluenceAdapter(base_url=conf_srv.base_url, space_key="QMS", bearer_token="pat")
        conf_res = run_sync(adapter=conf, client=client, collection_id="quality", state_dir=tmp_path / "conf", poll_seconds=0.01)
        assert conf_res["uploaded"] == 1
        assert conf_res["failed"] == 0
        assert len(clio_uploads) == 2
        assert b"MRB Disposition Runbook" in clio_uploads[1]["body"]
        assert b"Applies to AS9100 lots." in clio_uploads[1]["body"]


def test_cli_dry_run_exits_zero(tmp_path, capsys):
    src = tmp_path / "docs"
    src.mkdir()
    (src / "ECN-0419_RevA.md").write_text("Rev A", encoding="utf-8")
    (src / "ECN-0419_RevB.md").write_text("Rev B", encoding="utf-8")
    rc = sync_main(["folder", str(src), "--collection", "quality", "--state-dir", str(tmp_path / "st"), "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "ECN-0419_RevA.md" in out and "ECN-0419_RevB.md" in out
