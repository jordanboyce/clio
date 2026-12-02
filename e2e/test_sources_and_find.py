"""Sources come in through the real upload path, and Find returns them."""

import re

from playwright.sync_api import expect

from e2e.ui import find, source_row


def test_the_welcome_screen_loads_the_sample_set(open_app, clio):
    """A new collection offers the sample set; taking it indexes all four
    files, and the register is read as a table, not as prose."""
    empty = clio.create_collection("E2E welcome")
    page = open_app(empty)
    page.get_by_role("button", name="Try it with sample documents").click()

    for name in ("01-equipment-policy.md", "02-equipment-amendment.md",
                 "03-equipment-desk-note.md", "equipment-register.csv"):
        expect(source_row(page, name)).to_be_visible(timeout=120_000)
    types = page.get_by_role("group", name="Filter sources by type")
    expect(types.get_by_role("button", name="Docs 3")).to_be_visible()
    expect(types.get_by_role("button", name="Data 1")).to_be_visible()
    # The suggested questions written for the sample set replace the generic ones.
    expect(page.get_by_role("button", name="Under EQ-17, when must shared equipment be returned?")).to_be_visible()

    clio.refresh(empty)
    assert sorted(empty.documents) == ["01-equipment-policy.md", "02-equipment-amendment.md",
                                       "03-equipment-desk-note.md", "equipment-register.csv"]


def test_find_ranks_the_policy_for_its_own_words(open_app, sample):
    page = open_app(sample, "search")
    results = find(page, "return shared equipment")

    found = results.get_by_role("region", name="Matching passages")
    expect(found.get_by_role("heading", name=re.compile(r"\d+ matching passages?"))).to_be_visible()
    first = found.get_by_role("article").first
    expect(first.get_by_role("heading", level=4)).to_have_text("01-equipment-policy.md")
    expect(first.locator("mark").first).to_be_visible()  # the query's words are highlighted
    link = first.get_by_role("link", name="Open 01-equipment-policy.md in a new tab")
    expect(link).to_have_attribute("href", re.compile(rf"^/documents/{sample.documents['01-equipment-policy.md']}/pdf"))


def test_find_reaches_a_row_of_the_register_by_its_id(open_app, sample):
    """Spreadsheets are tables, never passages; their rows are still findable
    by an exact value."""
    page = open_app(sample, "search")
    results = find(page, "C-1002")

    found = results.get_by_role("region", name="Matching passages")
    row = found.get_by_role("article").filter(has_text="equipment-register.csv").first
    expect(row).to_be_visible()
    expect(row).to_contain_text("Field camera 02")


def test_an_older_revision_is_labelled_once_it_is_marked_replaced(open_app, quality):
    page = open_app(quality)
    older, newer = "WI-2140 Bracket assembly 7731-204 rev F.md", "WI-2140 Bracket assembly 7731-204 rev G.md"
    page.get_by_role("button", name=f"More actions for {older}").click()
    page.get_by_role("menuitem", name="Mark as replaced by…").click()
    dialog = page.get_by_role("dialog", name="Replaced by…")
    dialog.get_by_role("option", name=newer).click()
    dialog.get_by_role("button", name="Mark as replaced").click()
    expect(dialog).to_be_hidden()

    page.get_by_role("button", name="Find").click()
    results = find(page, "mounting screw torque 7731-204 bracket")
    found = results.get_by_role("region", name="Matching passages")
    old = found.get_by_role("article").filter(has=page.get_by_role("heading", name=older, exact=True)).first
    expect(old).to_be_visible()
    expect(old).to_contain_text(re.compile("older version|replaced by", re.I))
    expect(old).to_contain_text("rev G")
