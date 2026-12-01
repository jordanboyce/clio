"""What the DAG's tests share: where the DAG is, how to parse it afresh, and the sample inputs."""

from __future__ import annotations

import importlib.util
from pathlib import Path

DAG_FILE = Path("/opt/airflow/dags/clio_research_dag.py")
PACKAGE_TESTS = Path("/opt/clio-research/tests")     # the stand-in server lives with the package's tests

KEY = "clio_app_fixture-0123456789abcdef"
# Wording that must never reach an XCom or a log line.
SOURCE_MARKER = "heliotrope-quartz-lantern"
DOC = f"# Travel policy\n\nStaff may claim rail fares up to ninety euros per trip. {SOURCE_MARKER}\n".encode()
OTHER = b"# Expenses\n\nMeals on a working journey are repaid up to forty euros a day.\n"


def load_dag_module(name: str = "clio_research_dag_under_test"):
    spec = importlib.util.spec_from_file_location(name, DAG_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
