"""Run the DAG's tests inside the test image, against a throwaway metadata database.

    docker run --rm --network none --entrypoint python clio-research-airflow:3.4.0-test \
        /opt/clio-research/airflow-tests/run_in_image.py

Nothing outside the container is touched: Airflow's home is a temporary folder,
its database is SQLite inside it, and the network is not needed.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    home = tempfile.mkdtemp(prefix="airflow-home-")
    env = {
        **os.environ,
        "AIRFLOW_HOME": home,
        "AIRFLOW__CORE__LOAD_EXAMPLES": "false",
        "AIRFLOW__CORE__DAGS_FOLDER": "/opt/airflow/dags",
        "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN": f"sqlite:///{home}/airflow.db",
        "AIRFLOW__LOGGING__BASE_LOG_FOLDER": f"{home}/logs",
    }
    env.pop("CLIO_RESEARCH_APP_KEY", None)
    for command in (["airflow", "db", "migrate"], ["airflow", "pools", "set", "clio_api", "1", "tests"]):
        done = subprocess.run(command, env=env, capture_output=True, text=True)
        if done.returncode != 0:
            print(done.stdout[-3000:], done.stderr[-3000:], sep="\n")
            return done.returncode
    return subprocess.call([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *sys.argv[1:]],
                           cwd=HERE, env=env)


if __name__ == "__main__":
    sys.exit(main())
