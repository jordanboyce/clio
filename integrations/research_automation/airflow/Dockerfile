# The Airflow image for the Clio research automation pilot.
#
# Build context: integrations/research_automation (one level up), so that the
# package and the DAG come from the same checkout:
#
#     docker compose build            (from this folder; the compose file sets the context)
#
# The base is the official image, pinned by version and Python. Nothing is added
# to Airflow's own dependencies: the package is standard library only and is
# installed with --no-deps, so Airflow's constraint set is left exactly as shipped.
ARG AIRFLOW_IMAGE=apache/airflow:3.4.0-python3.12@sha256:818f94affc5bd7ce0be0cc04f2ace09aa8382e65190a73a08881229ff32700cb

FROM ${AIRFLOW_IMAGE} AS runtime

USER root
# Where the ledger, snapshots and reports live (a named volume is mounted here and
# takes this ownership the first time), and where the config and sources are mounted.
RUN install -d -o airflow -g 0 -m 0700 /opt/clio-research/state \
 && install -d -o airflow -g 0 /opt/clio-research/config /opt/clio-research/sources /opt/clio-research/src
USER airflow

COPY --chown=airflow:0 pyproject.toml README.md /opt/clio-research/src/
COPY --chown=airflow:0 clio_research /opt/clio-research/src/clio_research
# setuptools is already in the image, so nothing is fetched to build or install this.
RUN pip install --no-cache-dir --no-deps --no-build-isolation /opt/clio-research/src

# The DAG is part of the image, not a mounted folder: what runs is what was built.
COPY --chown=airflow:0 airflow/dags /opt/airflow/dags

ENV CLIO_RESEARCH_CONFIG=/opt/clio-research/config/research.toml

# ── tests only ───────────────────────────────────────────────────────────────
# Adds pytest, the package's tests and the stand-in for Clio. Never used by the
# pilot stack itself: only by the DAG tests and the stand-in overlay.
FROM runtime AS test

ARG PYTEST_VERSION=9.2.0
RUN pip install --no-cache-dir "apache-airflow==${AIRFLOW_VERSION}" "pytest==${PYTEST_VERSION}" \
    --constraint "${HOME}/constraints.txt"
COPY --chown=airflow:0 tests /opt/clio-research/tests
COPY --chown=airflow:0 airflow/tests /opt/clio-research/airflow-tests
# The package's own tests look for the example config beside the tests folder.
COPY --chown=airflow:0 config.example.toml /opt/clio-research/config.example.toml
# And one of them tests the set-up script, which it looks for under airflow/ beside the tests.
COPY --chown=airflow:0 airflow/setup_pilot.py /opt/clio-research/airflow/setup_pilot.py
