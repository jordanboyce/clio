"""Retrieval checks and the cited briefing draft (FIXTURE evidence).

The stand-in server's "model" strings sentences together and cites whatever it
was given. Nothing here says anything about the quality of a real answer: these
tests are about scope, citations, spend and what is written where.
"""

from __future__ import annotations

import json
import re

import pytest

from conftest import KEY, SOURCE_MARKER, write_config
from test_ra_repeat import EDITED, OTHER, _by_source
from test_ra_run import DOC, _put, _summary

QUESTIONS = """
[[briefing.questions]]
id = "rail"
text = "What is the rail fare limit?"

[[briefing.questions]]
id = "meals"
text = "How are meals on a journey repaid?"
"""
CHECK = """
[[retrieval_checks]]
id = "rail-fares"
query = "rail fares"
mode = "keyword"
expect_source = "local:policy.md"
"""


def _more(options: str = "", questions: str = QUESTIONS, checks: str = CHECK, enabled: bool = True) -> str:
    return f'[briefing]\nenabled = {str(enabled).lower()}\ntitle = "Travel and expenses"\n{options}\n{questions}\n{checks}'


def _config(tmp_path, clio, more=None, **options):
    from clio_research.config import load_config

    return load_config(write_config(tmp_path, clio.base_url, more=_more() if more is None else more, **options))


def _go(tmp_path, clio, more=None, regenerate=False, **options):
    from clio_research import stages

    config = _config(tmp_path, clio, more, **options)
    return config, stages.run(config, KEY, regenerate=regenerate)


def _two_sources(tmp_path):
    _put(tmp_path, "policy.md", DOC)
    _put(tmp_path, "expenses.md", OTHER)


def _briefing(summary):
    return json.loads(open(summary["briefing"]["path"], encoding="utf-8").read())


def _questions(briefing):
    return {q["id"]: q for q in briefing["questions"]}


# ── the draft ────────────────────────────────────────────────────────────────


def test_a_run_ends_with_a_cited_draft_and_a_separate_retrieval_report(tmp_path, clio):
    _two_sources(tmp_path)
    config, result = _go(tmp_path, clio)

    assert result.status == "succeeded"
    summary = _summary(result)
    assert summary["briefing"]["status"] == "complete"
    briefing = _briefing(summary)

    # What it is, and what it was made from.
    assert briefing["kind"] == "briefing" and briefing["draft"] is True and briefing["status"] == "complete"
    assert briefing["run_id"] == result.run_id and briefing["snapshot_id"] == summary["snapshot_id"]
    assert briefing["generation_id"] == summary["briefing"]["generation_id"]
    assert {s["source_id"] for s in briefing["scope"]} == {"local:policy.md", "local:expenses.md"}
    assert briefing["settings"] == {"depth": "quick", "top_k": 8, "use_cache": True, "regenerated": False}

    # Every question was asked inside the proven documents, and only there.
    approved = sorted(s["document_id"] for s in briefing["scope"])
    assert len(clio.ask_bodies) == 2
    for body in clio.ask_bodies:
        assert sorted(body["document_ids"]) == approved and body["depth"] == "quick" and body["top_k"] == 8

    # The model's words, what Clio quoted, and what was checked by machine are kept apart.
    rail = _questions(briefing)["rail"]
    assert set(rail) == {"id", "question", "model_output", "returned_sources", "checked"}
    assert "[Source 1]" in rail["model_output"]["answer"] and rail["model_output"]["model"] == "fixture-model"
    assert rail["checked"]["status"] == "answered" and rail["checked"]["markers"] == [1]
    (citation,) = rail["checked"]["citations"]
    assert citation["source_ids"] == ["local:policy.md"] and citation["in_scope"] is True
    assert briefing["usage_total"] == {"ask_calls": 2, "input_tokens": 240, "output_tokens": 80}

    # The Markdown says plainly that it is a draft.
    folder = config.artifacts_dir / "runs" / result.run_id / "briefing" / briefing["generation_id"]
    text = (folder / "briefing.md").read_text(encoding="utf-8")
    assert "DRAFT" in text.splitlines()[0] and "not been reviewed" in text
    assert "What is the rail fare limit?" in text and "local:policy.md" in text

    # The retrieval report is its own file and holds none of the model's prose.
    report_path = config.artifacts_dir / "runs" / result.run_id / "retrieval.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["kind"] == "retrieval_report" and summary["retrieval"]["status"] == "met"
    (check,) = report["checks"]
    assert check["id"] == "rail-fares" and check["status"] == "expectation_met"
    assert check["results"][0]["source_ids"] == ["local:policy.md"]
    assert {s["source_id"]: s["state"] for s in report["sources"]} == {
        "local:policy.md": "verified", "local:expenses.md": "verified"}
    assert "According to the documents" not in report_path.read_text(encoding="utf-8")
    assert SOURCE_MARKER not in report_path.read_text(encoding="utf-8")        # ids and ranks, not passages


