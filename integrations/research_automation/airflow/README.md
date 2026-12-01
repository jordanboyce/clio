# Research automation under Airflow

An optional way to run the [research automation](../README.md): the same stages the
`clio-research` command runs, as six tasks of one Airflow DAG, on one machine.

**This is a development and pilot setup, not a production deployment.** One host, the
LocalExecutor, a ledger on one local Docker volume. It has been run against Clio's own
server code in a throwaway instance on the developer's machine, and never against an
operator's Clio (see [the evidence ledger](../../../docs/RESEARCH_AUTOMATION_EVIDENCE.md)).
Setting up, backing up, restoring and switching off are in [the runbook](../RUNBOOK.md).

Nothing here is needed to use Clio, and nothing here is installed with Clio.

## What it is

| Piece | Version | Notes |
| --- | --- | --- |
| Airflow | 3.4.0, official image `apache/airflow:3.4.0-python3.12` | Python 3.12 |
| Metadata database | PostgreSQL 17 (`postgres:17`) | Not published outside the stack |
| Executor | LocalExecutor | Tasks run as processes of the scheduler. No Celery, Redis or Kubernetes |
| Services | API server (the UI), scheduler, DAG processor, PostgreSQL | No triggerer: nothing in the DAG defers |
| The package | `clio_research`, standard library only | Installed into the image with `--no-deps`: Airflow's own dependency set is untouched |

The DAG, `clio_research`:

```text
preflight → snapshot_inputs → ingest_and_wait → verify_retrieval → draft_briefing
     └────────────┴───────────────┴─────────────────┴────────────────┴──→ run_summary
```

- **No schedule.** It runs when a person triggers it, one run at a time, and a new
  install starts with the DAG paused.
- **`run_summary` always runs**, and fails unless the run succeeded. A red DAG run means
  "read the summary"; a green one means every source is proven and nothing is left over.
- **A failed stage stops the ones after it.** A failure of the briefing never causes
  another upload: uploading is a different task, and the ledger does not resend anyway.
- **One retry, minutes later, and only when it can help**: Clio was unreachable or
  answered 502/503/504 through the client's own tries, or another process held the lock.
  A refusal (a wrong key, a read-only app) fails at once.
- **The tasks that call Clio share a pool of one slot** (`clio_api`).
- **Between tasks only a reference travels** (XCom key `reference`): a run id, a stage
  name, a status word and file paths.

## Set up

