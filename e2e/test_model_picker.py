"""The model picker in the header stays open while its model list is used."""

import re

from playwright.sync_api import expect


def test_the_model_list_opens_without_closing_the_picker(open_app, sample):
    page = open_app(sample)
    page.get_by_label(re.compile(r"^AI: Ollama.*Click to change\.$")).click()
    model = page.locator("#model-picker-model")
    expect(model).to_be_visible()

    # A real click, as a person makes it: the browser opens its list. The
    # panel is open only while it holds focus, so if the list takes focus
    # out of it the whole panel (and the list with it) disappears.
    model.click()
    page.wait_for_timeout(500)
    expect(model).to_be_visible()
    expect(model).to_be_focused()
    page.keyboard.press("Escape")
