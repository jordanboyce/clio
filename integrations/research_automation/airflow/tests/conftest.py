"""Tests of the DAG itself, run inside the pinned Airflow image (see ../README.md, "Tests").

They need Airflow, so they are not part of the package's own suite, and where
Airflow is not installed they are not collected at all. The whole-run tests use
Airflow's ``dag.test()`` with a throwaway SQLite metadata database and the same
stand-in for Clio the package's tests use. They are FIXTURE evidence about the
DAG and Airflow's task machinery together: not a real Clio, and not the
scheduler, the pool or the retry timer, which only the running stack shows.
"""

from __future__ import annotations

import importlib.util
import sys

import pytest


def _airflow_is_here() -> bool:
    try:
        return importlib.util.find_spec("airflow.sdk") is not None
    except (ImportError, ValueError):
        return False


if not _airflow_is_here():
    collect_ignore_glob = ["test_*.py"]         # run them with run_in_image.py, inside the image
else:
    from dag_testing import DOC, KEY, OTHER, PACKAGE_TESTS, load_dag_module

    if str(PACKAGE_TESTS) not in sys.path:
        sys.path.append(str(PACKAGE_TESTS))     # for the stand-in server only

    @pytest.fixture(scope="session")
    def dag_module():
        return load_dag_module()

    @pytest.fixture()
    def clio():
        from ra_fixture_server import FixtureClio

        server = FixtureClio(key=KEY)
        server.start()
        yield server
        server.stop()

    @pytest.fixture()
    def pilot(tmp_path, clio, monkeypatch):
        """A config, two sources and a state folder under tmp_path, and the environment a task would have."""
        sources = tmp_path / "sources"
        sources.mkdir()
        (sources / "policy.md").write_bytes(DOC)
        (sources / "expenses.md").write_bytes(OTHER)
        config = tmp_path / "research.toml"
        config.write_text(f"""
[clio]
base_url = "{clio.base_url}"
collection_id = "col-test"
allow_insecure_http_hosts = ["127.0.0.1"]

[source]
root = "sources"

[state]
dir = "state"

[limits]
poll_interval_seconds = 0.01
poll_max_interval_seconds = 0.02
job_deadline_seconds = 5
retry_backoff_seconds = 0.01
retry_deadline_seconds = 5
reconcile_window_seconds = 0.05
read_attempts = 2

[briefing]
enabled = true
title = "Travel and expenses"

[[briefing.questions]]
id = "rail"
text = "What is the rail fare limit?"
""", encoding="utf-8")
        monkeypatch.setenv("CLIO_RESEARCH_CONFIG", str(config))
        monkeypatch.setenv("CLIO_RESEARCH_APP_KEY", KEY)
        return tmp_path
