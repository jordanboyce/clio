"""One run, end to end, against the fixture server (FIXTURE evidence, not a real Clio)."""

from __future__ import annotations

import hashlib
import json

from conftest import KEY, SOURCE_MARKER, write_config

DOC = f"# Travel policy\n\nStaff may claim rail fares up to ninety euros per trip. {SOURCE_MARKER}\n".encode()


def _run(tmp_path, clio, **config_options):
    from clio_research import stages
    from clio_research.config import load_config

    config = load_config(write_config(tmp_path, clio.base_url, **config_options))
    return config, stages.run(config, KEY)


def _summary(result):
    return json.loads(result.summary_path.read_text(encoding="utf-8"))


def _put(tmp_path, name="policy.md", data=DOC):
    source = tmp_path / "sources"
    source.mkdir(exist_ok=True)
    path = source / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_one_source_goes_from_a_file_to_verified_searchable_evidence(tmp_path, clio):
    _put(tmp_path)
    config, result = _run(tmp_path, clio)

    assert result.status == "succeeded" and result.exit_code == 0
    summary = _summary(result)
    assert summary["status"] == "succeeded"
    assert summary["run_id"] == result.run_id
    assert summary["collection_id"] == "col-test"
    assert summary["counts"] == {"verified": 1}
    (source,) = summary["sources"]
    assert source["source_id"] == "local:policy.md"
    assert source["state"] == "verified"
    assert source["content_sha256"] == hashlib.sha256(DOC).hexdigest()
    # The id is read back from Clio's listing; here it also matches the prediction.
    assert source["document_id"] == hashlib.sha256(DOC).hexdigest()[:16]
    assert source["job_id"] == 1

    # What reached the server: one upload, under the stable name, holding the snapshot's bytes.
    assert clio.count("POST", "/documents") == 1
    (upload,) = clio.uploads
    assert upload["filename"] == source["upload_name"] and upload["data"] == DOC
    # Polled while pending, then read back and searched within that one document.
    assert clio.count("GET", "/jobs/1") >= 2
    (search,) = clio.search_bodies
    assert search["filters"] == {"document_ids": [source["document_id"]]}
    assert search["mode"] == "keyword"

    # The manifest and the summary are on disk, and the job id is in the ledger.
    run_dir = config.artifacts_dir / "runs" / result.run_id
    assert json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["snapshot_id"] == summary["snapshot_id"]
    assert (run_dir / "summary.md").read_text(encoding="utf-8").startswith("# Research automation run")
    assert [(stage["stage"], stage["status"]) for stage in summary["stages"]] == [
        ("preflight", "ok"), ("snapshot_inputs", "ok"), ("ingest_and_wait", "ok"), ("verify_retrieval", "ok"),
        ("draft_briefing", "skipped"),                    # the model is used only when it is switched on
    ]
