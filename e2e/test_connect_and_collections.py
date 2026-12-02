"""Agents get in with a token made on the Connect page, and collections can be
made, switched to and removed from the interface."""

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor

from playwright.sync_api import expect


def _mcp_search(url: str, token: str, query: str, collection_id: str) -> str:
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def run() -> str:
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
            async with streamable_http_client(url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("search_collection",
                                                     {"query": query, "collection_id": collection_id, "top_k": 3})
                    return "\n".join(getattr(c, "text", "") for c in result.content)

    # Playwright's sync API keeps an event loop on this thread; the client gets its own.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, run()).result(timeout=120)


def test_a_token_made_on_the_connect_page_lets_an_agent_search(open_app, sample, clio):
    page = open_app(sample, "mcp")
    expect(page.get_by_role("checkbox", name="Turn on agent access (MCP)")).to_be_checked()
    page.get_by_role("textbox", name="Name this connection").fill("e2e agent")
    page.get_by_role("button", name="Generate token").click()

    token = page.locator("code").filter(has_text=re.compile(r"^asy_mcp_")).first.inner_text().strip()
    row = page.get_by_role("row").filter(has_text="e2e agent")
    expect(row).to_contain_text("read-only")

    text = _mcp_search(f"{clio.base}/mcp", token, "return shared equipment", sample.id)
    assert "01-equipment-policy.md" in text and "five working days" in text, text[:800]


def test_a_collection_is_made_switched_to_and_deleted(open_app, sample, clio):
    page = open_app(sample)
    page.get_by_label("Collection: E2E sample. Click to switch.").click()
    page.get_by_role("button", name="New", exact=True).click()
    dialog = page.get_by_role("dialog", name="Create New Collection")
    dialog.get_by_role("textbox", name="Collection Name").fill("E2E throwaway")
    dialog.get_by_role("button", name="Create Collection").click()
    expect(dialog).to_be_hidden()
    # A new collection opens empty and offers the sample set.
    expect(page.get_by_label("Collection: E2E throwaway. Click to switch.")).to_be_visible()
    expect(page.get_by_role("button", name="Try it with sample documents")).to_be_visible()

    page.get_by_label("Collection: E2E throwaway. Click to switch.").click()
    page.get_by_role("option", name=re.compile(r"^E2E sample ")).click()
    expect(page.get_by_label("Collection: E2E sample. Click to switch.")).to_be_visible()

    page.goto(f"{clio.base}/?tab=collections")
    page.get_by_role("button", name="Edit collection E2E throwaway", exact=True).click()
    page.get_by_role("button", name="Delete", exact=True).click()
    confirm = page.get_by_role("dialog").filter(has_text="E2E throwaway").filter(
        has=page.get_by_role("button", name=re.compile("^Delete"))).last
    confirm.get_by_role("button", name=re.compile("^Delete")).last.click()
    expect(page.get_by_role("button", name="Edit collection E2E throwaway", exact=True)).to_have_count(0)
    names = [c["name"] for c in clio.http.get("/api/collections").json().get("collections", [])]
    assert "E2E throwaway" not in names
