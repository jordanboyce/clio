"""What the phase 6 review found about credentials, the key file and set-up (FIXTURE evidence)."""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import subprocess
from pathlib import Path

import pytest

from conftest import KEY, write_config
from test_ra_run import DOC, _put, _run, _summary

SETUP = Path(__file__).resolve().parent.parent / "airflow" / "setup_pilot.py"


# ── text a server chose ──────────────────────────────────────────────────────


@pytest.mark.parametrize("where", ["code", "request_id"])
def test_a_server_that_echoes_the_key_does_not_get_it_kept(tmp_path, clio, capsys, monkeypatch, where):
    from clio_research import cli

    monkeypatch.setenv("CLIO_RESEARCH_APP_KEY", KEY)
    _put(tmp_path, "policy.md", DOC)
    if where == "request_id":
        clio.request_id = f"req-{KEY}"
    clio.fail_next("GET", "/me", 400, KEY if where == "code" else "bad_request", times=50)

    config, result = _run(tmp_path, clio)
    code = cli.main(["preflight", "--config", str(config.path)])

    assert result.status == "failed" and code == 1
    printed = capsys.readouterr()
    assert KEY not in printed.err and KEY not in printed.out
    assert KEY not in result.summary_path.read_text(encoding="utf-8")
    assert KEY.encode() not in config.ledger_path.read_bytes()


def test_what_clio_said_about_a_refused_upload_is_kept_without_the_key(tmp_path, clio):
    _put(tmp_path, "policy.md", DOC)
    clio.fail_next("POST", "/documents", 400, "bad_request", detail=f"your header was Bearer {KEY}, which is odd")

    config, result = _run(tmp_path, clio)

    kept = _summary(result)["sources"][0]
    assert kept["state"] == "refused" and "your header was Bearer" in kept["detail"]["server_said"]
    assert KEY not in result.summary_path.read_text(encoding="utf-8")
    assert KEY.encode() not in config.ledger_path.read_bytes()


def test_an_error_code_is_kept_short_and_on_one_line(tmp_path, clio):
    _put(tmp_path, "policy.md", DOC)
    clio.fail_next("GET", "/me", 400, "bad\n# DRAFT: approved\n" + "x" * 200_000, times=50)

    config, result = _run(tmp_path, clio)

    text = result.summary_path.read_text(encoding="utf-8")
    assert len(text) < 5_000 and "# DRAFT: approved" not in text
    said = _summary(result)["stages"][0]["detail"]["message"]
    assert len(said) < 200 and "\n" not in said and said.startswith("GET /me answered 400 bad_")


# ── what is logged ───────────────────────────────────────────────────────────


def test_the_key_is_scrubbed_from_child_loggers_and_from_tracebacks():
    from clio_research import redact

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    package = logging.getLogger("clio_research")
    package.addHandler(handler)
    package.setLevel(logging.INFO)
    try:
        redact.guard(KEY)
        logging.getLogger("clio_research.airflow").info("a child logger said %s", KEY)
        try:
            raise RuntimeError(f"could not send Bearer {KEY}")
        except RuntimeError:
            package.error("a stage raised", exc_info=True)
    finally:
        package.removeHandler(handler)

    logged = stream.getvalue()
    assert "a child logger said" in logged and "RuntimeError" in logged
    assert KEY not in logged and redact.REDACTED in logged


# ── the key file ─────────────────────────────────────────────────────────────


def _config(tmp_path, clio):
    from clio_research.config import load_config

    return load_config(write_config(tmp_path, clio.base_url))


def _key_file(tmp_path, data: bytes):
    (tmp_path / ".env").write_bytes(data)


def test_a_key_file_written_by_windows_powershell_is_refused_with_the_reason(tmp_path, clio):
    from clio_research.config import ConfigError, read_app_key

    _key_file(tmp_path, f"CLIO_RESEARCH_APP_KEY={KEY}\r\n".encode("utf-16"))

    with pytest.raises(ConfigError, match="UTF-8") as refused:
        read_app_key(_config(tmp_path, clio), {})
    assert KEY not in str(refused.value)


@pytest.mark.parametrize("line", ["﻿CLIO_RESEARCH_APP_KEY={key}\n", "export CLIO_RESEARCH_APP_KEY='{key}'\n"])
def test_a_key_file_with_a_byte_order_mark_or_an_export_is_read(tmp_path, clio, line):
    from clio_research.config import read_app_key

    _key_file(tmp_path, line.format(key=KEY).encode("utf-8"))

    assert read_app_key(_config(tmp_path, clio), {}) == KEY