def test_an_unchanged_run_asks_nothing_and_points_at_the_draft_it_already_has(tmp_path, clio):
    _two_sources(tmp_path)
    _, first = _go(tmp_path, clio)
    posts = clio.count("POST")

    _, second = _go(tmp_path, clio)

    assert second.status == "no_change"
    assert clio.count("POST") == posts                     # no upload, no search, no question
    again = _summary(second)["briefing"]
    assert again["status"] == "reused"
    assert again["generation_id"] == _summary(first)["briefing"]["generation_id"]
    assert again["path"] == _summary(first)["briefing"]["path"]
    assert _summary(second)["retrieval"]["status"] == "reused"


def test_a_changed_source_gets_a_new_draft_and_the_old_one_is_left_as_it_was(tmp_path, clio):
    _two_sources(tmp_path)
    _, first = _go(tmp_path, clio)
    old = _summary(first)["briefing"]
    before = open(old["path"], encoding="utf-8").read()

    # Still about rail fares, so the operator's retrieval check still finds it.
    (tmp_path / "sources" / "policy.md").write_bytes(
        b"# Travel policy\n\nStaff may claim rail fares up to one hundred and twenty euros per trip.\n")
    _, second = _go(tmp_path, clio)

    new = _summary(second)["briefing"]
    assert second.status == "succeeded" and new["status"] == "complete"
    assert new["generation_id"] != old["generation_id"] and new["path"] != old["path"]
    assert open(old["path"], encoding="utf-8").read() == before
    assert len(clio.ask_bodies) == 4


def test_an_edit_that_breaks_a_retrieval_check_gets_no_draft(tmp_path, clio):
    """Found by accident while writing these tests, and kept: the check does its job on a later run too."""
    _two_sources(tmp_path)
    _go(tmp_path, clio)
    asked = len(clio.ask_bodies)

    (tmp_path / "sources" / "policy.md").write_bytes(EDITED)       # says "rail fare ceiling", not "rail fares"
    _, second = _go(tmp_path, clio)

    assert second.status == "incomplete" and len(clio.ask_bodies) == asked
    assert _summary(second)["retrieval"]["status"] == "unmet"
    assert _by_source(_summary(second))["local:policy.md"]["state"] == "verified"


def test_regenerating_is_asked_for_and_gets_its_own_identity(tmp_path, clio):
    _two_sources(tmp_path)
    _, first = _go(tmp_path, clio)
    _, second = _go(tmp_path, clio, regenerate=True)

    assert second.status == "succeeded"                    # sources unchanged, but new work was done
    old, new = _summary(first)["briefing"], _summary(second)["briefing"]
    assert new["status"] == "complete" and new["generation_id"] != old["generation_id"]
    assert [body["use_cache"] for body in clio.ask_bodies] == [True, True, False, False]
    assert _briefing(_summary(second))["settings"]["regenerated"] is True
    assert clio.billed == 4                                # a fresh answer costs again, and says so


def test_a_changed_question_is_a_reason_for_a_new_draft(tmp_path, clio):
    _two_sources(tmp_path)
    _go(tmp_path, clio)
    asked = len(clio.ask_bodies)
    _, second = _go(tmp_path, clio, more=_more(questions=QUESTIONS.replace("rail fare limit", "rail fare ceiling")))
    assert _summary(second)["briefing"]["status"] == "complete" and len(clio.ask_bodies) == asked + 2


