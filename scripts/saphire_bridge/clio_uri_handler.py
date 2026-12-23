#!/usr/bin/env python3
"""SAPHIRE Desktop <-> Clio Engineering Workbench ``clio://`` URI bridge (Pillar 6).

Zero external dependencies (Python standard library only). Handles deep links
invoked from SAPHIRE 8/9 or desktop engineering tools, e.g.:

    clio://pra/DEMO-PWR/event/AFW-MDP-A-FS?collection=default&host=http://127.0.0.1:8473
    clio://pra/DEMO-PWR/ft/AFW-FT?collection=default

Behavior:
1. Parses the ``clio://`` URI into ``(project_id, entity_type, native_id, collection_id, citation_id)``.
2. Attempts to push focus directly to an already-open Clio Workbench browser tab
   via ``POST <host>/api/workbench/bridge/focus`` (avoids spawning duplicate tabs).
3. If no Workbench tab is currently listening (``delivered == 0``) or the bridge
   call fails, opens the canonical web deep link
   ``<host>/workbench/pra/<project>/<segment>/<native_id>?c=<collection>``
   in the default desktop browser.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Dict, Optional

DEFAULT_HOST = os.environ.get("CLIO_WORKBENCH_URL", "http://127.0.0.1:8473").rstrip("/")


def parse_clio_uri(uri: str, *, default_host: str = DEFAULT_HOST) -> Dict[str, Any]:
    """Parse a ``clio://pra/<project>/<event|ft>/<native_id>`` URI."""
    raw = str(uri or "").strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "clio":
        raise ValueError(f"Unsupported URI scheme {parsed.scheme!r}; expected 'clio://'")

    netloc = (parsed.netloc or "").strip().lower()
    parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
    if netloc == "pra":
        segments = parts
    elif parts and parts[0].lower() == "pra":
        segments = parts[1:]
    else:
        raise ValueError(f"Unsupported clio:// target {raw!r}; expected clio://pra/<project>/event/<id>")

    if len(segments) < 3:
        raise ValueError(
            f"Incomplete PRA URI {raw!r}; expected clio://pra/<project>/<event|ft>/<native_id>"
        )

    project_id = segments[0]
    kind_seg = segments[1].lower()
    native_id = "/".join(segments[2:])
    if kind_seg in ("event", "be", "basicevent"):
        entity_type = "BasicEvent"
        web_segment = "event"
    elif kind_seg in ("ft", "faulttree", "fault_tree"):
        entity_type = "FaultTree"
        web_segment = "ft"
    else:
        raise ValueError(f"Unknown PRA entity segment {kind_seg!r}; expected 'event' or 'ft'")

    qs = urllib.parse.parse_qs(parsed.query)
    collection_id = (qs.get("collection") or qs.get("c") or ["default"])[0] or "default"
    citation_id: Optional[str] = (qs.get("citation") or [None])[0]
    host = ((qs.get("host") or [default_host])[0] or default_host).rstrip("/")

    deep_link = (
        f"{host}/workbench/pra/{urllib.parse.quote(project_id, safe='')}/{web_segment}/"
        f"{urllib.parse.quote(native_id, safe='')}?c={urllib.parse.quote(collection_id, safe='')}"
    )
    if citation_id:
        deep_link += f"&citation={urllib.parse.quote(citation_id, safe='')}"

    return {
        "host": host,
        "collection_id": collection_id,
        "project_id": project_id,
        "entity_type": entity_type,
        "native_id": native_id,
        "citation_id": citation_id,
        "deep_link": deep_link,
    }


def dispatch_clio_uri(
    uri: str,
    *,
    default_host: str = DEFAULT_HOST,
    open_browser: bool = True,
    timeout: float = 1.5,
) -> Dict[str, Any]:
    """Push focus to a live Clio Workbench tab, falling back to opening the browser."""
    target = parse_clio_uri(uri, default_host=default_host)
    endpoint = f"{target['host']}/api/workbench/bridge/focus"
    payload = json.dumps({
        "collection_id": target["collection_id"],
        "project_id": target["project_id"],
        "entity_type": target["entity_type"],
        "native_id": target["native_id"],
        "citation_id": target["citation_id"],
    }).encode("utf-8")

    delivered = 0
    bridge_error: Optional[str] = None
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            delivered = int(body.get("delivered") or 0)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        bridge_error = str(exc)

    opened_browser = False
    if delivered == 0 and open_browser:
        webbrowser.open(target["deep_link"])
        opened_browser = True

    return {
        **target,
        "delivered_to_open_tab": delivered,
        "opened_browser": opened_browser,
        "bridge_error": bridge_error,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Handle clio:// PRA deep-link URIs from SAPHIRE.")
    parser.add_argument("uri", help="clio://pra/<project>/event/<basic_event_id>")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Clio server base URL")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser if no tab is connected")
    args = parser.parse_args(argv)
    try:
        result = dispatch_clio_uri(args.uri, default_host=args.host, open_browser=not args.no_browser)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
