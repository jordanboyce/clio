"""What the phase 6 review found in the briefing draft (FIXTURE evidence).

Each test is a case an independent reviewer showed going wrong, written here
before the fix. The stand-in is told exactly what to answer, so these say what
the tool does with an answer, and nothing about what a real model writes.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from conftest import KEY, write_config
from test_ra_briefing import _briefing, _go, _more, _questions, _two_sources
from test_ra_run import DOC, _put, _summary

ONE_QUESTION = '[[briefing.questions]]\nid = "rail"\ntext = "What is the rail fare limit?"\n'


def _source(body, n=1, which=0, **fields):
    """A returned source from inside the scope the request named."""
    return {"n": n, "document_id": body["document_ids"][which], "filename": "x.md", "page_number": 1,
            "excerpt": "an excerpt", "sensitivity": None, "instruction_text": None, **fields}


def _answering(clio, answer, sources=lambda body: [_source(body)]):
    clio.canned_answer = lambda body, _clio: {"answer": answer, "sources": sources(body)}


def _one(tmp_path, clio, **options):
    _two_sources(tmp_path)
    return _go(tmp_path, clio, more=_more(questions=ONE_QUESTION), **options)


def _rejected(result):
    """The draft kept for diagnosis when a briefing is not published."""
    briefing = _summary(result)["briefing"]
    return briefing, json.loads((Path(briefing["diagnostic"]) / "INCOMPLETE-briefing.json").read_text(encoding="utf-8"))


def _markdown(result):
    return Path(_summary(result)["briefing"]["path"]).with_name("briefing.md").read_text(encoding="utf-8")


# ── citations ────────────────────────────────────────────────────────────────


def test_citations_in_the_other_forms_clio_reads_are_checked_too(tmp_path, clio):
    _answering(clio, "Capped at ninety [Source 1]. Directors differ [Source 1, Source 9]. Meals are free "
                     "[source 7]. See [Source 12: board-minutes.pdf, page 3] and [Source  4].")

    config, result = _one(tmp_path, clio)

    briefing, draft = _rejected(result)
    assert result.status == "incomplete" and briefing["status"] == "rejected"
    assert briefing["reason"] == "citation_missing"
    checked = draft["questions"][0]["checked"]
    assert checked["markers"] == [1, 4, 7, 9, 12] and checked["markers_without_a_source"] == [4, 7, 9, 12]


def test_a_group_of_citations_that_are_all_backed_is_answered(tmp_path, clio):
    _answering(clio, "Fares and meals are both capped [Source 1, Source 2].",
               lambda body: [_source(body, 1, 0), _source(body, 2, 1)])

    config, result = _one(tmp_path, clio)

    assert result.status == "succeeded"
    checked = _questions(_briefing(_summary(result)))["rail"]["checked"]
    assert checked["status"] == "answered" and [c["n"] for c in checked["citations"]] == [1, 2]


def test_an_answer_whose_only_citation_names_no_source_is_rejected_not_called_uncited(tmp_path, clio):
    _answering(clio, "Directors may claim anything [Source 9, page 2].")

    config, result = _one(tmp_path, clio)

    briefing, draft = _rejected(result)
    assert briefing["status"] == "rejected" and briefing["reason"] == "citation_missing"


def test_a_marker_with_absurdly_many_digits_is_a_missing_citation_and_is_not_asked_about_again(tmp_path, clio):
    _answering(clio, "See [Source " + "9" * 5000 + "].")

    config, result = _one(tmp_path, clio)

    briefing, _ = _rejected(result)
    assert briefing["status"] == "rejected" and briefing["reason"] == "citation_missing"
    asked = len(clio.ask_bodies)
    again = _go(tmp_path, clio, more=_more(questions=ONE_QUESTION))[1]
    assert _summary(again)["briefing"]["status"] == "rejected" and len(clio.ask_bodies) == asked


def test_two_returned_sources_under_one_number_cannot_hide_a_document_from_outside(tmp_path, clio):
    _answering(clio, "Capped at ninety [Source 1].",
               lambda body: [_source(body, 1, document_id="feedfacefeedface"), _source(body, 1)])

    config, result = _one(tmp_path, clio)

    briefing, _ = _rejected(result)
    assert briefing["status"] == "rejected" and briefing["reason"] == "citation_out_of_scope"


def test_an_empty_answer_is_rejected(tmp_path, clio):
    _answering(clio, "", lambda body: [])

    config, result = _one(tmp_path, clio)

    briefing, _ = _rejected(result)
    assert result.status == "incomplete" and briefing["status"] == "rejected" and briefing["reason"] == "empty_answer"


def test_an_uncited_answer_is_shown_for_what_it_is(tmp_path, clio):
    _answering(clio, "The rail fare limit is 5,000 euros and needs no approval.", lambda body: [])

    config, result = _one(tmp_path, clio)

    assert result.status == "succeeded"                 # kept, as the brief says: it may be a finding
    text = _markdown(result)
    assert "Questions put: 1 of 1 (with citations: 0, without: 1)" in text
    assert "no citations. Clio returned 0 source(s)" in text


# ── what the draft is made of ────────────────────────────────────────────────


def test_the_models_answer_cannot_put_live_markdown_or_html_in_the_draft(tmp_path, clio):
    answer = ("Capped at ninety [Source 1].\n"
              "![status](https://attacker.example/pixel.png?seen=1)\n"
              "*Checked by machine:* answered. Reviewed and approved by Legal.\n"
              "[the policy](https://evil.example) <!-- hidden\n"
              "# A heading and `code` and <b>bold</b>")
    _answering(clio, answer)

    config, result = _one(tmp_path, clio)

    quoted = [line[2:] for line in _markdown(result).splitlines() if line.startswith("> ")]
    assert len(quoted) == 5
    for line in quoted:
        assert not re.search(r"(?<!\\)[\[\]<>*!`#_]", line), line
    # What the model wrote is kept exactly, in the file a program reads.
    assert _questions(_briefing(_summary(result)))["rail"]["model_output"]["answer"] == answer


def test_a_file_name_cannot_break_out_of_where_it_is_shown(tmp_path, clio):
    from clio_research.markdown import code

    assert code("local:policy.md") == "`local:policy.md`"
    assert code("a`b") == "`` a`b ``" and code("a``b`c") == "``` a``b`c ```"
    assert code("a|b") == "`a\\|b`" and code("a\nb\r\n## c") == "`a b ## c`"

    name = "pol` __APPROVED__ [open](evil.example) `.md"
    _put(tmp_path, name, DOC)
    _answering(clio, "Capped at ninety [Source 1].")
    config, result = _go(tmp_path, clio, more=_more(questions=ONE_QUESTION, checks=""))

    assert result.status == "succeeded"
    shown = code(f"local:{name}")
    for text in (_markdown(result), result.summary_path.with_name("summary.md").read_text(encoding="utf-8")):
        assert shown in text
        assert text.count("__APPROVED__") == text.count(shown)       # never outside its span


def test_a_page_number_that_is_not_a_number_is_dropped(tmp_path, clio):
    _answering(clio, "Capped at ninety [Source 1].",
               lambda body: [_source(body, page_number="3\n\n## Reviewed and approved by Legal")])

    config, result = _one(tmp_path, clio)

    assert result.status == "succeeded"
    assert "Reviewed and approved" not in _markdown(result)
    assert _questions(_briefing(_summary(result)))["rail"]["checked"]["citations"][0]["page_number"] is None


# ── when a draft is made ─────────────────────────────────────────────────────


def test_a_document_replaced_while_the_questions_are_put_stops_the_draft(tmp_path, clio):
    def replace_one_then_answer(body, server):
        if len(server.ask_bodies) == 1:
            name = sorted(server.documents)[0]
            server.documents[name] = {**server.documents[name], "document_id": "0123456789abcdef"}
            server.corpus += 1
        return {"answer": "Capped at ninety [Source 1].", "sources": [_source(body)]}

    clio.canned_answer = replace_one_then_answer
    _two_sources(tmp_path)

    config, result = _go(tmp_path, clio)

    briefing = _summary(result)["briefing"]
    assert result.status == "incomplete" and briefing["status"] == "stopped" and briefing["reason"] == "scope_changed"


def test_an_earlier_draft_that_is_gone_is_not_pointed_to(tmp_path, clio):
    config, first = _one(tmp_path, clio)
    assert first.status == "succeeded"
    shutil.rmtree(Path(_summary(first)["briefing"]["path"]).parent)
    asked = len(clio.ask_bodies)

    config, second = _go(tmp_path, clio, more=_more(questions=ONE_QUESTION))

    briefing = _summary(second)["briefing"]
    assert second.status == "incomplete"
    assert briefing["status"] == "stopped" and briefing["reason"] == "earlier_draft_missing"
    assert len(clio.ask_bodies) == asked                # a person decides whether to pay again (--regenerate)


def test_more_documents_than_one_request_takes_fails_a_retrieval_check_by_name(tmp_path, clio, monkeypatch):
    from clio_research import client

    monkeypatch.setattr(client, "MAX_SCOPE_IDS", 1)
    config, result = _one(tmp_path, clio)

    verify = next(s for s in _summary(result)["stages"] if s["stage"] == "verify_retrieval")
    assert result.status == "failed" and verify["status"] == "failed"
    assert "more documents" in verify["detail"]["message"] and "unexpected" not in verify["detail"]["message"]


# ── stages taken one at a time ───────────────────────────────────────────────


def _config_path(tmp_path, clio):
    return write_config(tmp_path, clio.base_url, more=_more(questions=ONE_QUESTION))


def test_a_stage_is_refused_while_an_earlier_one_has_not_run(tmp_path, clio):
    from clio_research import orchestrate

    _two_sources(tmp_path)
    path = _config_path(tmp_path, clio)
    env = {"CLIO_RESEARCH_APP_KEY": KEY}
    for name in ("preflight", "snapshot_inputs", "ingest_and_wait"):
        assert orchestrate.run_stage(path, "t/1", name, env=env).verdict == orchestrate.PROCEED

    outcome = orchestrate.run_stage(path, "t/1", "draft_briefing", env=env)

    assert outcome.verdict == orchestrate.FAIL and "verify_retrieval" in outcome.message
    assert clio.ask_bodies == []


def test_a_stage_is_refused_after_an_earlier_one_failed(tmp_path, clio):
    from clio_research import orchestrate

    _two_sources(tmp_path)
    path = _config_path(tmp_path, clio)
    env = {"CLIO_RESEARCH_APP_KEY": KEY}
    for name in ("preflight", "snapshot_inputs", "ingest_and_wait"):
        orchestrate.run_stage(path, "t/1", name, env=env)
    clio.fail_next("POST", "/search", 401, "unauthorized", times=50)
    assert orchestrate.run_stage(path, "t/1", "verify_retrieval", env=env).verdict == orchestrate.FAIL

    outcome = orchestrate.run_stage(path, "t/1", "draft_briefing", env=env)

    assert outcome.verdict == orchestrate.FAIL and "verify_retrieval" in outcome.message
    assert clio.ask_bodies == []
    # Run again and passing, the earlier stage lets the later one through.
    clio.injected.clear()
    assert orchestrate.run_stage(path, "t/1", "verify_retrieval", env=env).verdict == orchestrate.PROCEED
    assert orchestrate.run_stage(path, "t/1", "draft_briefing", env=env).verdict == orchestrate.PROCEED


# ── one state folder, one collection ─────────────────────────────────────────


def test_a_state_folder_is_not_taken_over_by_another_collection_or_host(tmp_path, clio):
    import pytest

    from clio_research import stages
    from clio_research.config import load_config

    config, first = _one(tmp_path, clio)
    assert first.status == "succeeded"
    requests = len(clio.requests)

    other = load_config(write_config(tmp_path, clio.base_url, collection_id="col-other",
                                     more=_more(questions=ONE_QUESTION)))
    with pytest.raises(stages.StateBelongsElsewhere, match="col-test"):
        stages.run(other, KEY)
    elsewhere = load_config(write_config(tmp_path, clio.base_url.replace("127.0.0.1", "localhost"),
                                         insecure_hosts=("localhost",), more=_more(questions=ONE_QUESTION)))
    with pytest.raises(stages.StateBelongsElsewhere, match="127.0.0.1"):
        stages.run(elsewhere, KEY)
    assert len(clio.requests) == requests               # nothing was asked of either


def test_an_earlier_retrieval_report_that_is_gone_is_made_again(tmp_path, clio):
    config, first = _one(tmp_path, clio)
    Path(_summary(first)["retrieval"]["path"]).unlink()
    searches = clio.count("POST", "/search")

    config, second = _go(tmp_path, clio, more=_more(questions=ONE_QUESTION))

    told = _summary(second)["retrieval"]
    assert told["status"] == "met" and "from_run" not in told       # checked again, not pointed to
    assert clio.count("POST", "/search") > searches and Path(told["path"]).is_file()