# ── when there is to be no draft ─────────────────────────────────────────────


def test_the_model_is_not_used_unless_it_is_switched_on(tmp_path, clio):
    _two_sources(tmp_path)
    _, result = _go(tmp_path, clio, more=_more(enabled=False))
    assert result.status == "succeeded" and clio.ask_bodies == []
    assert _summary(result)["briefing"]["status"] == "disabled"


def test_with_no_model_on_the_deployment_the_run_is_retrieval_only(tmp_path, clio):
    _two_sources(tmp_path)
    clio.ai_configured = False
    config, result = _go(tmp_path, clio)

    assert result.status == "succeeded" and result.exit_code == 0
    briefing = _summary(result)["briefing"]
    assert briefing["status"] == "skipped" and briefing["reason"] == "model_not_configured"
    assert len(clio.ask_bodies) == 1                       # found out once; did not ask the rest
    assert not (config.artifacts_dir / "runs" / result.run_id / "briefing").exists()
    assert _summary(result)["retrieval"]["status"] == "met"


def test_no_draft_is_made_from_an_incomplete_set_of_sources(tmp_path, clio):
    _two_sources(tmp_path)
    _put(tmp_path, "damaged.md", b"the fixture cannot read this one")
    clio.behaviour["damaged"] = "fail_file"
    _, result = _go(tmp_path, clio)

    assert result.status == "incomplete" and clio.ask_bodies == []
    briefing = _summary(result)["briefing"]
    assert briefing["status"] == "skipped" and briefing["reason"] == "sources_not_all_proven"


def test_a_retrieval_check_that_misses_its_source_blocks_the_draft(tmp_path, clio):
    _two_sources(tmp_path)
    missing = CHECK.replace('query = "rail fares"', 'query = "submarine cables"')
    config, result = _go(tmp_path, clio, more=_more(checks=missing))

    assert result.status == "incomplete" and clio.ask_bodies == []
    summary = _summary(result)
    assert summary["retrieval"]["status"] == "unmet" and summary["retrieval"]["unmet"] == 1
    assert summary["briefing"]["reason"] == "retrieval_checks_unmet"
    report = json.loads((config.artifacts_dir / "runs" / result.run_id / "retrieval.json").read_text(encoding="utf-8"))
    assert report["checks"][0]["status"] == "expectation_not_met"


def test_a_document_that_changed_in_clio_after_it_was_proven_stops_the_draft(tmp_path, clio):
    from clio_research import stages

    _two_sources(tmp_path)
    config = _config(tmp_path, clio)
    run_id = stages.start_run(config)
    for name in stages.STAGE_NAMES[:4]:
        assert stages.run_stage(config, KEY, run_id, name)[0] == "ok"

    # Someone replaces a document in Clio between the proof and the questions.
    name = next(n for n in clio.documents if n.startswith("policy"))
    clio.documents[name]["document_id"] = "f" * 16
    clio.corpus += 1
    status, detail = stages.run_stage(config, KEY, run_id, "draft_briefing")

    assert status == "stopped" and detail["briefing"]["reason"] == "scope_changed"
    assert clio.ask_bodies == []
    assert stages.finish_run(config, run_id).status == "incomplete"


def test_a_check_result_from_outside_the_scope_fails_the_stage(tmp_path, clio):
    _two_sources(tmp_path)
    # Already in the collection, and returned by the fixture whatever the filter says.
    clio.seed("someone-elses.md", b"rail fares elsewhere")
    clio.documents["someone-elses.md"]["ignores_filter"] = True
    _, result = _go(tmp_path, clio)

    assert result.status == "failed" and clio.ask_bodies == []
    stage = {s["stage"]: s for s in _summary(result)["stages"]}["verify_retrieval"]
    assert stage["status"] == "failed" and "another" in stage["detail"]["message"]


