"""Steps the tests share, written the way a person uses the app."""

from __future__ import annotations

import re

from playwright.sync_api import Locator, Page, expect

ANSWER_TIMEOUT = 90_000


def ask(page: Page, question: str) -> Locator:
    """Send a question from the Ask box and wait for the finished answer.
    Returns the answer's block: the prose, its notes and its evidence."""
    # Every finished answer has its own feedback buttons.
    finished = page.get_by_role("button", name="Helpful", exact=True)
    before = finished.count()
    box = page.get_by_role("textbox", name="Ask a question about your sources")
    box.fill(question)
    box.press("Enter")
    expect(finished).to_have_count(before + 1, timeout=ANSWER_TIMEOUT)
    return page.locator("div:has(> .chat-markdown.is-answer)").last


def new_chat(page: Page) -> None:
    page.get_by_role("button", name="New chat").first.click()
    expect(page.get_by_role("button", name="Helpful", exact=True)).to_have_count(0)


def find(page: Page, query: str, ai_answer: bool = False) -> Locator:
    """Run a search from the Find tab; returns the results region."""
    toggle = page.get_by_role("checkbox", name="AI answer")
    if toggle.is_checked() != ai_answer:
        toggle.click()
    box = page.get_by_role("textbox", name="Find passages in your sources")
    box.fill(query)
    box.press("Enter")
    return page.locator("main")


def source_row(page: Page, filename: str) -> Locator:
    return page.get_by_role("treeitem", name=re.compile(rf"^Select {re.escape(filename)} "))
