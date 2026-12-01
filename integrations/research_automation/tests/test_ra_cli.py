"""The command line: what it prints, what it exits with, and what it never does (FIXTURE evidence)."""

from __future__ import annotations

import json
import logging

import pytest

from conftest import KEY, write_config
from test_ra_run import _put


@pytest.fixture()
def cli(monkeypatch, capsys):
    """Run the command line as a shell would: arguments in, exit code and both streams out."""
    from clio_research import cli as module

    monkeypatch.setenv("CLIO_RESEARCH_APP_KEY", KEY)

    def invoke(*arguments):
        code = module.main([str(a) for a in arguments])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    yield invoke
    # main() attaches a handler; leave the logger as other tests expect to find it.
    logger = logging.getLogger("clio_research")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)


def test_a_dry_run_changes_nothing_here_or_in_clio(tmp_path, clio, cli):
    _put(tmp_path, "policy.md")
    config = write_config(tmp_path, clio.base_url)
    code, out, _ = cli("run", "--config", config, "--dry-run")

    assert code == 0
    plan = json.loads(out)
    assert plan["dry_run"] is True
    assert plan["preflight"]["status"] == "ok"
    assert [s["source_id"] for s in plan["sources"]] == ["local:policy.md"]
    assert plan["sources"][0]["upload_name"].startswith("policy--")
    assert plan["would_upload"] == 1
    # Read-only requests only, and nothing written on this side either.
    assert {method for method, _ in clio.requests} == {"GET"}
    assert not (tmp_path / "state").exists()


def test_a_dry_run_works_with_no_key_and_says_what_it_skipped(tmp_path, clio, cli, monkeypatch):
    monkeypatch.delenv("CLIO_RESEARCH_APP_KEY")
    _put(tmp_path, "policy.md")
    code, out, _ = cli("run", "--config", write_config(tmp_path, clio.base_url), "--dry-run")

    assert code == 0
    plan = json.loads(out)
    assert plan["preflight"]["status"] == "skipped"
    assert "CLIO_RESEARCH_APP_KEY" in plan["preflight"]["message"]
    assert clio.requests == []


def test_a_run_reports_where_its_summary_is_and_exits_by_its_status(tmp_path, clio, cli):
    _put(tmp_path, "good.md")
    config = write_config(tmp_path, clio.base_url)
    code, out, _ = cli("run", "--config", config, "--json")
    assert code == 0
    said = json.loads(out)
    assert said["status"] == "succeeded"
    assert json.loads(open(said["summary"], encoding="utf-8").read())["run_id"] == said["run_id"]

    _put(tmp_path, "damaged.md", b"the fixture fails this one")
    clio.behaviour["damaged"] = "fail_file"
    code, out, _ = cli("run", "--config", config)
    assert code == 3
    assert "incomplete" in out


def test_bad_configuration_exits_2_and_names_each_problem(tmp_path, clio, cli):
    path = tmp_path / "bad.toml"
    path.write_text('[clio]\nbase_url = "ftp://x"\ncollection_id = ""\n[source]\nroot = "none"\n[state]\ndir = "s"\n',
                    encoding="utf-8")
    code, out, err = cli("run", "--config", path)
    assert code == 2 and out == ""
    assert "clio.base_url" in err and "clio.collection_id" in err and "source.root" in err
    assert clio.requests == []


def test_a_real_run_with_no_key_exits_2_before_any_request(tmp_path, clio, cli, monkeypatch):
    monkeypatch.delenv("CLIO_RESEARCH_APP_KEY")
    _put(tmp_path, "policy.md")
    code, _, err = cli("run", "--config", write_config(tmp_path, clio.base_url))
    assert code == 2 and "CLIO_RESEARCH_APP_KEY" in err
    assert clio.requests == [] and not (tmp_path / "state").exists()


def test_preflight_alone_only_reads(tmp_path, clio, cli):
    code, out, _ = cli("preflight", "--config", write_config(tmp_path, clio.base_url))
    assert code == 0
    assert json.loads(out)["app"] == "fixture-app"
    assert clio.requests == [("GET", "/me"), ("GET", "/collections")]

    clio.can_write = False
    code, _, err = cli("preflight", "--config", write_config(tmp_path, clio.base_url))
    assert code == 1 and "read-only" in err