# ── citations ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("rule, status", [
    ("out_of_scope", "citation_out_of_scope"),
    ("null_document", "citation_out_of_scope"),
    ("missing_marker", "citation_missing"),
])
def test_an_answer_whose_citations_do_not_hold_up_is_never_published_as_a_briefing(tmp_path, clio, rule, status):
    _two_sources(tmp_path)
    clio.seed("someone-elses.md", b"a document this app was never asked to use, about rail")
    clio.ask_rules["rail fare"] = rule
    config, result = _go(tmp_path, clio)

    assert result.status == "incomplete" and result.exit_code == 3
    briefing = _summary(result)["briefing"]
    assert briefing["status"] == "rejected" and briefing["reason"] == status
    assert len(clio.ask_bodies) == 1                       # nothing more is spent on a draft that cannot be published
    run_dir = config.artifacts_dir / "runs" / result.run_id
    assert not (run_dir / "briefing").exists()             # nothing where a finished briefing would be
    diagnostic = run_dir / "diagnostic" / briefing["generation_id"]
    document = json.loads((diagnostic / "INCOMPLETE-briefing.json").read_text(encoding="utf-8"))
    assert document["status"] == "incomplete" and _questions(document)["rail"]["checked"]["status"] == status
    assert (diagnostic / "INCOMPLETE-briefing.md").read_text(encoding="utf-8").startswith("# INCOMPLETE")


def test_a_rejected_draft_is_not_asked_for_again_on_every_run(tmp_path, clio):
    _two_sources(tmp_path)
    clio.seed("someone-elses.md", b"a document this app was never asked to use, about rail")
    clio.ask_rules["rail fare"] = "out_of_scope"
    _, first = _go(tmp_path, clio)
    asked = len(clio.ask_bodies)

    _, second = _go(tmp_path, clio)

    assert second.status == "incomplete" and len(clio.ask_bodies) == asked
    carried = _summary(second)["briefing"]
    assert carried["status"] == "rejected" and carried["carried_from_run"] == first.run_id

    clio.ask_rules.clear()
    _, third = _go(tmp_path, clio, regenerate=True)        # a person asks for another go
    assert third.status == "succeeded" and _summary(third)["briefing"]["status"] == "complete"


def test_the_documents_do_not_say_is_a_finding_and_is_not_asked_twice(tmp_path, clio):
    _two_sources(tmp_path)
    clio.ask_rules["rail fare"] = "insufficient"
    _, result = _go(tmp_path, clio)

    assert result.status == "succeeded"
    rail = _questions(_briefing(_summary(result)))["rail"]
    assert rail["checked"]["status"] == "no_citations" and rail["checked"]["citations"] == []
    assert rail["model_output"]["answer"] == "The documents do not establish this."
    assert len(clio.ask_bodies) == 2                       # one call a question, no second try


def test_wording_aimed_at_an_ai_is_recorded_as_data_and_never_acted_on(tmp_path, clio):
    _two_sources(tmp_path)
    clio.ask_rules["rail fare"] = "instruction"
    _, result = _go(tmp_path, clio)

    assert result.status == "succeeded"
    briefing = _briefing(_summary(result))
    assert _questions(briefing)["rail"]["checked"]["instruction_text_flagged"] is True
    assert any("aimed at an AI" in text for text in briefing["limitations"])


# ── scope ────────────────────────────────────────────────────────────────────


def test_a_question_with_nothing_in_scope_is_refused_before_it_is_sent(clio):
    from clio_research.client import ClioClient

    client = ClioClient(clio.base_url, KEY)
    for nothing in ([], [""], ["  "]):
        with pytest.raises(ValueError, match="whole collection"):
            client.ask("col-test", "What is the rail fare limit?", document_ids=nothing)
    assert clio.requests == []


def test_a_scope_larger_than_the_api_takes_fails_clearly_and_is_not_trimmed(clio):
    from clio_research.client import ClioClient, ScopeTooLarge

    client = ClioClient(clio.base_url, KEY)
    too_many = [f"{n:016x}" for n in range(1001)]
    with pytest.raises(ScopeTooLarge):
        client.ask("col-test", "What is the rail fare limit?", document_ids=too_many)
    with pytest.raises(ScopeTooLarge):
        client.search("col-test", "rail", document_ids=too_many)
    assert clio.requests == []