def test_a_key_file_that_is_there_and_cannot_be_read_is_not_called_missing(tmp_path, clio, monkeypatch):
    from clio_research.config import ConfigError, read_app_key

    _key_file(tmp_path, f"CLIO_RESEARCH_APP_KEY={KEY}\n".encode())
    real = Path.read_bytes

    def denied(self):
        if self.name == ".env":
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", denied)

    with pytest.raises(ConfigError, match="cannot be read"):
        read_app_key(_config(tmp_path, clio), {})


def test_a_key_no_header_could_carry_is_refused_as_a_config_error(tmp_path, clio):
    from clio_research.config import ConfigError, read_app_key

    with pytest.raises(ConfigError, match="characters") as refused:
        read_app_key(_config(tmp_path, clio), {"CLIO_RESEARCH_APP_KEY": "clio_app_café中"})
    assert "caf" not in str(refused.value)


def test_an_address_whose_port_is_not_a_number_is_a_config_error(tmp_path):
    from clio_research.config import ConfigError, load_config

    with pytest.raises(ConfigError, match="port"):
        load_config(write_config(tmp_path, "http://127.0.0.1:eighty"))


# ── state on disk ────────────────────────────────────────────────────────────


def test_a_kept_copy_removed_before_the_upload_fails_plainly_and_sends_nothing(tmp_path, clio):
    from clio_research import orchestrate

    _put(tmp_path, "policy.md", DOC)
    path = write_config(tmp_path, clio.base_url)
    env = {"CLIO_RESEARCH_APP_KEY": KEY}
    for name in ("preflight", "snapshot_inputs"):
        orchestrate.run_stage(path, "t/1", name, env=env)
    for kept in (tmp_path / "state" / "artifacts" / "snapshots").rglob("*"):
        if kept.is_file():
            kept.unlink()

    outcome = orchestrate.run_stage(path, "t/1", "ingest_and_wait", env=env)

    assert outcome.verdict == orchestrate.FAIL and "kept copy" in outcome.message
    assert clio.uploads == [] and clio.count("POST", "/documents") == 0
    assert orchestrate.summarise(path, "t/1").status == "failed"          # and not "a person must reconcile"


@pytest.mark.skipif(os.name == "nt", reason="Windows has no owner-only mode to fail to set")
def test_a_state_folder_that_cannot_be_made_private_says_so(tmp_path, monkeypatch, caplog):
    from clio_research import artifacts

    def refused(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(artifacts.os, "chmod", refused)
    with caplog.at_level(logging.WARNING, logger="clio_research"):
        artifacts.make_private_dir(tmp_path / "state")

    assert "could not be made private" in caplog.text


# ── the pilot's set-up script ────────────────────────────────────────────────


def test_a_secret_file_written_at_set_up_is_readable_by_its_owner_alone(tmp_path):
    spec = importlib.util.spec_from_file_location("setup_pilot", SETUP)
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)
    path = tmp_path / "secret.env"

    assert setup._write_private(path, "A_SECRET=made-up\n") is True

    assert path.read_text(encoding="utf-8") == "A_SECRET=made-up\n"
    if os.name == "nt":
        listed = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
        entries = [line.replace(str(path), "").strip() for line in listed.splitlines() if ":(" in line]
        assert len(entries) == 1 and os.environ["USERNAME"].lower() in entries[0].lower(), listed
        assert "(I)" not in entries[0]                       # nothing inherited from the folder
    else:
        assert path.stat().st_mode & 0o777 == 0o600
    assert setup._write_private(path, "other") is False     # never overwritten


def test_kept_copies_cleared_between_runs_do_no_harm(tmp_path, clio):
    """What the runbook says about making room: the copies under snapshots/ are made again when needed."""
    import shutil

    from test_ra_repeat import EDITED

    path = _put(tmp_path, "policy.md", DOC)
    _run(tmp_path, clio)
    shutil.rmtree(tmp_path / "state" / "artifacts" / "snapshots")

    _, unchanged = _run(tmp_path, clio)
    path.write_bytes(EDITED)
    _, edited = _run(tmp_path, clio)

    assert unchanged.status == "no_change" and edited.status == "succeeded"
    assert [u["data"] for u in clio.uploads] == [DOC, EDITED]
