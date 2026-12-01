"""The things that must never happen (FIXTURE evidence).

A refused credential tried again, a credential following a redirect, an upload
repeated because its answer was lost, a search with nothing in scope, and a key
or a source's words turning up in a log or a report.
"""

from __future__ import annotations

import json
import logging
import ssl

import pytest

from conftest import KEY, SOURCE_MARKER, write_config
from test_ra_run import DOC, _put, _summary


def _run_with(tmp_path, clio, key=KEY, **config_options):
    from clio_research import stages
    from clio_research.config import load_config

    config = load_config(write_config(tmp_path, clio.base_url, **config_options))
    return config, stages.run(config, key)


def _stage(summary, name):
    return {s["stage"]: s for s in summary["stages"]}[name]


def test_a_refused_credential_is_tried_once_and_stops_the_run(tmp_path, clio):
    _put(tmp_path)
    _, result = _run_with(tmp_path, clio, key="clio_app_not-the-right-one")

    assert result.status == "failed" and result.exit_code == 1
    assert clio.requests == [("GET", "/me")]              # one request, no retry, nothing uploaded
    summary = _summary(result)
    preflight = _stage(summary, "preflight")
    assert preflight["status"] == "failed"
    assert "401 unauthenticated" in preflight["detail"]["message"]
    assert [s["stage"] for s in summary["stages"]] == ["preflight"]
    assert "not-the-right-one" not in json.dumps(summary)


def test_a_redirect_is_never_followed_so_the_key_reaches_no_other_host(tmp_path, clio):
    from ra_fixture_server import FixtureClio

    elsewhere = FixtureClio(key=KEY)
    elsewhere.start()
    try:
        clio.redirect_to = elsewhere.base_url
        _put(tmp_path)
        _, result = _run_with(tmp_path, clio)
    finally:
        elsewhere.stop()

    assert result.status == "failed"
    assert elsewhere.requests == []
    assert "redirect_refused" in _stage(_summary(result), "preflight")["detail"]["message"]


@pytest.mark.parametrize("how, why", [("drop", "response_lost"), ("error500", "unclear_answer")])
def test_an_upload_whose_answer_is_lost_or_unclear_is_not_sent_again(tmp_path, clio, how, why):
    _put(tmp_path, "a-first.md")
    _put(tmp_path, "b-second.md", b"a second source that must not be sent after an unclear answer")
    clio.behaviour["a-first"] = how
    _, result = _run_with(tmp_path, clio)

    assert result.status == "needs_reconciliation" and result.exit_code == 4
    assert clio.count("POST", "/documents") == 1
    sources = {s["source_id"]: s for s in _summary(result)["sources"]}
    first = sources["local:a-first.md"]
    assert first["state"] == "needs_reconciliation" and first["detail"]["why"] == why
    assert first["job_id"] is None
    assert sources["local:b-second.md"]["state"] == "snapshotted"


def test_a_search_that_escapes_its_one_document_fails_the_stage(tmp_path, clio):
    _put(tmp_path)
    # A document already in the collection that the fixture returns whatever the filter says.
    clio.seed("someone-elses.md", DOC + b" and more")
    clio.documents["someone-elses.md"]["ignores_filter"] = True
    _, result = _run_with(tmp_path, clio)

    assert result.status == "failed"
    summary = _summary(result)
    assert _stage(summary, "verify_retrieval")["status"] == "failed"
    assert summary["sources"][0]["state"] == "indexed"    # uploaded and listed, never called verified


def test_a_scoped_search_with_nothing_in_scope_is_refused_before_it_is_sent(clio):
    from clio_research.client import ClioClient

    client = ClioClient(clio.base_url, KEY)
    for nothing in ([], [""], ["  "]):
        with pytest.raises(ValueError, match="whole collection"):
            client.search("col-test", "rail fares", document_ids=nothing)
    assert clio.requests == []


def test_certificates_and_host_names_are_always_checked():
    from clio_research.client import ClioClient

    context = ClioClient("https://clio.example", KEY).ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


@pytest.mark.parametrize("change, said", [
    ({"can_write": False}, "read-only"),
    ({"collection_id": "another-collection"}, "not granted"),
    ({"contract_version": "2.0.0"}, "contract"),
])
def test_preflight_stops_before_anything_is_changed(tmp_path, clio, change, said):
    for name, value in change.items():
        setattr(clio, name, value)
    _put(tmp_path)
    _, result = _run_with(tmp_path, clio)

    assert result.status == "failed"
    assert said in _stage(_summary(result), "preflight")["detail"]["message"]
    assert clio.count("POST") == 0


def test_an_unreachable_clio_fails_the_run_without_a_traceback(tmp_path, clio):
    _put(tmp_path)
    clio.stop()
    _, result = _run_with(tmp_path, clio, limits="connect_timeout_seconds = 0.5")

    assert result.status == "failed"
    assert "could not connect" in _stage(_summary(result), "preflight")["detail"]["message"]


def test_the_key_and_the_sources_words_reach_no_log_ledger_or_report(tmp_path, clio, caplog):
    _put(tmp_path, "good.md")
    _put(tmp_path, "damaged.md", f"unreadable, says the fixture. {SOURCE_MARKER}".encode())
    _put(tmp_path, "lost.md", f"its answer goes missing. {SOURCE_MARKER}".encode())
    clio.behaviour["damaged"] = "fail_file"
    clio.behaviour["lost"] = "error500"
    with caplog.at_level(logging.DEBUG, logger="clio_research"):
        config, result = _run_with(tmp_path, clio)

    assert result.status == "needs_reconciliation"
    assert caplog.records, "the run logged nothing, so this test would prove nothing"
    for secret in (KEY, SOURCE_MARKER):
        assert secret not in caplog.text
        for path in config.state_dir.rglob("*"):
            # The snapshot folder is the sources themselves, kept on purpose.
            if path.is_file() and "snapshots" not in path.parts:
                assert secret.encode() not in path.read_bytes(), path


def test_a_stage_that_breaks_still_leaves_a_summary_and_a_failed_run(tmp_path, clio, monkeypatch):
    from clio_research import stages

    def broken(ctx):
        raise RuntimeError(f"unexpected, and carrying {SOURCE_MARKER}")

    monkeypatch.setattr(stages, "STAGES", stages.STAGES[:3] + (("verify_retrieval", broken),))
    _put(tmp_path)
    _, result = _run_with(tmp_path, clio)

    assert result.status == "failed" and result.exit_code == 1
    summary = _summary(result)
    stage = _stage(summary, "verify_retrieval")
    assert stage["status"] == "failed" and "RuntimeError" in stage["detail"]["message"]
    assert SOURCE_MARKER not in json.dumps(summary)       # an exception's own words are not trusted
    assert summary["sources"][0]["state"] == "indexed"
