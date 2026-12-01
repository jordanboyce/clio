"""Shared setup for the research-automation tests.

Every test here runs against tests/ra_fixture_server.py, a stand-in for Clio's
/api/v1 written from reading the code. None of them is evidence about a real
Clio: docs/RESEARCH_AUTOMATION_EVIDENCE.md keeps fixture and live results apart.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

KEY = "clio_app_fixture-0123456789abcdef"
# Wording that must never reach a log line, the ledger or a summary.
SOURCE_MARKER = "heliotrope-quartz-lantern"


def write_config(tmp_path: Path, base_url: str, *, collection_id: str = "col-test",
                 insecure_hosts=("127.0.0.1",), extra: str = "", limits: str = "", more: str = "") -> Path:
    """A config file, its source folder and its state folder under tmp_path."""
    source = tmp_path / "sources"
    source.mkdir(exist_ok=True)
    hosts = ", ".join(f'"{h}"' for h in insecure_hosts)
    # Small waits so the suite is quick; a test overrides any of them with "name = value" lines.
    from clio_research.config import _LIMITS

    chosen = {
        "poll_interval_seconds": "0.01", "poll_max_interval_seconds": "0.02", "job_deadline_seconds": "5",
        "retry_backoff_seconds": "0.01", "retry_deadline_seconds": "5", "reconcile_window_seconds": "0.05",
    }
    for line in limits.splitlines():
        name, separator, value = line.partition("=")
        if separator:
            chosen[name.strip()] = value.strip()
    limits = "\n".join(f"{name} = {value}" for name, value in chosen.items() if name in _LIMITS)
    path = tmp_path / "research.toml"
    path.write_text(
        f"""
[clio]
base_url = "{base_url}"
collection_id = "{collection_id}"
allow_insecure_http_hosts = [{hosts}]
{extra}

[source]
root = "sources"

[state]
dir = "state"

[limits]
{limits}

{more}
""",
        encoding="utf-8",
    )
    return path


@pytest.fixture()
def clio():
    from ra_fixture_server import FixtureClio

    server = FixtureClio(key=KEY)
    server.start()
    yield server
    server.stop()