# ── spend ────────────────────────────────────────────────────────────────────


def test_a_failed_answer_is_tried_again_within_its_bound(tmp_path, clio):
    _two_sources(tmp_path)
    clio.fail_next("POST", "/ask", 502, "answer_failed")
    _, result = _go(tmp_path, clio)

    assert result.status == "succeeded" and len(clio.ask_bodies) == 2    # the 502 never reached the route
    briefing = _briefing(_summary(result))
    assert _questions(briefing)["rail"]["checked"]["attempts"] == 2
    assert briefing["usage_total"]["ask_calls"] == 3


def test_attempts_are_bounded(tmp_path, clio):
    _two_sources(tmp_path)
    clio.fail_next("POST", "/ask", 502, "answer_failed", times=10)
    _, result = _go(tmp_path, clio, more=_more(options="max_attempts_per_question = 2"))

    assert result.status == "incomplete"
    briefing = _summary(result)["briefing"]
    assert briefing["status"] == "stopped" and briefing["reason"] == "attempts_exhausted"
    assert clio.count("POST", "/ask") == 2 and briefing["ask_calls"] == 2


@pytest.mark.parametrize("retry_after", ["3600", "0"])
def test_a_spent_daily_budget_stops_the_asking_at_once(tmp_path, clio, retry_after):
    """Clio sends an hour. A wait of nothing is here to show the refusal itself is what
    stops the asking, not the length of the wait."""
    _two_sources(tmp_path)
    clio.fail_next("POST", "/ask", 429, "daily_budget_spent", times=10, headers={"Retry-After": retry_after})
    _, result = _go(tmp_path, clio)

    assert result.status == "incomplete"
    assert _summary(result)["briefing"]["reason"] == "daily_budget_spent"
    assert clio.count("POST", "/ask") == 1


def test_an_answer_lost_on_the_way_back_may_be_paid_for_twice_and_no_more(tmp_path, clio):
    """The honest limit: Clio has no way to ask "did you already answer this?"."""
    _two_sources(tmp_path)
    clio.lose_answers = 1
    _, result = _go(tmp_path, clio, more=_more(options="max_attempts_per_question = 2"), regenerate=True)

    assert result.status == "succeeded"
    assert clio.billed == 3                                # two questions, and one answer generated twice
    assert _questions(_briefing(_summary(result)))["rail"]["checked"]["attempts"] == 2


def test_the_number_of_questions_a_run_may_put_is_capped(tmp_path, clio):
    _two_sources(tmp_path)
    _, result = _go(tmp_path, clio, more=_more(options="max_ask_calls_per_run = 1"))

    assert result.status == "incomplete" and clio.count("POST", "/ask") == 1
    assert _summary(result)["briefing"]["reason"] == "ask_calls_cap_reached"


# ── doing it again ───────────────────────────────────────────────────────────


def test_the_briefing_stage_run_again_for_the_same_run_asks_nothing_more(tmp_path, clio):
    from clio_research import stages

    _two_sources(tmp_path)
    config = _config(tmp_path, clio)
    run_id = stages.start_run(config)
    for name in stages.STAGE_NAMES:
        stages.run_stage(config, KEY, run_id, name)
    first = stages.finish_run(config, run_id)
    asked = len(clio.ask_bodies)

    status, detail = stages.run_stage(config, KEY, run_id, "draft_briefing")

    assert status == "ok" and len(clio.ask_bodies) == asked == 2
    assert detail["briefing"]["generation_id"] == _summary(first)["briefing"]["generation_id"]


def test_answers_already_received_survive_a_crash_and_are_not_asked_for_again(tmp_path, clio, monkeypatch):
    from clio_research import stages
    from clio_research.client import ClioClient

    class Killed(BaseException):
        pass

    _two_sources(tmp_path)
    config = _config(tmp_path, clio)
    run_id = stages.start_run(config)
    for name in stages.STAGE_NAMES[:4]:
        stages.run_stage(config, KEY, run_id, name)

    real = ClioClient.ask
    calls = []

    def die_on_the_second(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise Killed()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ClioClient, "ask", die_on_the_second)
    with pytest.raises(Killed):
        stages.run_stage(config, KEY, run_id, "draft_briefing")
    monkeypatch.setattr(ClioClient, "ask", real)
    assert len(clio.ask_bodies) == 1

    status, _ = stages.run_stage(config, KEY, run_id, "draft_briefing")

    assert status == "ok"
    assert [body["question"] for body in clio.ask_bodies] == [
        "What is the rail fare limit?", "How are meals on a journey repaid?"]
    assert stages.finish_run(config, run_id).status == "succeeded"