You need Docker with Compose v2.14 or newer and about 4 GB of memory for it, and what
the [main README](../README.md#what-you-need) lists: a Clio address, a dedicated test
collection, a registered app's key, and a folder of nonsensitive sources.

```bash
cd integrations/research_automation/airflow
python setup_pilot.py
```

That writes three files git ignores, and prints no secret:

| File | What you do with it |
| --- | --- |
| `.env` | Set `CLIO_RESEARCH_SOURCES` to your folder of sources. The rest is generated: Airflow's database password, signing keys and the UI's admin password |
| `config/research.toml` | Set `base_url` and `collection_id`. Leave the paths as they are |
| `config/.env` | Put the app key after `CLIO_RESEARCH_APP_KEY=` |

The app key is read from `config/.env` by a task when it runs. It is not in any
container's environment, not in Airflow's database, and not needed to parse the DAG.
On Windows the two files that hold secrets are restricted to your account when they are
made. On a Linux host the containers run as user 50000, who must be able to read
`config/.env`: see the runbook. That case has not been run.

If Clio runs on this same machine under Docker Desktop, use
`http://host.docker.internal:<port>` and list `host.docker.internal` under
`allow_insecure_http_hosts`. Clio must be told to answer to that name as well:
`ALLOWED_HOSTS=host.docker.internal` in Clio's own settings, set by its administrator.
Without it a loopback Clio with no password refuses the request with
`421 host_not_allowed`. On a Linux host the name reaches the Docker bridge, where a Clio
published on `127.0.0.1` only does not answer at all: use Clio's real address.

```bash
docker compose build
docker compose up -d --wait
```

The UI is at <http://127.0.0.1:8280>, on this machine only. Log in as `admin` with
`AIRFLOW_ADMIN_PASSWORD` from `.env`.

Do not share the output of `docker compose config`: it prints every secret filled in.
`docker compose config --no-interpolate` is safe.

## Run it

1. Check access first, without Airflow:
   `docker compose run --rm cli preflight --config /opt/clio-research/config/research.toml`
2. In the UI, unpause `clio_research` and press Trigger. Tick `regenerate` only to have
   the briefing drafted afresh when nothing changed (the questions are asked again).
3. When the run ends, open `run_summary`. Its XCom `reference` gives the path of
   `summary.json`; the briefing and the retrieval report are beside it.

The files are on the `research-state` volume. To read them:

```bash
docker compose run --rm cli status --config /opt/clio-research/config/research.toml
docker compose exec airflow-scheduler ls /opt/clio-research/state/artifacts/runs
docker compose cp airflow-scheduler:/opt/clio-research/state/artifacts/runs ./runs-copy
```

## When a run is red

| What you see | What it means | What to do |
| --- | --- | --- |
| A stage is red, later stages orange, `run_summary` red | The stage failed for a reason a retry cannot fix | Read the stage's log line; fix the cause; trigger again |
| Stages green, `draft_briefing` pink (skipped), `run_summary` red, summary `incomplete` | Something is not proven: a job outlived its deadline, a file failed, a check was not met | Read `summary.md`. For a job still running, trigger again later: it is picked up, not resent |
| Summary `needs_reconciliation` | An upload's answer was lost and reading did not settle it | [When a run needs you](../README.md#when-a-run-needs-you) |
| `preflight` red with "run … is under way" | An earlier DAG run was deleted or marked failed before its summary ran | `docker compose run --rm cli abandon --config /opt/clio-research/config/research.toml --run <id>` |
| `ingest_and_wait` red after hours, summary says it "did not report" | Airflow's own time limit killed the task | Trigger again. Every job id it had saved is in the ledger; an upload it was in the middle of sending is looked for, not sent again |
| A stage red at once with "has not run for run ..." or "ended failed in run ..." | A task was cleared while an earlier stage of the same run had not run, or had failed | Clear the earlier task as well, or trigger a new run |
| A task red with "state.dir holds the record of collection ..." | `research.toml` now names another collection or host than the one this ledger was made for | Put the config back, or start a stack with volumes of its own |

Clearing a task in the newest run runs that stage again **for the same inputs**: the
run keeps the snapshot it took. To take in edited files, trigger a new run. A task of an
older run, cleared after newer runs exist, is refused. A stage that is started again is
no longer counted as having ended: if it is then killed before it reports, the run is
`incomplete`.

The `clio-research` command and the DAG share one lock. While a DAG run is under way,
`cli run` and `cli resubmit` are refused (exit 5); `cli status` answers.

## Limits you can change

The package has deadlines of its own (`[limits]` and `[briefing]` in `research.toml`):
one for each indexing job it waits on and each question it asks, and none for a whole
folder. Airflow's limits are the backstop, and what ends a very large folder. They are
set in `.env` and read when the DAG is parsed:

| Setting | Default | |
| --- | --- | --- |
| `CLIO_RESEARCH_INGEST_TIMEOUT_MINUTES` | 240 | Airflow's limit on `ingest_and_wait` |
| `CLIO_RESEARCH_BRIEFING_TIMEOUT_MINUTES` | 120 | Airflow's limit on `draft_briefing` |
| `CLIO_RESEARCH_RETRY_DELAY_MINUTES` | 2 | The wait before a task's one retry |

After changing one: `docker compose up -d`.

## Stop it

```bash
docker compose stop      # stop; everything is kept
docker compose down      # remove the containers; the three volumes are kept
```

Neither touches Clio. `docker compose down -v` also deletes the volumes, and with them
the ledger: the next run would not know what it had already uploaded. Do not use `-v`
unless that is what you mean.

## Tests

Three kinds, and they prove different things:

```bash
# 1. The package's own tests, including the layer the DAG calls (no Airflow needed).
python -m pytest ../tests -q

# 2. The DAG inside the pinned Airflow image: its shape, and whole runs under dag.test().
docker build -f Dockerfile --target test -t clio-research-airflow:3.4.0-test ..
docker run --rm --network none --entrypoint python clio-research-airflow:3.4.0-test /opt/clio-research/airflow-tests/run_in_image.py

# 3. The running stack: real scheduler, pool, retries, API and volumes, with a stand-in
#    server in place of Clio. Its own Compose project and volumes.
python setup_pilot.py --standin
docker compose --env-file standin/work/stack.env -f docker-compose.yaml -f docker-compose.standin.yaml up -d --build --wait
python standin/drive.py all
docker compose --env-file standin/work/stack.env -f docker-compose.yaml -f docker-compose.standin.yaml down -v
```

The third uses a stand-in, not Clio. It is evidence that Airflow, the DAG, the package
and the ledger work together. It is not evidence about a real Clio deployment.

The test stack is a Compose project of its own (`clio-research-airflow-standin`, UI on
port 8281) with its own volumes and its own image tag, so it can run beside a pilot.
Both `-f` files and `--env-file standin/work/stack.env` are needed together: without the
env file the overlay refuses to start, so that it cannot come up on a pilot's config and
key.
