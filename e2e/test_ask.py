"""Ask: citations open their evidence, and the answer check marks what it should.

The model is the stand-in (stub_model.py), so each answer is exactly what the
test scripted; the retrieval, the check and the page are the real ones.
"""

import re

from playwright.sync_api import expect

from e2e.stub_model import passages
from e2e.ui import ask, new_chat


def test_a_citation_opens_the_passage_it_cites(open_app, sample, stub):
    stub.script("when must shared equipment be returned",
                "Shared equipment goes back within five working days of checkout {cite:five working days of checkout}.")
    page = open_app(sample)
    answer = ask(page, "Under EQ-17, when must shared equipment be returned?")

    citation = answer.get_by_role("button", name=re.compile(r"^Review source \d+: 01-equipment-policy\.md$"))
    expect(citation).to_have_count(1)
    expect(answer.get_by_text("not found in the cited passage")).to_have_count(0)
    citation.click()
    evidence = answer.locator("details")
    expect(evidence).to_have_attribute("open", "")
    expect(evidence.locator("li:focus")).to_contain_text("five working days")
    # Nothing is marked on a faithful, cited answer.
    expect(answer.get_by_test_id("uncited-claims")).to_have_count(0)
    expect(answer.get_by_test_id("answer-unsourced")).to_have_count(0)


def test_a_figure_its_passage_does_not_hold_is_marked(open_app, sample, stub):
    stub.script("how long can staff keep shared equipment",
                "Staff may keep shared equipment for 7 working days {cite:01-equipment-policy}.")
    page = open_app(sample)
    answer = ask(page, "How long can staff keep shared equipment?")

    mark = answer.get_by_role("button", name="not found in the cited passage")
    expect(mark).to_be_visible()
    expect(mark).to_have_attribute("title", re.compile("Not found in the cited passage: 7"))


def test_an_uncited_figure_no_passage_holds_is_listed(open_app, sample, stub):
    stub.script("what does a late return cost",
                "Equipment must be returned within five working days {cite:01-equipment-policy}. "
                "A late return costs 83 dollars a day.")
    page = open_app(sample)
    answer = ask(page, "What does a late return cost?")

    box = answer.get_by_test_id("uncited-claims")
    expect(box).to_contain_text("Not in any retrieved passage")
    expect(box).to_contain_text("“A late return costs 83 dollars a day.”")
    expect(box).to_contain_text("· 83")
    # The first sentence is cited and true: it is not listed.
    expect(box.locator("li")).to_have_count(1)


def test_an_answer_that_cites_nothing_says_what_was_searched(open_app, sample, stub):
    stub.script("who approves loans to employees", "The sources do not say who approves loans to employees.")
    page = open_app(sample)
    answer = ask(page, "Who approves loans to employees?")

    note = answer.get_by_test_id("answer-unsourced")
    expect(note).to_contain_text("found in E2E sample")
    expect(note).to_contain_text(re.compile(r"cites none of the \d+ passages"))
    expect(note).to_contain_text("equipment")  # the closest files are named
    note.get_by_role("button", name="Review them").click()
    expect(answer.locator("details")).to_have_attribute("open", "")


def test_a_cached_answer_keeps_its_marks(open_app, sample, stub):
    question = "How many spare tablets does the desk hold?"
    # 47 is inside an identifier in the register (FT-2026-047), which once
    # let it pass as found: services/answer_check.py ignores such digits.
    stub.script("how many spare tablets", "The desk holds 47 spare tablets.")
    page = open_app(sample)
    first = ask(page, question)
    expect(first.get_by_test_id("uncited-claims")).to_contain_text("· 47")

    new_chat(page)
    again = ask(page, question)
    expect(page.get_by_text("cached", exact=False).last).to_be_visible()
    expect(again.get_by_test_id("uncited-claims")).to_contain_text("· 47")
    expect(again.get_by_test_id("answer-unsourced")).to_contain_text("found in E2E sample")
    # The second answer came from the cache: the model was asked once.
    assert len(stub.chats_about("spare tablets")) == 1


def test_selected_sources_are_the_only_ones_the_model_sees(open_app, sample, stub):
    stub.script("can field teams keep equipment for ten days",
                "The selected policy gives five working days {cite:01-equipment-policy}.")
    page = open_app(sample)
    page.get_by_role("checkbox", name="Select 01-equipment-policy.md").check()
    expect(page.get_by_role("status").filter(has_text="selected")).to_contain_text("1 of 4")
    answer = ask(page, "Can field teams keep equipment for ten days?")

    shown = {p["filename"] for p in passages(stub.chats_about("ten days")[-1]["prompt"])}
    assert shown == {"01-equipment-policy.md"}, shown
    for name in ("02-equipment-amendment.md", "03-equipment-desk-note.md"):
        expect(answer.get_by_role("button", name=re.compile(re.escape(name)))).to_have_count(0)


def test_a_small_table_reaches_the_model_whole(open_app, sample, stub):
    """The register is inlined as rows, not read as passages, so a count is
    computed from every row rather than guessed from a few."""
    stub.script("which teams returned equipment late", "Inspections and Records returned equipment late.")
    page = open_app(sample)
    ask(page, "Which teams returned equipment late?")

    prompt = stub.chats_about("returned equipment late")[-1]["prompt"]
    assert "equipment-register" in prompt and "C-1002" in prompt and "C-1006" in prompt