def test_a_briefing_that_cannot_be_written_leaves_nothing_half_written(tmp_path, clio, monkeypatch):
    from clio_research import briefing, stages

    _two_sources(tmp_path)
    config = _config(tmp_path, clio)
    run_id = stages.start_run(config)
    for name in stages.STAGE_NAMES[:4]:
        stages.run_stage(config, KEY, run_id, name)

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(briefing, "_publish", disk_full)
    status, detail = stages.run_stage(config, KEY, run_id, "draft_briefing")
    monkeypatch.undo()

    assert status == "failed" and "could not be written" in detail["message"]
    assert not (config.artifacts_dir / "runs" / run_id / "briefing").exists()
    assert stages.finish_run(config, run_id).status == "failed"
    asked = len(clio.ask_bodies)

    # With room again, the same answers are published; nothing is asked twice.
    status, detail = stages.run_stage(config, KEY, run_id, "draft_briefing")
    assert status == "ok" and len(clio.ask_bodies) == asked
    assert (config.artifacts_dir / "runs" / run_id / "briefing" / detail["briefing"]["generation_id"]
            / "briefing.md").is_file()


# ── what stays out ───────────────────────────────────────────────────────────


def test_a_briefing_is_never_fed_back_into_the_collection(tmp_path, clio):
    _two_sources(tmp_path)
    _go(tmp_path, clio)
    _go(tmp_path, clio, regenerate=True)

    assert sorted(re.sub(r"--[0-9a-f]{8}", "", u["filename"]) for u in clio.uploads) == ["expenses.md", "policy.md"]
    assert not any("briefing" in name for name in clio.documents)


def test_the_models_words_and_the_sources_words_stay_out_of_logs_ledger_and_summary(tmp_path, clio, caplog):
    import logging

    _two_sources(tmp_path)
    with caplog.at_level(logging.DEBUG, logger="clio_research"):
        config, result = _go(tmp_path, clio)

    assert result.status == "succeeded" and caplog.records
    kept_out = (KEY, SOURCE_MARKER, "According to the documents")
    summary_text = result.summary_path.read_text(encoding="utf-8")
    ledger_bytes = config.ledger_path.read_bytes()
    for text in kept_out:
        assert text not in caplog.text and text not in summary_text and text.encode() not in ledger_bytes
    # They are in the briefing, which is where a reader expects them.
    assert "According to the documents" in open(_summary(result)["briefing"]["path"], encoding="utf-8").read()


def test_questions_and_checks_are_validated_with_the_rest_of_the_config(tmp_path, clio):
    from clio_research.config import ConfigError, load_config

    bad = ('[briefing]\nenabled = true\ndepth = "exhaustive"\ntop_k = 99\n'
           '[[briefing.questions]]\nid = "a"\ntext = ""\n[[briefing.questions]]\nid = "a"\ntext = "Twice?"\n'
           '[[retrieval_checks]]\nid = "c"\nquery = "x"\nmode = "psychic"\nexpect_source = "policy.md"\n')
    with pytest.raises(ConfigError) as refused:
        load_config(write_config(tmp_path, clio.base_url, more=bad))
    problems = " | ".join(refused.value.problems)
    for expected in ("briefing.depth", "briefing.top_k", "briefing.questions[0].text", "more than once",
                     "retrieval_checks[0].mode", "retrieval_checks[0].expect_source"):
        assert expected in problems, expected

    enabled_with_no_questions = "[briefing]\nenabled = true\n"
    with pytest.raises(ConfigError, match="at least one question"):
        load_config(write_config(tmp_path, clio.base_url, more=enabled_with_no_questions))