def test_the_key_is_never_printed_even_if_something_tries_to_log_it(tmp_path, clio, cli, monkeypatch):
    from clio_research import stages

    real = stages.preflight

    def leaky(ctx, **options):
        logging.getLogger("clio_research").warning("connecting with %s", KEY)
        return real(ctx, **options)

    monkeypatch.setattr(stages, "STAGES", (("preflight", leaky),) + stages.STAGES[1:])
    _put(tmp_path, "policy.md")
    code, out, err = cli("run", "--config", write_config(tmp_path, clio.base_url), "--verbose")

    assert code == 0
    assert "connecting with [redacted]" in err
    assert KEY not in out and KEY not in err


def test_the_key_is_not_accepted_as_an_argument(tmp_path, clio, cli):
    with pytest.raises(SystemExit) as refused:
        cli("run", "--config", write_config(tmp_path, clio.base_url), "--key", KEY)
    assert refused.value.code == 2


def test_status_shows_what_the_ledger_holds_without_asking_clio(tmp_path, clio, cli, monkeypatch):
    _put(tmp_path, "good.md")
    _put(tmp_path, "stuck.md", b"its upload answer goes missing")
    clio.behaviour["stuck"] = "error500"
    config = write_config(tmp_path, clio.base_url)
    code, _, _ = cli("run", "--config", config)
    assert code == 4
    asked = len(clio.requests)

    monkeypatch.delenv("CLIO_RESEARCH_APP_KEY")           # reading the ledger needs no key
    code, out, _ = cli("status", "--config", config)

    assert code == 0 and len(clio.requests) == asked
    status = json.loads(out)
    assert status["runs"][0]["status"] == "needs_reconciliation"
    sources = {s["source_id"]: s for s in status["sources"]}
    assert sources["local:good.md"]["current_document_id"] and sources["local:good.md"]["unfinished"] is None
    stuck = sources["local:stuck.md"]
    assert stuck["current_document_id"] is None
    assert stuck["unfinished"]["state"] == "needs_reconciliation"
    assert stuck["unfinished"]["run_id"] == status["runs"][0]["run_id"]


def test_status_before_any_run_says_so_and_creates_nothing(tmp_path, clio, cli):
    code, out, _ = cli("status", "--config", write_config(tmp_path, clio.base_url))
    assert code == 0
    assert json.loads(out) == {"runs": [], "sources": []}
    assert not (tmp_path / "state").exists()


def test_resubmit_marks_one_source_to_be_sent_again(tmp_path, clio, cli):
    _put(tmp_path, "good.md")
    config = write_config(tmp_path, clio.base_url)
    cli("run", "--config", config)
    assert len(clio.uploads) == 1

    code, out, _ = cli("resubmit", "--config", config, "--source", "local:good.md")
    assert code == 0 and json.loads(out)["resubmit"] is True
    code, _, _ = cli("run", "--config", config)
    assert code == 0 and len(clio.uploads) == 2

    code, _, err = cli("resubmit", "--config", config, "--source", "local:never-seen.md")
    assert code == 1 and "never-seen.md" in err


def test_regenerate_is_a_flag_a_person_has_to_give(tmp_path, clio, cli):
    _put(tmp_path, "policy.md")
    more = ('[briefing]\nenabled = true\n[[briefing.questions]]\nid = "rail"\n'
            'text = "What is the rail fare limit?"\n')
    config = write_config(tmp_path, clio.base_url, more=more)

    assert cli("run", "--config", config)[0] == 0 and len(clio.ask_bodies) == 1
    code, out, _ = cli("run", "--config", config, "--json")
    assert code == 0 and json.loads(out)["status"] == "no_change" and len(clio.ask_bodies) == 1

    code, out, _ = cli("run", "--config", config, "--regenerate", "--json")
    assert code == 0 and json.loads(out)["status"] == "succeeded"
    assert len(clio.ask_bodies) == 2 and clio.ask_bodies[1]["use_cache"] is False
