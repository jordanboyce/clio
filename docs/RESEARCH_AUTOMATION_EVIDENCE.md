# Research automation: evidence ledger

What was actually run and seen, phase by phase. The design is in
[RESEARCH_AUTOMATION.md](RESEARCH_AUTOMATION.md). An entry here is one of three kinds,
and says which:

- **Read**: taken from reading code or documentation. Not executed.
- **Fixture**: a test against a local stand-in for Clio.
- **Live**: against a real Clio, or a real Airflow.

Nothing is recorded as passing unless it was run.

## Phase 1: inspect and freeze the pilot contract

Date: 2026-11-30. Checkout `D:/vibe-repos/clio`, branch `master`, commit `1030e53`.

**Scope kept.** Discovery and planning only. No production code, no installs, no service
started, no request sent to any Clio, no commit. No test was run, because none exists
yet and Clio's own suite was not in question. Every finding in this phase is **Read**.

### Files changed

| File | Change |
| --- | --- |
| `docs/RESEARCH_AUTOMATION.md` | New. The implementation brief |
| `docs/RESEARCH_AUTOMATION_EVIDENCE.md` | New. This ledger |

Both are untracked. Nothing else was touched.

Two more untracked files appeared in the checkout while this phase ran, both stamped
17:00 on 2026-11-30: `scripts/code_retrieval_bench.py` and
`tests/benchmark/test_code_retrieval_bench.py`. This work did not create them. Something
else is writing to this checkout at the same time; they were left alone.

A script then checked the brief against the repository: all 35 file-and-line citations
point inside files that exist, all 10 routes it names are in
`docs/api/openapi-v1.json`, and every field it lists for 12 schemas is in that
description (`Job` has no `summary` there).

### Commands run and what they showed

| Command | Result |
| --- | --- |
| `git status --short` | Two untracked files before this phase: `docs/prompts/AIRFLOW_CLIO_AUTOMATION_PLAN.md` and `docs/prompts/MODEL_INDEXING_DESIGN.md`. No modified tracked file |
| `git worktree list` | The main checkout at `1030e53`, and `.claude/worktrees/agent-ab25018f19e28325f` at `1e549e1` on branch `worktree-agent-ab25018f19e28325f`. Its status is clean. Left untouched |
| `git log --oneline -3` | Head is `1030e53`, as the plan recorded |
| `git config core.autocrlf` | `true` |
| `wc -l` on the reference files | `api/v1.py` 620 lines, `docs/APP_API.md` 200, `docs/ARCHITECTURE.md` 105, `docs/api/openapi-v1.json` 2294, `tests/test_api_v1.py` 746 |
| A read of `docs/api/openapi-v1.json` with the repository's Python | Version `1.0.0`, server `/api/v1`, 10 operations, bearer scheme. Listed below |
| `docker --version` | 29.8.2. Docker was not started or queried further |
| `venv/Scripts/python.exe --version` | 3.12.10. Clio's Dockerfile and CI use 3.13 |

Operations in the published description:

```text
GET    /me
GET    /collections
POST   /collections/{collection_id}/search
POST   /collections/{collection_id}/ask
GET    /collections/{collection_id}/documents
POST   /collections/{collection_id}/documents
GET    /collections/{collection_id}/documents/{document_id}
GET    /collections/{collection_id}/documents/{document_id}/text
DELETE /collections/{collection_id}/documents/{document_id}
GET    /jobs/{job_id}
```

### Read in full or in the cited part

`docs/APP_API.md`, `docs/ARCHITECTURE.md`, `api/v1.py`, `services/safe_names.py`,
`services/upload_failures.py`; and the cited parts of `main.py`, `api/documents.py`,
`services/mcp_server.py`, `services/upload_service.py`, `services/governance.py`,
`services/data_controls.py`, `services/metadata_store.py`, `services/indexing/indexer.py`,
`middleware/rate_limit.py`, `config.py` and `tests/test_api_v1.py`. Repository
conventions (existing sync features, the existing CLI, packaging, tests, CI, the bundle
list, `.dockerignore`, the Compose files) were surveyed by a read-only search.

### Findings that shaped the design

Each is cited in the brief. In short:

1. `/api/v1` has no route to list jobs or cancel one, and a job's response leaves out the
   document ids it produced. A lost job id cannot be recovered through the API, and a
   document id has to be read back from a listing by filename.
2. An empty `document_ids` list is treated as no filter, by both search and ask. The plan
   warned this might be so; the code confirms it.
3. A file with nothing to search, and a document held for review, look identical to an
   app: a completed job, no failure, no document.
4. The same bytes under a second filename are refused. The integration must not assume
   two paths with identical content become two documents.
5. `document_id` is the first 16 hex characters of the file's SHA-256 in the code. The
   published contract promises only "a hash of the content".
6. The server rewrites some filenames, differently on a Windows server.
7. A bad credential is counted against the caller's address, so a 401 must not be retried.
8. Jobs running when Clio restarts are marked failed; files they finished are kept.
9. Clio has a server-side folder sync already. It is not reachable with an app's
   credential and reads the server's own disk, so it does not replace this integration.
10. The existing CLI (`skills/clio/scripts/clio_cli.py`) is standard library only, calls
    the web app's API, and uses credentials `/api/v1` refuses.
11. The repository has no `pyproject.toml`, no lock file and no pytest configuration.
    `python -m pytest` at the root would collect tests in a new top-level directory, and
    the Dockerfile's `COPY . .` would copy that directory into the image.

### Airflow compatibility, as published on 2026-11-30

Fetched from the official pages. **Read**, not run.

| Fact | Source |
| --- | --- |
| Stable release 3.4.0, released 2026-11-06. Previous line 3.3.2, 2026-09-17 | `airflow.apache.org/docs/apache-airflow/stable/` header; `pypi.org/project/apache-airflow/` |
| Python 3.11, 3.12, 3.13, 3.14 | `.../installation/prerequisites.html` |
| PostgreSQL 14 to 18. SQLite "DO NOT use it in production". MariaDB unsupported | Same page |
| Windows only through WSL2 or Linux containers. Linux only for production | Same page |
| At least 4 GB of memory | Same page, and the Compose how-to |
| Airflow 3 in "Maintenance"; Airflow 2 end of life 2026-04-22 | `.../installation/supported-versions.html` |
| Official Compose file: image `apache/airflow:3.4.0`, CeleryExecutor, with `postgres` and `redis`; Compose v2.14.0 or newer; not for production | `.../howto/docker-compose/index.html` |
| Constraint files at `raw.githubusercontent.com/apache/airflow/constraints-<version>/constraints-<python>.txt`; only pip and uv are supported | `.../installation/installing-from-pypi.html` |

Caveats on that fetch:

- The PyPI page was cut off partway. A summary of the remainder named 3.1.3 as latest,
  which contradicts the page's own heading; 3.4.0 is taken from the heading and from
  the docs.
- The pages disagree on supported Kubernetes versions. Not relevant to this pilot.
- None of the pages read describes a LocalExecutor Compose setup, or how DAGs are
  written with the task SDK. Both are left for phase 5 to confirm from the official docs.
- The image tag form `apache/airflow:<version>-python<x.y>` was not on the pages read.

### Not verified in phase 1

| Item | Why it matters | When |
| --- | --- | --- |
| Anything against a running Clio | Every API behaviour above is from reading code | Phase 2 live test |
| The `document_id` formula holding on a real deployment | Used as a check during verification and reconciliation | Phase 2 live test |
| What uploading identical bytes under the identical name does | Decides whether a repeated upload is harmless | Phase 3 live test |
| How the read routes answer for a collection holding local-only data | Only the upload path was traced, to a 403 | Not planned; the client treats 403 and 404 as final |
| The keys inside `failed_files` entries | The schema types them only as objects | Phase 2 live test |
| That the proposed upload names pass through a real server unchanged | Derived from reading `safe_upload_name` | Phase 2 live test |
| A container reaching Clio on the host's loopback address, and `ALLOWED_HOSTS` | Could block phase 5 | Phase 5 |
| A LocalExecutor Compose arrangement for Airflow 3.4 | The official file uses Celery | Phase 5 |

### Limitations

- No request was sent and no test was run. The brief is a reading of the code at one commit.
- Line numbers cited in the brief are for `1030e53` and will drift.
- Values only the operator can give are listed in section 3 of the brief. None was
  assumed, and no credential, collection or `.env` was read or created.

### Next gate

Review of `docs/RESEARCH_AUTOMATION.md`. Phase 2 starts only after it is approved, and
needs one decision first: where the work is committed (section 8, point 1).

Decision, 2026-11-30: a separate worktree, with commits left to the operator. The work
is in `.claude/worktrees/research-automation` (branch `worktree-research-automation`,
from `1030e53`). The two phase 1 documents were moved there and the plan was copied in.

## Phase 2: one working ingestion path

Dates: 2026-11-30 and 2026-12-01, over two sessions (the first stopped at a usage
limit partway through). Worktree `.claude/worktrees/research-automation`, branch
`worktree-research-automation`, from `1030e53`. **Nothing is committed.**

**Every result in this phase is Fixture evidence.** The stand-in server
(`integrations/research_automation/tests/ra_fixture_server.py`) was written from
reading Clio's code. No request has been sent to a real Clio.

### Files changed

New, under `integrations/research_automation/`:

| Path | What it is |
| --- | --- |
| `pyproject.toml`, `README.md`, `config.example.toml` | Packaging (no runtime dependencies), the guide, a config with no secrets |
| `clio_research/config.py` | The config file, checked whole; the one place the key is read |
| `clio_research/snapshot.py`, `artifacts.py` | Copying and hashing the sources, upload names, atomic writes |
| `clio_research/client.py` | The `/api/v1` client |
| `clio_research/ledger.py` | The SQLite ledger |
| `clio_research/listing.py`, `ingest.py`, `verify.py` | Finding a document by name, uploading and waiting, proving retrieval |
| `clio_research/summary.py`, `stages.py`, `context.py` | The report, the stages and the run |
| `clio_research/cli.py`, `__main__.py`, `__init__.py` | The command line |
| `tests/conftest.py`, `tests/ra_fixture_server.py` | Test setup and the stand-in server |
| `tests/test_ra_config.py`, `test_ra_snapshot.py`, `test_ra_run.py`, `test_ra_outcomes.py`, `test_ra_safety.py`, `test_ra_cli.py` | 48 tests |

Changed outside that folder:

| Path | Change |
| --- | --- |
| `.dockerignore` | `integrations/` added, so Clio's image does not contain the integration |
| `docs/RESEARCH_AUTOMATION.md` | Status, section 8, and a new section 9 on what phase 2 built |
| `docs/RESEARCH_AUTOMATION_EVIDENCE.md` | This section |
| `docs/prompts/AIRFLOW_CLIO_AUTOMATION_PLAN.md` | Copied in from the main checkout, unchanged |

No file of Clio's own code was changed.

### Commands and results

All run from the worktree root with the main checkout's interpreter
(`/d/vibe-repos/clio/venv/Scripts/python.exe`, Python 3.12.10, pytest 9.2.0).

**The integration's tests**

```text
python -m pytest integrations/research_automation/tests -q -p no:cacheprovider
```

Last result: **48 passed in 22.50s**.

Built test-first, a group at a time:

| Group | Seen failing first | Then |
| --- | --- | --- |
| Config and snapshot (16 tests) | 16 failed: `No module named 'clio_research'` | 16 passed |
| One source from file to `verified` (1) | Failed: `cannot import name 'stages'` | 17 passed |
| Failure outcomes (10) | 7 failed on behaviour, for example `'succeeded' == 'incomplete'`. 2 passed already (an empty file; the summary's shape) | 27 passed |
| Safety (12) | **Not seen failing first**: see below | 12 passed on first run |
| A stage that raises still leaves a summary (1) | Failed: the `RuntimeError` escaped the run | Passed |
| Command line (8) | 8 errors: `cannot import name 'cli'` | 48 passed in all |

Two honest exceptions to "seen failing first":

- The job-deadline test was not run before its code existed, because without a deadline
  the poll loop would never have ended. Its first run failed on a mistake in the test
  helper (a duplicated TOML key), which was fixed.
- The 12 safety tests were written after the code they cover, because that code came in
  with the failure-outcome work. To show they can fail, each guard was broken in turn
  with a script that restores the file afterwards. All 8 breaks were caught:

| Guard broken | Test that then failed |
| --- | --- |
| A 5xx on upload treated as an ordinary refusal | `test_an_upload_whose_answer_is_lost_or_unclear_is_not_sent_again` |
| A lost upload answer treated as an ordinary refusal | The same test |
| The out-of-scope check in verification removed | `test_a_search_that_escapes_its_one_document_fails_the_stage` |
| The empty `document_ids` guard removed | `test_a_scoped_search_with_nothing_in_scope_is_refused_before_it_is_sent` |
| The key added to a log line | `test_the_key_and_the_sources_words_reach_no_log_ledger_or_report` |
| The server's raw `error` text kept in the summary | `test_one_failed_file_does_not_hide_behind_the_ones_that_worked` |
| The redirect refusal removed | `test_a_redirect_is_never_followed_so_the_key_reaches_no_other_host` |
| The `can_write` check removed | `test_preflight_stops_before_anything_is_changed` |

**The command line as a real process**

A script started the stand-in server, wrote a config and three files (one empty), and
ran `python -m clio_research` as a separate process with the key in its environment:

```text
$ clio-research preflight   -> exit 0
  app: fixture-app
$ clio-research run --dry-run   -> exit 0
  would_upload: 2 | POSTs so far: 0 | state dir exists: False
$ clio-research run --verbose   -> exit 3
  stdout: run 20261201T032408Z-d9635bb3: incomplete
  stderr lines: 12 | key in output: False
  status: incomplete | counts: {'empty_local': 1, 'verified': 2}
    local:blank.txt -> empty_local | upload name: blank--44152dd2.txt | job None
    local:policy.md -> verified | upload name: policy--d6f9d3a0.md | job 1
    local:reports/q3.txt -> verified | upload name: reports__q3--a9078f5b.txt | job 2
  requests: {'GET': 14, 'POST': 4} | uploads: 2
```

The four POSTs are two uploads and two scoped searches. Exit 3 is correct: the empty
file is not verified, so the run is not a success.

**Clio's own tests, with the integration's collected beside them**

```text
python -m pytest integrations tests/test_api_v1.py tests/test_enterprise_hosting.py tests/test_clio_cli.py -q -p no:cacheprovider
```

Result: **201 passed in 56.46s**. That is the 48 integration tests and 153 of Clio's:
the `/api/v1`
contract tests, the install-bundle tests and the existing CLI's tests. It also shows a
plain `pytest` from the repository root collects the new folder without a clash.

**Clio's whole suite**

```text
python -m pytest -q --tb=line -p no:cacheprovider
```

Run on 2026-12-01 from the worktree root, on Windows 11 with Python 3.12.10. Result:
**3 failed, 3647 passed, 62 skipped in 764.16s.** The 48 integration tests are among
the passes.

The three failures, each then run again on its own:

| Test | In the whole suite | On its own |
| --- | --- | --- |
| `tests/test_git_sources.py::test_sync_folder_endpoint_makes_a_lost_clone_again` | `PermissionError: [WinError 5] Access is denied` deleting a `.git/objects/pack/*.idx` file under pytest's temp folder | Fails the same way |
| `tests/test_git_sources.py::test_watcher_makes_a_lost_clone_again` | The same error | Fails the same way |
| `tests/test_embedding_unavailable.py::test_after_a_failed_download_every_surface_says_it_failed` | `DID NOT RAISE RuntimeError` | **Passes** |

None of the three touches anything this work changed. `git status` in the worktree shows
one modified tracked file, `.dockerignore`, and no Clio code imports `integrations/`.
The first two are a Windows file-permission error on a read-only pack file in a
temporary clone. The third depends on what ran before it.

They are recorded as **not caused by this work, by inspection**. They were not shown to
predate it by a run on an untouched checkout, because the main checkout is in use by
other work. They are not excluded from the count above and nothing was changed to make
them pass.

### The phase 2 acceptance checks (brief, section 7)

| Check | Result | Kind |
| --- | --- | --- |
| (a) A dry run makes no POST | Passed: `test_a_dry_run_changes_nothing_here_or_in_clio`, and the process run above | Fixture |
| (b) Pending then completed; a failed job; one failed file among several; no document after a completed job; poll timeout; 401; invalid config | Passed: `test_ra_run.py`, `test_ra_outcomes.py`, `test_ra_safety.py`, `test_ra_config.py`, `test_ra_cli.py` | Fixture |
| (c) One source reaches `verified`, and the summary has its documented shape | Passed: `test_one_source_goes_from_a_file_to_verified_searchable_evidence`, `test_the_summary_has_the_documented_shape` | Fixture |
| (d) The key is in no log line or artifact | Passed, in a run that also hits a failed file and an unclear upload answer. The same test checks a marker phrase from the sources | Fixture |
| (e) The live one-document test | **BLOCKED.** No Clio address, collection id, app key or input folder has been supplied. Not attempted, and nothing was substituted for it | None |

### Not verified

| Item | Why it matters |
| --- | --- |
| Anything against a real Clio | Every behaviour the client relies on was read from code, then copied into the stand-in server by the same reader. A misreading would be in both |
| That a real server leaves the upload names unchanged | The whole "filename is the stable handle" design rests on it |
| The `document_id` formula on a real deployment | A mismatch would end every source as `version_unconfirmed` |
| That a keyword search for four words from a document's own text finds it | The stand-in matches whole words by substring. Clio's keyword search may treat short or common words differently |
| HTTPS against a real certificate | Only the SSL context's settings were asserted. No TLS connection was made |
| A real PDF | The tests use Markdown and text. A PDF's extracted text differs from its bytes, which is the case the read-back step exists for |
| Large files and slow links | The upload streams in pieces, but nothing over a few hundred bytes was sent |
| Linux | Everything ran on Windows 11 with Python 3.12. Clio's CI uses Python 3.13 on Linux |

### Limitations

- A run uploads every source every time. Skipping unchanged sources is phase 3.
- A run cannot be resumed. After `needs_reconciliation` or `ingest_timeout` the summary
  names the source and the job, and a person has to look in Clio.
- Nothing stops two runs at once.
- Only job polling repeats a failed read. One dropped connection during preflight or
  verification fails that step.
- The client does not use a proxy.
- The leak test proves the key and one marker phrase are absent from the logs, the
  ledger and the reports of the runs it makes. It does not prove no future code path
  could log either. The command line's redaction filter covers the key only.

### Next gate

Review of phase 2. Two things would move it from "works against the stand-in" to "works":

1. The live one-document test. It needs, from the operator: Clio's address, a
   collection made for this pilot, an app registered with write access to that one
   collection (its key in `CLIO_RESEARCH_APP_KEY`), and a folder with one nonsensitive
   file. Then: `preflight`, `run --dry-run`, `run`, and a look at the summary.
2. A decision on committing what is in the worktree.

Phase 3 (repeat runs and recovery) starts only after this review.

Decision, 2026-12-01: the operator said to continue to phase 3. The live test of phase 2
was still blocked at that point and remains so.

## Phase 3: repeat runs and recovery

Date: 2026-12-01. Same worktree, still from `1030e53`. **Nothing is committed.**

**Every result in this phase is Fixture evidence**, including the runs made with real
processes: they were real processes of this tool talking to the stand-in server. No
request has been sent to a real Clio in any phase.

### Files changed

Under `integrations/research_automation/`:

| Path | Change |
| --- | --- |
| `clio_research/ledger.py` | Rewritten. Schema 2: a `sources` table of proven versions, open rows, taking over an earlier run's row, staged runs, `resubmit` |
| `clio_research/ingest.py` | Finishing earlier work, reconciling by reading, planning what to send |
| `clio_research/verify.py` | A pass records the version as current in the same transaction; duplicates take their original's document id |
| `clio_research/client.py` | `RetryPolicy` and bounded repeats; a page size for whole-collection walks |
| `clio_research/listing.py` | Rewritten. One consistent walk, restarted at most 3 times |
| `clio_research/lock.py` | New. The OS file lock |
| `clio_research/stages.py` | The lock around every entry point; stages callable one at a time; `status`, `resubmit`, `abandon_run`; Ctrl-C |
| `clio_research/summary.py` | Schema 2: `no_change`, `missing_from_input`, duplicates |
| `clio_research/config.py`, `cli.py` | Four new limits; `status` and `resubmit` commands; exit 5 |
| `README.md`, `config.example.toml` | Rewritten for repeat runs and recovery |
| `tests/ra_fixture_server.py`, `tests/conftest.py` | Injected failures, jobs finishing unasked, a collection changing mid-listing |
| `tests/test_ra_repeat.py`, `test_ra_recovery.py`, `test_ra_retries.py`, `test_ra_lock.py` | New: 9, 11, 19 and 6 tests |
| `tests/test_ra_outcomes.py`, `test_ra_cli.py` | Two tests changed on purpose (below); three added |

Also changed: `docs/RESEARCH_AUTOMATION.md` (status, a note in section 9, new section
10) and this file. No file of Clio's own code was changed in this phase.

### Commands and results

Interpreter as before (`/d/vibe-repos/clio/venv/Scripts/python.exe`, Python 3.12.10,
pytest 9.2.0), from the worktree root.

**The integration's tests**

```text
python -m pytest integrations/research_automation/tests -q -p no:cacheprovider
```

Last result: **96 passed in 58.84s**.

Built test-first, a group at a time. In each group the tests were written and run
before the code:

| Group | Seen failing first | Then |
| --- | --- | --- |
| Repeat runs (9 tests) | 8 failed: `'succeeded' == 'no_change'`, `no attribute 'resubmit'`, and others. 1 passed already (a duplicate of a source that is not proven) | 57 passed in all, after the two changes below |
| Restart and reconciliation (9) | 3 failed on behaviour (`'submitting' == 'needs_reconciliation'`, `'incomplete' == 'succeeded'`); the Ctrl-C test stopped the test session, as an uncaught interrupt would; the rest did not get to run | 66 passed |
| Retries and listing restarts (19) | 14 failed: `cannot import name 'RetryPolicy'`. 5 passed already: the 4 upload-server-error cases, since phase 2 never repeated an upload, and the run that cannot get a steady listing, since a changed listing was then given up on at once | 85 passed |
| Lock (6) | 4 errors and 1 failure: `No module named 'clio_research.lock'`. 1 passed already: the command line killed outright and resumed, because resuming did not depend on the lock | 91 passed |
| Stages one at a time; a staged run blocks a new one (2) | Failed: `no attribute 'start_run'` | 93 passed |
| `status` and `resubmit` commands (3) | 3 failed: `invalid choice: 'status'` | 96 passed |

Two phase 2 tests were changed deliberately, because the design changed:

- `test_a_listed_document_with_another_id_is_not_taken_for_the_new_version` now expects
  the run to end `needs_reconciliation` (exit 4), not `incomplete`.
- `test_the_summary_has_the_documented_shape` now expects schema 2, with
  `missing_from_input` and the status `no_change`.

One test in the new files was wrong when first written (it expected a source to be
`verified` on a later run, where `current` is right) and was corrected.

**Each new guard broken in turn.** A script changed one line, ran the test that should
notice, and restored the file. 12 of 12 were caught:

| Guard broken | Caught by |
| --- | --- |
| An earlier run's unfinished upload is not taken over | `test_a_run_killed_while_waiting_is_picked_up_by_its_job_id` |
| A verified version is not recorded as current | `test_a_second_run_with_nothing_changed_sends_nothing_new` |
| An upload whose answer was lost is sent again | `test_an_upload_whose_answer_is_lost_or_unclear_is_not_sent_again` |
| An upload answered 502, 503 or 504 is sent again | `test_an_upload_answered_with_a_server_error_is_never_sent_again` |
| The lock is not really taken | `test_a_second_run_is_refused_while_another_holds_the_lock` |
| A document missing from Clio is still called current | `test_a_document_removed_in_clio_is_reported_as_drift_and_not_put_back_unasked` |
| An unsettled upload is assumed to have landed | `test_when_reading_cannot_settle_it_the_run_stops_and_nothing_is_resent` |
| A changed listing is not walked again | `test_a_listing_that_changes_under_the_walk_is_started_again` |
| A failure that would repeat is sent again | `test_a_failure_that_would_only_repeat_is_carried_not_resent` |
| The same bytes are uploaded under two names | `test_the_same_bytes_at_two_paths_are_uploaded_once` |
| A new run starts over a staged run in progress | `test_a_staged_run_blocks_a_new_run_until_it_is_finished_or_abandoned` |
| A newer version is sent on top of an unsettled one | `test_a_file_edited_while_its_earlier_upload_is_unsettled_waits_for_that_first` |

**The gate, with the command line as separate processes**

A script started the stand-in server and ran `python -m clio_research run --json` as a
new process for each step, counting the requests each one added:

```text
1. First run, three sources
    exit 0 | succeeded | new requests {'uploads': 3, 'searches': 3, 'asks': 0}
    {'handbook.md': 'verified', 'policy.md': 'verified', 'reports/q3.txt': 'verified'}
2. Again, nothing changed
    exit 0 | no_change | new requests {'uploads': 0, 'searches': 0, 'asks': 0}
    {'handbook.md': 'current', 'policy.md': 'current', 'reports/q3.txt': 'current'}
3. One file edited
    exit 0 | succeeded | new requests {'uploads': 1, 'searches': 1, 'asks': 0}
    {'handbook.md': 'current', 'policy.md': 'verified', 'reports/q3.txt': 'current'}
    the edit went up under the same name as before: True | documents in the collection: 3
4. A new file whose upload answer is lost (Clio did accept it)
    exit 4 | needs_reconciliation | new requests {'uploads': 1, 'searches': 0, 'asks': 0}
    {'c-lost.md': 'needs_reconciliation', 'handbook.md': 'current', 'policy.md': 'current', 'reports/q3.txt': 'current'}
5. Again, while Clio has not yet indexed it
    exit 4 | needs_reconciliation | new requests {'uploads': 0, 'searches': 0, 'asks': 0}
    {'c-lost.md': 'needs_reconciliation', 'handbook.md': 'current', 'policy.md': 'current', 'reports/q3.txt': 'current'}
6. Again, after Clio has indexed it
    exit 0 | succeeded | new requests {'uploads': 0, 'searches': 1, 'asks': 0}
    {'c-lost.md': 'verified', 'handbook.md': 'current', 'policy.md': 'current', 'reports/q3.txt': 'current'}
7. A new file whose job is slow: a run is waiting on job 6
    a second run started meanwhile -> exit 5 | not started: another run is using [the state folder]
    the waiting run was killed outright (exit 1) | uploads so far: 6
8. A new run after the kill
    exit 0 | succeeded | new requests {'uploads': 0, 'searches': 1, 'asks': 0}
    {'c-lost.md': 'current', 'd-slow.md': 'verified', 'handbook.md': 'current', 'policy.md': 'current', 'reports/q3.txt': 'current'}
9. status:
    runs, newest first: ['succeeded', 'interrupted', 'succeeded', 'needs_reconciliation', 'needs_reconciliation']
    sources with a proven version: 5 of 5 | unfinished: 0
totals: {'uploads': 6, 'searches': 6, 'asks': 0} | DELETE requests: 0 | documents: 5
```

Six uploads for five sources and one edit: nothing was sent twice. The stand-in server
printed one traceback during step 7, its own report of the connection the killed process
dropped. "asks" is zero throughout because no code that calls the model exists yet.

**Clio's own tests, with the integration's beside them**

```text
python -m pytest integrations tests/test_api_v1.py tests/test_enterprise_hosting.py tests/test_clio_cli.py -q -p no:cacheprovider
```

Result: **249 passed in 92.45s**: the 96 integration tests and the same 153 of Clio's.

Clio's whole suite was **not run again** in this phase. No file of Clio's changed since
the run recorded under phase 2 (3 failed, 3647 passed, 62 skipped).

### The phase 3 acceptance checks (brief, section 7)

| Check | Result |
| --- | --- |
| (a) Two runs with no change: the second makes no upload and no model call | Passed, and stricter than asked: no search either. Test and process run, step 2 |
| (b) One edited file: one upload, same name, current only after verification | Passed. `test_an_edited_file_replaces_only_its_own_document`, `test_a_source_is_current_only_once_its_new_content_is_verified`, step 3 |
| (c) Same basename in two folders: two names | Passed in phase 2 (`test_the_same_basename_in_two_folders_gets_two_upload_names`) |
| (d) Identical bytes at two paths: one upload, the other `duplicate_of` | Passed. `test_the_same_bytes_at_two_paths_are_uploaded_once` |
| (e) Killed after the job id was saved: the restart polls and does not upload | Passed, in-process and with a real process killed outright. Step 8 |
| (f) Killed between sending and saving: the restart reconciles; inconclusive ends `needs_reconciliation` with no further upload | Passed. `test_an_upload_accepted_but_never_recorded_is_found_by_reading_not_by_resending`, `test_when_reading_cannot_settle_it_the_run_stops_and_nothing_is_resent`, steps 4 to 6 |
| (g) A second process is refused; a killed process's lock is free at once | Passed, with real processes. `test_ra_lock.py`, step 7 |
| (h) A listing whose version changes is walked again, and given up on after 3 | Passed. `test_a_listing_that_changes_under_the_walk_is_started_again`, `test_a_listing_that_never_holds_still_is_given_up_on` |
| (i) `Retry-After` honoured; 401 never retried | Passed. `test_retry_after_is_honoured`, `test_an_answer_that_would_only_repeat_is_not_retried` |

All are **Fixture** evidence.

### Not verified

Everything listed under phase 2 still stands. In addition:

| Item | Why it matters |
| --- | --- |
| What Clio does when the same bytes are uploaded again under the same name | `resubmit` after a lost answer relies on a person checking Clio first. If a repeat is harmless, that caution could be relaxed; if it is not, the caution is all there is |
| That an upload turned away with 429 `rate_limited` made no job | Read from `middleware/rate_limit.py` running before the route. The tool sends such an upload again on that reading |
| That a real Clio refuses a second name for the same bytes | Two rows of the brief's section 10.6 depend on it. The stand-in server does not refuse duplicates |
| `corpus_version` changing on a real collection during a walk | The restart logic was tested against a stand-in that changes it on request |
| The lock on Linux and macOS | The `flock` branch has never run. Every test ran on Windows, through `msvcrt.locking` |
| The lock across containers sharing a volume | Phase 5 will need it. Untested |
| A ledger on a network share or a folder shared into a container | Not supported, and not tested |
| A truly simultaneous start of two runs | The tests start the second run after the first holds the lock. The OS lock is what is relied on for the race itself |
| Power loss | Killing the process was tested. Losing the machine mid-write was not; the ledger relies on SQLite with `synchronous = FULL` for that |

### Limitations

- A source that needs a person stays that way until someone runs `resubmit`. There is no
  way to tell the tool "the document in Clio is fine, accept it".
- The reconcile window is spent again on every run for each unsettled source: by default
  up to five minutes each.
- Reconciling needs the document id to be the first 16 hex characters of the file's
  SHA-256. If a real deployment differs, every lost answer ends at a person, and so does
  every upload, as `version_unconfirmed`.
- A file moved to a new path is not recognised as the same source.
- Nothing is pruned. Snapshots of every version ever uploaded stay on disk.
- One state folder, one host, local disk.

### Next gate

Review of phase 3. Phase 4 (the cited briefing) calls the deployment's model, so before
it can be more than fixture-tested it needs what phases 2 and 3 still lack: a real Clio
to run against. The values are in section 3 of the brief.

Phase 4 starts only after this review.

Decision, 2026-12-01: the operator said to continue to phase 4. No values for a live
test were supplied.

## Phase 4: a scoped, cited briefing and retrieval checks

Date: 2026-12-01. Same worktree, still from `1030e53`. **Nothing is committed.**

**Every result in this phase is Fixture evidence.** The "model" in every test and
demonstration below is the stand-in server, which strings fixed phrases together and
cites whatever documents it was given. It shows that the tool handles scope, citations,
spend and files as designed. It shows nothing about what a real model writes.

**The part of the gate that needs a real deployment is NOT VERIFIED:** no real briefing
was generated, and no cited passage was inspected by a person. No Clio address,
collection, app key or model authorisation has been supplied. Nothing was substituted.

### Files changed

Under `integrations/research_automation/`:

| Path | Change |
| --- | --- |
| `clio_research/briefing.py` | New. Asking within scope and bounds, citation checks, the draft, publishing |
| `clio_research/retrieval.py` | New. Operator's checks and the retrieval report |
| `clio_research/scope.py` | New. The run's proven documents, and their fingerprint |
| `clio_research/client.py` | `ask`; one guard for every scoped request (never empty, never over 1,000); a per-call read timeout |
| `clio_research/config.py` | `[briefing]`, `[[briefing.questions]]`, `[[retrieval_checks]]`, validated with the rest |
| `clio_research/ledger.py` | Schema 3: `retrieval_reports`, `generations`, `generation_questions`, `options` on a run |
| `clio_research/stages.py`, `verify.py`, `summary.py`, `cli.py` | The fifth stage; the report written by the verify stage; summary schema 3; `--regenerate` |
| `README.md`, `config.example.toml` | A section on checks and the briefing; the optional settings, commented out |
| `tests/ra_fixture_server.py`, `tests/conftest.py` | A stand-in for `POST .../ask`, written from `api/v1.py` and `mcp_server.ask_documents_sync` |
| `tests/test_ra_briefing.py` | New: 32 tests |
| `tests/test_ra_cli.py`, `test_ra_config.py` | One test added to each |
| `tests/test_ra_run.py`, `test_ra_recovery.py`, `test_ra_outcomes.py` | Three tests changed on purpose (below) |

Also changed: `docs/RESEARCH_AUTOMATION.md` (status, new section 11) and this file. No
file of Clio's own code was changed in this phase.

### Commands and results

Interpreter and working directory as before.

**The integration's tests**

```text
python -m pytest integrations/research_automation/tests -q -p no:cacheprovider
```

Last result: **130 passed in 91.05s**.

| Step | Seen failing first | Then |
| --- | --- | --- |
| Retrieval checks and briefing (29 tests written together, before any of the code) | 29 failed: the config refused the new sections | 28 passed on the first run of the implementation; 1 failed (next row) |
| A changed source gets a new draft | Failed, and correctly: the test's edited file no longer held the words its retrieval check searches for, so the check blocked the draft | The test was given an edit that keeps the phrase. The accident was kept as its own test, `test_an_edit_that_breaks_a_retrieval_check_gets_no_draft` |
| Nothing more is spent once an answer is rejected | Failed: `assert 2 == 1` (the second question was still put) | Passed, after the loop was made to stop |
| `--regenerate` on the command line; a check result from outside the scope; the example config loads | Not seen failing: written after the code they cover. The first two are covered by the guard-breaking below. The third is a check on a file, not on code | Passed |

Three earlier tests were changed deliberately:

- `test_one_source_goes_from_a_file_to_verified_searchable_evidence` now expects five
  stages, the fifth `skipped`.
- `test_the_stages_can_be_run_one_at_a_time_with_only_a_run_id_between_them`: the same.
- `test_the_summary_has_the_documented_shape` now expects schema 3 with `retrieval` and
  `briefing`, and the stage status `skipped`.

**Each new guard broken in turn.** As in phases 2 and 3. The first pass caught 18 of 19.
The miss was real: `test_a_spent_daily_budget_stops_the_asking_at_once` passed with the
guard broken, because the server's hour-long `Retry-After` was longer than the retry
deadline and stopped the retry by itself. The test was given a second case with a wait of
zero, and the second pass caught **19 of 19**:

| Guard broken | Caught by |
| --- | --- |
| An empty scope is sent | `test_a_question_with_nothing_in_scope_is_refused_before_it_is_sent` |
| An oversized scope is sent | `test_a_scope_larger_than_the_api_takes_fails_clearly_and_is_not_trimmed` |
| A source outside the approved documents is accepted | `test_an_answer_whose_citations_do_not_hold_up_is_never_published_as_a_briefing` |
| A marker with no source is accepted | The same test |
| A rejected draft is published anyway | The same test |
| Questions are put though a source is not proven | `test_no_draft_is_made_from_an_incomplete_set_of_sources` |
| An unmet retrieval check does not block the draft | `test_a_retrieval_check_that_misses_its_source_blocks_the_draft` |
| The scope is not confirmed before asking | `test_a_document_that_changed_in_clio_after_it_was_proven_stops_the_draft` |
| An unchanged run asks again | `test_an_unchanged_run_asks_nothing_and_points_at_the_draft_it_already_has` |
| A rejected draft is asked for again every run | `test_a_rejected_draft_is_not_asked_for_again_on_every_run` |
| Attempts for a question are not bounded | `test_attempts_are_bounded` |
| Calls in a run are not capped | `test_the_number_of_questions_a_run_may_put_is_capped` |
| A saved answer is asked for again | `test_answers_already_received_survive_a_crash_and_are_not_asked_for_again` |
| A spent daily budget is retried | `test_a_spent_daily_budget_stops_the_asking_at_once` (after it was tightened) |
| The model is used though briefing is off | `test_the_model_is_not_used_unless_it_is_switched_on` |
| No model is treated as a failure to retry | `test_with_no_model_on_the_deployment_the_run_is_retrieval_only` |
| The model's answer is logged | `test_the_models_words_and_the_sources_words_stay_out_of_logs_ledger_and_summary` |
| The `--regenerate` flag is ignored | `test_regenerate_is_a_flag_a_person_has_to_give` |
| A retrieval check's results are not confined to the scope | `test_a_check_result_from_outside_the_scope_fails_the_stage` |

**The gate, with the command line as separate processes**

Two sources, one retrieval check, three questions, one of which the documents cannot
answer. "billed" is the stand-in's count of answers it generated.

```text
1. First run: two sources, one retrieval check, three questions
    exit 0 | succeeded | new requests {'uploads': 2, 'searches': 3, 'asks': 3, 'billed': 3}
    retrieval: met | briefing: complete | generation g-20261201T042007Z-786b9bbd
    files of this run: ['briefing/g-.../briefing.json', 'briefing/g-.../briefing.md',
      'diagnostic/g-.../answers/meals.json', 'diagnostic/g-.../answers/rail.json',
      'diagnostic/g-.../answers/visas.json', 'manifest.json', 'retrieval.json', 'summary.json', 'summary.md']
    question rail: answered | markers [1] | cites [['local:policy.md']]
    question meals: answered | markers [1] | cites [['local:expenses.md']]
    question visas: no_citations | markers [] | cites []
    retrieval report checks: [('rail-fares', 'expectation_met')] | has any answer text: False
2. Again, nothing changed
    exit 0 | no_change | new requests {'uploads': 0, 'searches': 0, 'asks': 0, 'billed': 0}
    retrieval: reused | briefing: reused | generation g-20261201T042007Z-786b9bbd
3. Again, with --regenerate
    exit 0 | succeeded | new requests {'uploads': 0, 'searches': 1, 'asks': 3, 'billed': 3}
    retrieval: met | briefing: complete | generation g-20261201T042008Z-24f8fdcb
4. A source edited; this time the model's answer cites a document outside the approved set
    exit 3 | incomplete | new requests {'uploads': 1, 'searches': 2, 'asks': 3, 'billed': 3}
    retrieval: met | briefing: rejected (citation_out_of_scope) | generation g-20261201T042009Z-3b02c49e
    completed-briefing folder for this run exists: False | kept for diagnosis: ['INCOMPLETE-briefing.json', 'INCOMPLETE-briefing.md', 'answers']
    first line of the kept file: # INCOMPLETE DRAFT: Travel and expenses
5. Again, nothing changed since the rejection
    exit 3 | incomplete | new requests {'uploads': 0, 'searches': 0, 'asks': 0, 'billed': 0}
    retrieval: reused | briefing: rejected (citation_out_of_scope) | generation g-20261201T042009Z-3b02c49e
totals: {'uploads': 3, 'searches': 6, 'asks': 9, 'billed': 9} | uploads of anything named briefing: 0
```

Step 4 put all three questions although the first answer was rejected. That was the
behaviour then; it was changed straight afterwards (the table above) so that a rejection
stops the asking. This transcript was not re-made after the change.

The draft from step 1, as written (the "answers" are the stand-in's fixed phrases):

```text
# DRAFT: Travel and expenses

**A draft written by a language model. It has not been reviewed by a person.**

- Generation `g-20261201T042007Z-786b9bbd`, run `20261201T042007Z-14976b82`, 2026-12-01T04:20:07Z
- Collection `col-test` on 127.0.0.1
- Drawn from 2 proven source(s), listed at the end
- Questions answered: 3 of 3

## What is the rail fare limit?

*Model's answer:*

> According to the documents: point 1 [Source 1].

*Checked by machine:* answered.

| Marker | Source | Page | Document |
| --- | --- | --- | --- |
| [Source 1] | `local:policy.md` | 1 | `621d31ba0f67236d` |

[the second question, in the same form]

## Which visas does the organisation sponsor?

*Model's answer:*

> The documents do not establish this.

*Checked by machine:* no_citations.

## Sources this draft was limited to

- `local:expenses.md` (document `bfbb0fd659e8af9d`)
- `local:policy.md` (document `621d31ba0f67236d`)

## What was and was not checked

[the four standing limitations]
```

**Clio's own tests, with the integration's beside them**

```text
python -m pytest integrations tests/test_api_v1.py tests/test_enterprise_hosting.py tests/test_clio_cli.py -q -p no:cacheprovider
```

Result: **282 passed in 125.01s**: 129 integration tests (one more was added afterwards)
and the same 153 of Clio's. Clio's whole suite was not run again; no file of Clio's has
changed since the run recorded under phase 2.

### The phase 4 acceptance checks (brief, section 7)

| Check | Result | Kind |
| --- | --- | --- |
| (a) No ask ever carries an empty or missing `document_ids` | Passed: refused in the client before sending, and every ask body in the happy-path test is compared with the approved ids | Fixture |
| (b) A citation outside the approved set, and a marker with no source, each stop a completed briefing | Passed, three cases | Fixture |
| (c) No model configured gives a retrieval-only result | Passed | Fixture |
| (d) An incomplete source set gives no briefing | Passed | Fixture |
| (e) A retried later stage reuses the saved generation with no further ask | Passed, including after a simulated crash between two questions | Fixture |
| (f) A failed write leaves nothing at the completed path | Passed, with the publish step made to raise | Fixture |
| (g) Retrieval results and generated prose are in separate files | Passed | Fixture |
| A real briefing generated and its cited passages inspected by a person | **NOT VERIFIED. Blocked** | None |

Also tested, from the plan's list: out-of-scope and missing citations, an empty source
selection, no model, "the documents do not say", a source that changed version after it
was proven, repeated execution, an incomplete source set, and a write failure.

### Not verified

Everything listed under phases 2 and 3 still stands. In addition:

| Item | Why it matters |
| --- | --- |
| Any answer from a real model | Everything the citation check does was exercised on fixed phrases |
| That real answers cite as `[Source N]` and nothing else | Only that exact form is recognised. `[Sources 1 and 2]` or a footnote style would be read as no citation, and reported `no_citations` instead of being checked |
| That Clio confines an answer's sources to `document_ids` | Read from `docs/ARCHITECTURE.md` and the code. If it does not, real briefings will be rejected, which is the safe failure but would make the feature useless |
| Whether `sources[].document_id` is ever null in practice | The schema allows it (inlined tables are a possible case). Such a source rejects the briefing |
| The answer cache | `use_cache` is sent as designed. Whether a repeated question is in fact served free was not observed |
| Real token usage | The summed usage is whatever Clio reports. The stand-in reports fixed numbers |
| How long a real answer takes | The read timeout for a question is 300 seconds by default and has never met a real model |
| `depth = "deep"` | Sent as configured. Not exercised even against the stand-in beyond being passed through |
| That a rate-limited ask ran no model | Read from the limiter running before the route. The client repeats such an ask on that reading |

### Limitations

- The tool checks that citations point inside the approved documents. It does not and
  cannot check that a cited passage supports what is said. A draft is for a person.
- A lost answer can be paid for twice. Attempts and calls are bounded, not exactly-once.
- With briefing enabled on a deployment that has no model, each run makes one request
  to find that out.
- A rejected draft blocks further drafts for the same inputs until `--regenerate`.
- A scope of more than 1,000 documents cannot be briefed at all.
- Answers and quoted passages are stored in plain files under `briefing/` and
  `diagnostic/`. They need the same care as the sources.
- The reconcile, retry and lock limitations of phase 3 are unchanged.

### Next gate

Review of phase 4. Phases 2, 3 and 4 are now all proven against the stand-in only.
Phase 5 puts the same stages into Airflow, and its gate is "a real Airflow run ... or an
explicit blocker". Docker is on this machine, so the Airflow side can be made real; the
Clio side still needs the values in section 3 of the brief, or it too will be a stand-in.

Phase 5 starts only after this review.

## Phase 5: the proven stages in Airflow

Date: 2026-12-01. Same worktree, still from `1030e53`. **Nothing is committed.**

Three kinds of evidence are in this phase, and each result says which:

- **Fixture**: the package's tests, and the DAG's tests under Airflow's `dag.test()`,
  against the in-process stand-in.
- **Live Airflow, stand-in Clio**: a running Airflow 3.4.0 stack (scheduler, executor,
  pool, retries, metadata database, API with login, volumes), with the stand-in server
  in a container where Clio would be. Airflow is real. Clio is not.
- **Live Clio**: none. See the next paragraph.

**The part of the gate that needs a real Clio is NOT VERIFIED and is blocked.** The plan
asks for "a real manually triggered DAG against the authorized test collection". No
Clio address, collection, app key or input folder has been supplied, so no such run was
made, and I did not register an app or create a collection to make one. What was run
instead is labelled as what it is. A Clio container was running on this machine
throughout (`clio`, `127.0.0.1:8473`); it was not used, changed or restarted.

### Files changed

Under `integrations/research_automation/`:

| Path | Change |
| --- | --- |
| `clio_research/orchestrate.py` | New. A stage's outcome as one of four verdicts; the reference that may pass between tasks |
| `clio_research/redact.py` | New. The log filter, moved out of `cli.py` so the DAG's tasks use it too |
| `clio_research/ledger.py` | Schema 4: `external_id` on a run; `run_for`, `newest_run_id`, `reopen_run` |
| `clio_research/stages.py` | `start_run(external_id=…)`, `find_run`, `settle_run`, `status_of_stages`, `RunClosed`; a run overtaken or abandoned takes no stage; `retryable` on a failed stage |
| `clio_research/client.py` | `in_passing(error)`: could the same request succeed later |
| `clio_research/summary.py` | Schema 4: `stages_not_reported`; a run with a stage that never reported is `incomplete` |
| `clio_research/cli.py` | `abandon --run` |
| `airflow/dags/clio_research_dag.py` | New. The DAG |
| `airflow/Dockerfile` | New. The official image plus the package and the DAG; a second target with pytest and the tests |
| `airflow/docker-compose.yaml` | New. The single-host stack |
| `airflow/docker-compose.standin.yaml` | New. Tests only: adds the stand-in, as a separate Compose project |
| `airflow/setup_pilot.py` | New. Writes the untracked `.env` and config files; prints no secret |
| `airflow/research.example.toml`, `airflow/.env.example`, `airflow/.gitignore`, `airflow/README.md` | New |
| `airflow/standin/` | New. Tests only: sample sources, the test stack's config, and `drive.py`, which drives a running stack and checks it |
| `airflow/tests/` | New: 23 tests of the DAG, run inside the image |
| `.dockerignore` | New. Keeps `.env` files, local config and state out of the image build |
| `tests/test_ra_orchestrate.py` | New: 23 tests |
| `tests/ra_standin.py` | New. Runs the stand-in as a process of its own, with two control routes |
| `tests/ra_fixture_server.py` | A bind address; control routes (off by default); an injected failure can let earlier requests through |
| `tests/test_ra_outcomes.py` | One test changed on purpose (below) |
| `README.md` | Status, `abandon`, summary schema 4, a section "Under Airflow" |

Also changed: `docs/RESEARCH_AUTOMATION.md` (status, section 12) and this file. No file
of Clio's own code was changed in this phase.

### Compatibility, rechecked

Read from the official pages on 2026-12-01, then confirmed inside the pulled image.

| Fact | From the pages | In the image |
| --- | --- | --- |
| Current Airflow | 3.4.0 ("Version: 3.4.0" on the stable docs; `info.version` on PyPI; `requires_python` `!=3.15,>=3.11`) | `airflow version` → 3.4.0 |
| Python | 3.11, 3.12, 3.13, 3.14 tested | 3.12.16 |
| PostgreSQL | 14 to 18. SQLite: "DO NOT use it in production" | `postgres:17` used |
| Windows | "via WSL2 ... or via Linux Containers" | Linux containers on Docker Desktop |
| Airflow 2 | EOL 2026-04-22 | Not supported here |
| Writing a DAG | `from airflow.sdk import DAG, task, ...` (Task SDK 1.4.0); `airflow.models.DAG` and `airflow.decorators` are deprecated | `airflow.sdk` has `DAG`, `task`, `Param`, `TriggerRule`, `get_current_context` |
| Exceptions | `AirflowFailException` fails "ignoring any remaining retry attempts"; `AirflowSkipException` skips | Import from `airflow.sdk.exceptions`. The old `airflow.exceptions` path warns that it is deprecated |
| A task past its `execution_timeout` | "`AirflowTaskTimeout` is raised" | It derives from `BaseException`, so the package's `except Exception` does not swallow it |
| Masking | `from airflow.sdk.log import mask_secret` | Present; the DAG passes it the key before a stage runs |
| Executor | The LocalExecutor "runs tasks by spawning processes ... on the scheduler node" | It is the image's default |
| Login | The simple auth manager is the default and is "intended for development and testing"; its generated passwords are "printed out in the webserver logs" | So the FAB auth manager is used, as in the official compose file. `apache-airflow-providers-fab` 3.10.2 is in the image |
| Official compose file | CeleryExecutor with Redis; "does not provide any security guarantees required for production system" | This stack is a smaller file written from it. The LocalExecutor arrangement is not described on that page: it was established by running it |
| Health | `/api/v2/monitor/health`; `airflow jobs check --job-type SchedulerJob` | Used as the health checks, with `DagProcessorJob` for the DAG processor as in the official file |
| Pools | A task names a pool with `pool=`. The page shows no CLI command | `airflow pools set` exists and is what the init step runs |
| Constraints | `constraints-${AIRFLOW_VERSION}/constraints-${PYTHON_VERSION}.txt` | The image carries its own at `~/constraints.txt`. `pytest` is not in the image, and is added only to the test target |

Images, by digest:

```text
apache/airflow:3.4.0-python3.12  sha256:818f94affc5bd7ce0be0cc04f2ace09aa8382e65190a73a08881229ff32700cb
postgres:17                      sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9
```

One thing the pages left unsettled: the image index says the default Python of the bare
`3.4.0` tag is 3.12 and the build page says 3.13. The tag used here names its Python,
so it does not matter.

### Docker, before anything was started

```text
docker version        client 29.8.2, server 29.8.2, linux/amd64 (Docker Desktop)
docker compose version   v5.6.0            (the docs ask for v2.14.0 or newer)
docker info           12 CPUs, 16.7 GB memory  (the docs ask for 4 GB, ideally 8)
docker ps -a          clio (clio:local, Up 3 days, healthy, 127.0.0.1:8473); two stopped containers of another project
```

The stack is its own Compose project with its own network and volumes. It uses none of
Clio's names, ports or networks. The `clio` container before the first service was
started, and after the last was removed:

```text
before: id=5b921c51f26e started=2026-11-28T06:10:43Z status=running health=healthy restarts=0
after:  id=5b921c51f26e started=2026-11-28T06:10:43Z status=running health=healthy restarts=0
```

One read was made of that Clio, to settle an open point of the design: from a throwaway
container, `GET http://host.docker.internal:8473/readyz` answered **200** (the same
route Docker's own health check reads). So a container on this machine can reach a Clio
bound to the loopback address, and Clio answered to that name for that route. No
`/api/v1` route was called, with or without a key.

### Commands and results

**1. The package's tests** (Fixture; host interpreter, Windows, Python 3.12.10)

```text
python -m pytest integrations/research_automation/tests -q -p no:cacheprovider
```

Last result: **153 passed in 101.91s**.

| Step | Seen failing first | Then |
| --- | --- | --- |
| The layer an orchestrator calls (22 tests written together, before any of the code) | 22 failed: `cannot import name 'orchestrate'` | All 22 passed on the first run of the implementation, with the 130 earlier tests |
| A run whose stage never reported is not a success | Failed: the verdict was `proceed` where `fail` was expected (the run was being called `succeeded`) | Passed, after the summary was changed. One earlier test then failed, as it should (next line) |

One earlier test was changed deliberately: `test_the_summary_has_the_documented_shape`
now expects schema 4 with `stages_not_reported`.

**2. The same tests on Linux, inside the image** (Fixture; Python 3.12.16)

```text
docker run --rm --network none --entrypoint bash clio-research-airflow:3.4.0-test -c "cd /opt/clio-research && python -m pytest tests -q -p no:cacheprovider"
```

Result: **153 passed in 83.51s**. This is the first time the lock (`flock`) and the
owner-only state folder ran on Linux; until now both were recorded as not verified.

**3. The DAG's tests, inside the image** (Fixture; real Airflow 3.4.0 code, a throwaway
SQLite metadata database, no network)

```text
docker build -f airflow/Dockerfile --target test -t clio-research-airflow:3.4.0-test .      (from integrations/research_automation)
docker run --rm --network none --entrypoint python clio-research-airflow:3.4.0-test /opt/clio-research/airflow-tests/run_in_image.py
```

Result: **23 passed in 25.92s**.

- Structure (13): parsing touches no network, no config and no key; Airflow's own
  `DagBag` imports the folder with no error; six tasks in the documented order; the
  summary follows all five with `all_done`; no schedule, no catch-up, one active run;
  one retry and a time limit on every task; the pool on the four tasks that call Clio;
  `regenerate` the only parameter; each verdict becomes the right Airflow outcome.
- Whole runs under `dag.test()` (10): a run to a cited draft; only references in XCom;
  a second run that sends nothing; a briefing switched off is skipped and the run
  succeeds; a failed first stage stops the rest, the summary runs, the run is failed;
  a rejected briefing fails the run with no further upload; a job past the stage's
  deadline is kept and resumed by the next run; `regenerate` reaches the package; a
  task that failed outside its stage fails the run; no key or source text in XCom or
  in what the tasks print.

**These DAG tests were written after the DAG file**, not before it, so they were not
seen failing first. What stands in for that is the next item.

**4. Each new guard broken in turn.** One line changed at a time; the package's guards
against the package's tests, the DAG's against the DAG's tests in the image.

The first pass caught **31 of 31**.

| Guard broken | Caught by |
| --- | --- |
| The same trigger starts a second run | `test_stages_run_again_for_a_trigger_keep_the_inputs_it_was_given` |
| A run overtaken by a later one still takes a stage | `test_a_stage_is_refused_for_a_run_a_later_run_has_overtaken` |
| An abandoned run still takes a stage | `test_an_abandoned_run_takes_no_more_stages_and_is_reported_as_abandoned` |
| A closed run worked on again is not reopened | `test_a_closed_run_whose_stage_is_run_again_counts_as_under_way_until_closed_again` |
| Every refusal from Clio is called retryable | `test_a_wrong_key_is_never_tried_again` |
| A 502/503/504 is not called retryable | `test_a_briefing_stage_that_fails_in_passing_is_retried_without_any_upload` |
| A held lock fails the stage for good | `test_a_lock_held_by_another_process_is_worth_waiting_for` |
| A stopped stage stops the later ones | `test_an_unfinished_job_lets_later_stages_do_their_part_and_fails_only_the_run` |
| A skipped stage is reported as done | `test_a_run_whose_stage_never_reported_is_not_called_a_success` (its last lines expect the skip) |
| An unsuccessful run passes the summary | `test_an_abandoned_run_takes_no_more_stages_and_is_reported_as_abandoned` |
| A stage that never reported is ignored | `test_a_run_whose_stage_never_reported_is_not_called_a_success` |
| The stage's message is handed between tasks | `test_what_is_handed_between_tasks_is_ids_and_paths_only` |
| The key is not scrubbed from the log | `test_the_key_is_scrubbed_from_anything_logged_under_an_orchestrator` |
| A later stage starts a run of its own | `test_a_later_stage_with_no_run_behind_it_fails_plainly` |
| The summary fails for good when the lock is held | `test_a_lock_held_by_another_process_is_worth_waiting_for` |
| A ledger from an older version is accepted | `test_a_ledger_from_before_runs_were_bound_to_triggers_is_refused` |
| DAG: a daily schedule | `test_it_runs_only_when_triggered_one_run_at_a_time` |
| DAG: catch-up on | The same test |
| DAG: three active runs | The same test |
| DAG: the summary's `all_done` rule removed | `test_a_briefing_that_is_switched_off_is_skipped_and_the_run_still_succeeds` |
| DAG: a `fail` verdict does not fail the task | `test_a_failed_stage_stops_the_rest_and_the_summary_still_runs_and_fails_the_run` |
| DAG: a `skip` verdict does not skip the task | `test_a_briefing_that_is_switched_off_is_skipped_and_the_run_still_succeeds` |
| DAG: a `retry` verdict fails for good | `test_each_verdict_becomes_the_one_airflow_outcome_it_stands_for` |
| DAG: the message is pushed to XCom as well | `test_a_triggered_run_takes_the_sources_to_a_cited_draft` (its helper refuses any key but `reference`) |
| DAG: no pool on the tasks | `test_the_tasks_that_call_clio_share_a_pool_of_their_own` |
| DAG: three retries | `test_every_task_has_one_retry_and_a_time_limit` |
| DAG: the summary follows only the last stage | `test_the_summary_follows_every_stage_and_runs_whatever_became_of_them` |
| DAG: Airflow is not asked about failed tasks | `test_a_task_that_failed_outside_its_stage_still_fails_the_run` |
| DAG: `regenerate` is not passed on | `test_asking_for_a_fresh_draft_reaches_the_package` |
| DAG: no time limit on the stage tasks | `test_every_task_has_one_retry_and_a_time_limit` |
| DAG: the config file is opened while parsing | Every test errored at once: the runner sets no config. `test_parsing_touches_no_network_no_config_and_no_key` is the one written for it |

One mapping could not be covered by `dag.test()`, which does not wait for a retry: that a
`retry` verdict really is retried by the scheduler. The unit test above covers the
mapping; the retry itself is shown on the running stack (steps `retry` and `lock`).

**5. The running stack** (Live Airflow, stand-in Clio)

```text
python setup_pilot.py --standin
docker compose --env-file standin/work/stack.env -f docker-compose.yaml -f docker-compose.standin.yaml up -d --build --wait
python standin/drive.py all
```

Services after start: `postgres`, `airflow-apiserver`, `airflow-scheduler`,
`airflow-dag-processor` and `standin-clio` all healthy; `airflow-init` exited 0 after
"database migrated, admin user present, pool clio_api set". The UI was published as
`127.0.0.1:8281->8080/tcp` and on no other address. `airflow dags list` showed
`clio_research`, paused, with no import errors.

`drive.py` triggers each run through Airflow's API on the loopback address after logging
in, and judges it by Airflow's own record, the files on the volume and the stand-in's
counts. The transcript of the last full run, from a stack built from nothing
(`state/tries` is each task's final state and how many times it was tried):

```text
Stand-in test stack: real Airflow, the stand-in server in place of Clio.

[first] a manually triggered run, from three files to a cited draft
    ok    the API refuses a request with no login
    ok    the DAG is unpaused by a logged-in person
  triggered manual__first-091236
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    the DAG run succeeded
    ok    six tasks, each succeeded on its first try
    ok    the four tasks that call Clio ran in the one-slot pool clio_api
    ok    Airflow's own record of the DAG: no schedule, no catch-up, one active run
    ok    summary: succeeded, three sources verified
    ok    summary: retrieval check met, briefing complete
    ok    each task left one XCom, all naming the same run of the package
    ok    an XCom holds a run id, a stage, a status and paths, and nothing else
    ok    no source text, none of the model's words and no key in any XCom
    ok    the summary's XCom points at three files
    ok    the briefing draft is on the volume and carries citations
    ok    stand-in saw three uploads and two questions, each limited to the three proven documents
    ok    no briefing was uploaded to the collection

[unchanged] the same folder again
  triggered manual__unchanged-091253
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    the DAG run succeeded
    ok    summary: no_change
    ok    nothing was uploaded and no question was put

[retry] the briefing stage fails in passing; only it is tried again
  triggered manual__retry-091305 with {'regenerate': True}
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/2  run_summary=success/1   (state/tries)
    ok    the DAG run succeeded in the end
    ok    draft_briefing took two tries
    ok    every other task ran exactly once: nothing upstream was run again
    ok    no upload was repeated
    ok    the two questions were put once each, after the retry

[failure] a definite refusal at the first stage
  triggered manual__failure-091330
  run failed:  preflight=failed/1  snapshot_inputs=upstream_failed/0  ingest_and_wait=upstream_failed/0  verify_retrieval=upstream_failed/0  draft_briefing=upstream_failed/0  run_summary=failed/1   (state/tries)
    ok    the DAG run failed
    ok    preflight failed and was not tried again (a retry could not help)
    ok    the later stages did not run
    ok    run_summary ran, and fails the run
    ok    the summary on the volume says failed, and why

[deadline] a job outlives the stage's own deadline; the command line is refused meanwhile
  edited travel-policy.md
  triggered manual__deadline-091342
    ok    `clio-research run` in another container was refused (exit 5)
    ok    `clio-research status` still answers while the run is under way
  run failed:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=skipped/1  run_summary=failed/1   (state/tries)
    ok    the DAG run failed
    ok    ingest ended at its own deadline, the briefing was skipped, the summary failed the run
    ok    summary: incomplete, with the job id kept (4)
    ok    one upload was sent for the edited file
    ok    the job is still running on the server: it was not cancelled
  the job is allowed to finish; the DAG is triggered again
  triggered manual__resume-091413
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    the next DAG run succeeded
    ok    the same job was picked up and its document verified
    ok    nothing was uploaded a second time

[clear] tasks of a finished run are cleared after a file was edited
  triggered manual__clear-091424
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    a run to clear: succeeded
  edited expenses.md
    ok    snapshot_inputs and everything after it were cleared through the API
  run success:  preflight=success/1  snapshot_inputs=success/2  ingest_and_wait=success/2  verify_retrieval=success/2  draft_briefing=success/2  run_summary=success/2   (state/tries)
    ok    the cleared run succeeded again
    ok    the same run of the package, bound to the same snapshot
    ok    the edit made since was not picked up: nothing uploaded, nothing asked
  triggered manual__after-clear-091441
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    a new trigger succeeded
    ok    the new run took the edit: one upload

[lock] another container holds the run lock when the DAG starts
    ok    a second container holds the run lock
  triggered manual__lock-091452
  preflight was refused the lock and is waiting for its one retry; the lock is now let go
  run success:  preflight=success/2  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    the DAG run succeeded once the lock was free
    ok    preflight passed on Airflow's one retry
    ok    nothing was sent to the stand-in because of the wait
  and when the lock is held through both tries
    ok    a second container holds the run lock
  triggered manual__locked-out-091517
    ok    preflight failed after its two tries: the retries are bounded
  run failed:  preflight=failed/2  snapshot_inputs=upstream_failed/0  ingest_and_wait=upstream_failed/0  verify_retrieval=upstream_failed/0  draft_briefing=upstream_failed/0  run_summary=failed/1   (state/tries)
    ok    the DAG run failed
    ok    nothing was sent to the stand-in
    ok    no run of the package was left open

[queue] a second trigger while a run is under way
    ok    a second container holds the run lock
  triggered manual__queue-one-091544
  triggered manual__queue-two-091546
    ok    the second DAG run is queued while the first is running
    ok    none of the second run's tasks has started
  run success:  preflight=success/2  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    the first run finished
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    then the second ran, and finished
    ok    the second started only after the first had ended
    ok    neither sent anything: nothing had changed

[outside] a task fails without its stage ever running, in a run the ledger calls a success
  triggered manual__outside-091617
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    a run to work on: succeeded
    ok    a second container holds the run lock
    ok    draft_briefing and run_summary were cleared while another container holds the lock
  run failed:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=failed/3  run_summary=failed/2   (state/tries)
    ok    the DAG run is failed
    ok    run_summary failed the run because a stage's task had failed
    ok    the ledger itself still says no_change: the failure was Airflow's to report, and it did
    ok    nothing was sent to the stand-in

[backstop] the ingest stage hangs past Airflow's own time limit and is killed
  edited travel-policy.md
  Airflow's limit on ingest_and_wait is now 9 s (the stage's own deadline is 20 s)
  triggered manual__backstop-091729
  run failed:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=failed/2  verify_retrieval=upstream_failed/0  draft_briefing=upstream_failed/0  run_summary=failed/1   (state/tries)
    ok    the DAG run failed
    ok    ingest_and_wait was killed at the limit, tried once more, and killed again
    ok    nothing downstream ran except run_summary, which fails the run
    ok    summary: incomplete, and it says the ingest stage never reported
    ok    the job id is still in the ledger (6)
    ok    one upload in all: the second try waited on the same job and sent nothing
    ok    the job was not cancelled on the server
  the limit is put back, the job is allowed to finish, and the DAG is triggered again
  triggered manual__after-backstop-091854
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    the next DAG run succeeded
    ok    the same job was picked up and verified
    ok    nothing was uploaded a second time

[restart] Airflow and its database are stopped and started
    ok    Airflow still has all 15 DAG runs
    ok    the ledger on its volume is unchanged
  triggered manual__after-restart-091950
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/tries)
    ok    a run after the restart: no_change
    ok    nothing was sent again

[leaks] the key, source text and the model's words, looked for where they must not be
    ok    the search does find a line that is known to be in the task logs
    ok    none of the three in 100 task and service log files
    ok    Airflow's whole metadata database was dumped (303,913 characters) and holds the runs and their XComs
    ok    the stand-in's app key: nowhere in the metadata database (XCom, runs, logs, rendered fields)
    ok    the sample source's marker: nowhere in the metadata database (XCom, runs, logs, rendered fields)
    ok    the model's words: nowhere in the metadata database (XCom, runs, logs, rendered fields)
    ok    the containers' own output was read (476,956 characters)
    ok    the stand-in's app key: not in any container's output
    ok    the sample source's marker: not in any container's output
    ok    the model's words: not in any container's output
    ok    POSTGRES_PASSWORD: not in any container's output
    ok    AIRFLOW_ADMIN_PASSWORD: not in any container's output
    ok    AIRFLOW_JWT_SECRET: not in any container's output
    ok    AIRFLOW_FERNET_KEY: not in any container's output
    ok    AIRFLOW_API_SECRET_KEY: not in any container's output
    ok    the app key is not in any Airflow container's environment or configuration
    ok    the key is in none of the 86 files of the state volume

all checks passed
drive exit 0
```

What that run shows, step by step:

| Step | Shows |
| --- | --- |
| first | The gate's run: manually triggered, six tasks, artifacts on the volume, a draft with citations, XCom holding ids and paths only |
| unchanged | A run with nothing new is a success and sends nothing |
| retry | **A recoverable failure in `draft_briefing` is retried by Airflow, and only it**: `draft_briefing` 2 tries, every other task 1, no upload repeated |
| failure | A definite refusal is not retried; later stages do not run; `run_summary` runs; the run is failed |
| deadline | A job past the stage's deadline: the job id is kept, the job is not cancelled, the run is failed as incomplete, **the command line in another container is refused (exit 5) while the DAG run is under way**, and the next run picks the same job up without a second upload |
| clear | Clearing tasks of a finished run reuses the run and its snapshot: an edit made since is not picked up until a new trigger |
| lock | The lock held by another container: one retry gets through once it is free; held through both tries, the run fails and nothing is sent |
| queue | A second trigger waits, queued, until the first run has ended |
| outside | A task that fails without its stage running, in a run the ledger calls a success, still fails the DAG run |
| backstop | **A task killed at Airflow's own time limit**: retried once, killed again, the run failed and `incomplete`; the job id still in the ledger; one upload in all; the next run resumes the same job |
| restart | Airflow and PostgreSQL stopped and started: the DAG runs and the ledger are intact, and the next run is `no_change` |
| leaks | The key, a marker from a source, and the model's words: in no task or service log, nowhere in a dump of the whole metadata database, in no container's output; Airflow's own secrets in no container's output; the key in no container's environment and in no file of the state volume. The search was first shown to find a line known to be there |

Two things came out of running it that the tests had not:

- The first version of the lock step failed, and was right to: the other container
  held the lock through both of Airflow's tries, so the run failed. The step was made
  to release the lock on the first refusal, and the held-throughout case was kept as a
  second half.
- Airflow's task state lookup (`get_task_states`) was first used on the stack, in the
  `outside` step, before a test with a stand-in context was written for it.

After this run the test stack was removed with its volumes (`down -v`), and the
untracked `standin/work` folder was deleted. Nothing of it is left running.

**6. The pilot compose file on its own** (Live Airflow; no Clio at all)

`setup_pilot.py` (without `--standin`) was run in a scratch copy of the folder: it wrote
`.env`, `config/research.toml` and `config/.env`, printed no secret, and on a second run
kept all three. Then `docker-compose.yaml` alone was started with that `.env`, an empty
key file and the example config, which names a Clio that does not exist:

```text
docker compose config --quiet           with CLIO_RESEARCH_SOURCES unset:
    required variable CLIO_RESEARCH_SOURCES is missing a value: set CLIO_RESEARCH_SOURCES in .env to the folder of approved sources
docker compose config --quiet           with no .env at all:
    required variable AIRFLOW_JWT_SECRET is missing a value: run setup_pilot.py first
docker compose up -d --build --wait
    airflow-apiserver       healthy   127.0.0.1:8280->8080/tcp
    airflow-dag-processor   healthy
    airflow-scheduler       healthy
    postgres                healthy
    airflow-init            database migrated, admin user present, pool clio_api set
pytest in the pilot image: False        clio_research 0.1.0
airflow dags list-import-errors         No data found
airflow dags list                       clio_research ... paused
cli preflight   (no key yet)            config: no app key: set CLIO_RESEARCH_APP_KEY ...            exit 2
cli preflight   (a made-up key)         preflight failed: could not connect to clio.example (gaierror) exit 1
cli run --dry-run                       lists the one sample file; preflight "failed"                exit 1
cli status                              {"runs": [], "sources": []}                                  exit 0
GET /api/v2/dags with no login          401
docker compose down -v                  three volumes and the network removed
```

So the stack an operator would start does start, with the image that carries no test
code, and says plainly what is missing until it is configured. The first version of
`setup_pilot.py` wrote a placeholder for the sources folder, which Compose read as a
volume name and reported confusingly; it now leaves the setting empty so that the
message above is what an operator sees.

**7. Clio's own tests, with the integration's beside them**

```text
python -m pytest integrations tests/test_api_v1.py tests/test_enterprise_hosting.py tests/test_clio_cli.py -q -p no:cacheprovider
```

Result: **306 passed in 132.28s**: 153 integration tests and the same 153 of Clio's. The
DAG's own tests are under `integrations/` too; where Airflow is not installed they are
not collected, by design. Clio's whole suite was not run again; no file of Clio's has
changed since the run recorded under phase 2.

### The phase 5 acceptance checks (brief, section 7)

| Check | Result | Kind |
| --- | --- | --- |
| (a) The DAG imports with no network call and shows six tasks | Passed, in the image and on the stack (no import errors) | Fixture, and Live Airflow |
| (b) A real, manually triggered run finishes against the test collection with artifacts on the volume | **Against the stand-in: passed. Against a real Clio: NOT VERIFIED, blocked** | Live Airflow, stand-in Clio |
| (c) A forced failure in `draft_briefing` is retried without `ingest_and_wait` running again | Passed (step `retry`) | Live Airflow, stand-in Clio |
| (d) `run_summary` runs after an upstream failure and the DAG run is still failed | Passed (steps `failure`, `backstop`, `outside`) | Live Airflow, stand-in Clio |
| (e) No schedule, catch-up off, one active run | Passed: the DAG's own record through the API, and a second trigger seen queued (step `queue`) | Live Airflow |
| (f) XCom holds only ids and paths | Passed: every XCom of a run read back through the API, and the whole database dumped and searched | Live Airflow, stand-in Clio |

From the plan's own list for this phase:

| Asked for | Result |
| --- | --- |
| A supported, pinned combination, isolated from Clio | Done; the image and its digests are above |
| A PostgreSQL metadata database, persistent ledger, artifact and log storage | Three named volumes; step `restart` |
| A loopback-only authenticated UI, health checks | `127.0.0.1` only; a request with no login answered 401; all services healthy |
| An untracked secret setup and a sample config without secrets | `setup_pilot.py`, `.env.example`, `research.example.toml`; item 6 |
| A fully interpolated Compose configuration was not printed | Only `docker compose config --no-interpolate --services` was run |
| The summary reads persisted stage outcomes | It is written from the ledger |
| Model failures must not rerun uploads | Steps `retry`; the DAG test with a rejected briefing |
| A no-change run may skip the briefing without failing | Steps `unchanged`; the DAG test with the briefing off |
| A dedicated pool; the ledger's lock shared by CLI and DAG | Pool `clio_api` seen on the four tasks; steps `deadline`, `lock` |
| A run-to-snapshot binding that survives clearing a task | Step `clear` |
| Secrets resolved at task time; no API call during parsing | The structure test; the key is in no environment |
| Bounded retries and timeouts that do not multiply | Section 12.5 of the brief; steps `retry`, `lock`, `backstop` |
| An ingestion timeout preserves the job id and resumes | Steps `deadline` (the stage's own deadline) and `backstop` (Airflow's limit) |
| No recurring schedule | `schedule=None`; "Never, external triggers only" in Airflow's record |
| Existing Clio containers not disturbed | The before and after lines above |

### Not verified

Everything listed under phases 2, 3 and 4 still stands, except the two items marked
below as now checked. In addition:

| Item | Why it matters |
| --- | --- |
| **Any DAG run against a real Clio** | The gate asks for it. Every run here met the stand-in |
| `/api/v1` from a container to a Clio on this machine | Only `/readyz` was read. A loopback Clio may refuse another host name on other routes, and plain `http` to `host.docker.internal` has to be allowed in the config |
| A Clio served over `https` with a private CA, from inside the container | `ca_file` is read from beside the config. Never exercised |
| A DAG run on the pilot compose file by itself | It was started alone and behaves as described (item 6 above), but no DAG run was triggered on it: with no Clio to reach there was nothing for one to show. Every DAG run used the test overlay as well |
| A real source folder mounted from Windows | The sample folder was mounted that way and read correctly. Large folders and unusual file names were not tried |
| How long real indexing takes against the limits | The stage's deadline (30 minutes) and Airflow's (4 hours) have met only the stand-in |
| A run interrupted by restarting the scheduler in the middle of a task | The restart step stops the stack between runs. Killing a task at its limit is covered (`backstop`); killing the scheduler under a running task is not |
| Disk growth | Logs, snapshots and old runs are never pruned. Not measured |
| The UI itself in a browser | Every action went through the API the UI uses. No page was looked at |
| Linux as the host | Docker Desktop on Windows only. `host-gateway` is set for Linux and untested there |
| Upgrading Airflow | One version, pinned |

Now checked, where earlier phases said "not verified":

| Item | Now |
| --- | --- |
| The lock on Linux | The lock tests pass in the Linux image, and the lock was seen to hold between two containers sharing the volume |
| The owner-only state folder on Linux | The volume's folder is `airflow:root`, mode 700 |

### Limitations

- A pilot setup on one machine. It is not hardened, not highly available, and its UI
  must stay on the loopback address.
- The admin password is passed to `airflow users create` as an argument by the official
  image's own start-up script, inside the init container. It was not found in any
  container's output.
- Airflow's secrets are in the containers' environment (that is how Airflow takes
  them), so anyone who can run `docker inspect` on this machine can read them. The Clio
  app key is not among them.
- The DAG and the package are baked into the image. A change to either needs
  `docker compose build` and `up -d`.
- One retry by Airflow, and only for a failure in passing or a held lock. A Clio outage
  longer than the client's tries plus one retry fails the run; the next trigger carries on.
- A task killed at Airflow's limit holds its pool slot for up to twice the limit plus
  the retry delay before the run fails.
- A DAG run deleted or marked failed before its summary ran leaves the package's run
  open, and the next trigger is refused until a person runs `abandon`.
- Clearing a task of an older run, after newer runs exist, is refused by design.
- The stand-in keeps everything in memory. It is a test double, and a stack built on it
  proves nothing about Clio.
- No alert is sent when a run fails. Someone has to look at the UI.
- The limitations of phases 2 to 4 are unchanged.

### Next gate

Review of phase 5. Phase 6 is the review, the pilot and the handover: an independent
review, the eleven pilot cases each labelled by kind of evidence, the completed runbook
with a demonstrated stop and restore, and a ready or not-ready decision.

The pilot in phase 6 needs what every live test has needed: a Clio address, a dedicated
test collection, an app key for it in `config/.env`, a folder of nonsensitive sources,
and for a real briefing, confirmation that the deployment's model may read them. With
those, the first step is the command in `airflow/README.md` under "Run it". Without
them, phase 6 can still do the review and the runbook, and its decision can only be
NOT VERIFIED.

Phase 6 starts only after this review.

## Phase 6: review, pilot and handover

Date: 2026-12-01. Same worktree, still from `1030e53`. **Nothing is committed.**

### The decision

**NOT READY: the gate is NOT VERIFIED.** The plan asks for a pilot "with a small
operator-approved corpus and a dedicated test collection" and "a real usable briefing".
No Clio address, collection, app key, source folder or model authorisation has been
supplied in any phase, so no such pilot was run. Nothing in this phase changes that.

What is in hand instead, each labelled as what it is:

| The gate asks for | In hand | Kind |
| --- | --- | --- |
| Tests and review evidence | An independent review (39 numbered findings); 31 fixed with a test written first, 3 fixed in part, 5 recorded and left; every fix undone in turn and caught (46 of 46); three test suites passing on the final code | Fixture |
| A real usable briefing | A cited draft written by a real model from real Clio code, from four made-up sample files. **Not from an operator's corpus, and not reviewed by an operator** | Live Clio code, throwaway instance |
| Verified stop and recovery instructions | The runbook. Backup, loss of all three volumes, restore and comparison were carried out on the test stack; key rotation and recovery after a kill on real Clio code. Revoking the app and anything on Linux were not carried out | Live Airflow with the stand-in; live Clio code |
| A ready or not-ready decision | Not ready, for the reason above | |

What would change the decision: the five things section 3 of the brief lists, then the
smoke checks of the runbook (section 5) on that deployment, the pilot's cases run there,
and an operator's reading of the briefing it drafts.

### Five kinds of evidence

Phase 6 adds two kinds to the three used so far. Every result below names its kind.

| Kind | What is real | What is not |
| --- | --- | --- |
| **Fixture** | The package's code | Clio (an in-process stand-in), Airflow (in the DAG tests, `dag.test()`) |
| **Live Airflow, stand-in Clio** | Airflow 3.4.0, its scheduler, pool, retries, database and API; the package; the volumes | Clio: the stand-in server in a container |
| **Live Clio code** | Clio's own server at this worktree's commit, its indexing, search and `/api/v1`; a real model (`gemma3:4b` through Ollama on this machine); the package, from the command line on Windows | The deployment: a throwaway container made for this phase. The corpus: four made-up files. Where a case needs a fault, a proxy between the tool and Clio makes it |
| **Live Airflow and live Clio code** | Both of the above together, on the pilot's own compose file and image | The same |
| **Operator's Clio** | | **None. NOT VERIFIED** |

### The throwaway Clio, and why

The stand-in server was written by me from reading `api/v1.py`. Until this phase nothing
this tool does had met Clio's own code, and a review that only re-read my reading could
not find where the two differ. So I started a second Clio, apart from the operator's:

| | |
| --- | --- |
| Image | `clio-research-disposable:1030e53`: the `clio:local` image already on this machine, with this worktree's server code copied over `/app` (a two-line Dockerfile in scratch storage) |
| Container | `clio-research-disposable`, `127.0.0.1:8475`, volume `clio-research-disposable-data`, no env file, no secret |
| Model | `AI_PROVIDER=ollama`, `AI_MODEL=gemma3:4b`, the Ollama already running on this machine. A local model: nothing left the machine |
| Set-up | Through its own admin API, as its administrator would: one collection and one registered app (one collection, `can_write`, seven-day expiry) for each round of runs. The key went straight into an untracked `.env` in scratch storage and was never printed |
| Documents | The made-up samples under `airflow/standin/sources`, a one-page PDF written by hand, and for one case 2.3 MB of generated sentences |

This was my decision, taken because the instructions forbid touching the operator's
instance and credentials, and this touches neither. It does not stand in for the
operator's pilot and is not presented as one. The operator's `clio` container before
this phase and after it:

```text
before: id=5b921c51f26e started=2026-11-28T06:10:43Z health=healthy restarts=0
after:  id=5b921c51f26e started=2026-11-28T06:10:43Z health=healthy restarts=0
```

It was not read from, written to or restarted in this phase. The throwaway container,
its volume and its image were removed at the end (with the test stack and the pilot stack and their volumes: `docker ps -a`, `docker volume ls` and `docker network ls` show nothing of them. Four images are left, the two pulled in phase 5 and the two built).

It paid for itself at once. The first run against it failed, and the review's one
unconfirmed suspicion about search turned out true there:

| Seen only against real Clio code | Why no test had caught it |
| --- | --- |
| The briefing stage failed with "unexpected FileNotFoundError" **after the model had answered**: the answer's temporary file name was longer than Windows allows, because the state folder was 131 characters deep. The answer was lost | No test had a deep state folder |
| A document opening "What was the most that you can have?" was `not_retrievable` on every run, with nothing wrong in Clio. The proof search was the document's first four words, and Clio's keyword search drops common words | The stand-in matches by substring, so any words found it |

Both are fixed, each with a test that fails without the fix.

### Files changed

Under `integrations/research_automation/`:

| Path | Change |
| --- | --- |
| `clio_research/markdown.py` | New. Text from outside made inert before it is written into a Markdown file |
| `clio_research/briefing.py` | Citations in every form Clio's check reads; empty and malformed answers rejected; types of saved fields; the answer, file names and reasons escaped; the scope re-checked before publishing; a missing earlier draft; a saved answer that cannot be written; the files a run writes, for the path check |
| `clio_research/ingest.py` | An edit after an unproven version is sent; a passing refusal keeps the job id; copies of carried files; `absent_after_index` looked at again; a `resubmit` kept until Clio answers; a missing kept copy |
| `clio_research/stages.py` | `StateBelongsElsewhere`, `StageOutOfOrder`; the path check at the start of a run; a stage's outcome cleared when it starts; a folder that cannot be listed and clashing names fail the snapshot; `resubmit` refused during a staged run |
| `clio_research/ledger.py` | The ledger bound to a host and collection; `resubmit_used`, `staged_run_under_way`, `clear_stage`. No schema change |
| `clio_research/summary.py` | A cancelled run is `incomplete`; `missing_from_input` includes sources never proven, with `unfinished`; escaping |
| `clio_research/client.py` | A code, a request id and Clio's `detail` bounded, on one line, with the key removed |
| `clio_research/redact.py` | Handlers as well as the logger; traceback text |
| `clio_research/config.py` | The key file: UTF-8 with or without a byte order mark, `export`, a clear refusal for another encoding or an unreadable file; a key's characters; a port that is not a number |
| `clio_research/verify.py` | The proof search is made of the longest words |
| `clio_research/retrieval.py`, `artifacts.py`, `snapshot.py`, `orchestrate.py`, `cli.py` | A missing earlier report; a too-large scope by name; short temporary names, a path probe, a warning when a folder cannot be made private; unlisted folders and clashing names counted; the two new refusals as verdicts and exit codes; help text |
| `airflow/dags/clio_research_dag.py` | A comment corrected. No change in behaviour |
| `airflow/docker-compose.yaml` | The build target fixed as `runtime`; a comment on `host.docker.internal` |
| `airflow/docker-compose.standin.yaml` | Every service on the test image by one anchor; refuses to start without its env file |
| `airflow/setup_pilot.py` | Secret files restricted to the account on Windows; the test stack's marker |
| `airflow/Dockerfile` | The test target carries `setup_pilot.py` for one test |
| `airflow/standin/drive.py` | Four more steps: `empty`, `transient`, `ambiguous`, `citation` |
| `airflow/README.md`, `README.md` | Brought into line with the above |
| `RUNBOOK.md` | New |
| `.gitignore` | New. A config, key file, state or sources folder placed beside the package |
| `tests/test_ra_review_briefing.py` | New: 17 tests |
| `tests/test_ra_review_state.py` | New: 14 tests |
| `tests/test_ra_review_secrets.py` | New: 15 tests, one of them for Linux only |
| `tests/test_ra_paths.py` | New: 3 tests, two of them for Windows only |
| `tests/ra_fixture_server.py` | A test may give the exact answer, request id and error detail the server sends; a document may be seeded or forgotten through the control route |

Also changed: `docs/RESEARCH_AUTOMATION.md` (status, section 13) and this file. **No file
of Clio's own code was changed.**

### The review

Three reviewers, started together, each with the code, the brief, the plan and a list of
dimensions, and none of my conclusions. Each was told to change nothing, to start no
container, to read no `.env`, and to prefer a script that shows a defect over an
argument that there is one. Between them they wrote 27 scripts.

| Reviewer | Dimensions from the plan | Numbered findings |
| --- | --- | --- |
| Secrets | credentials and logging, scoped permissions, container isolation, storage retention | 10 (none high, 2 medium) |
| State | upload ambiguity, state and lock correctness, no-change behaviour, failure propagation, retry multiplication | 13 (1 high, 4 medium) |
| Briefing | document-scope enforcement, citation mapping, source injection boundaries | 16 (1 high, 3 medium) |

What they did **not** find, in their own words: no run reported green with an unproven
source in it, no automatic second upload of a source under the same name, no route but
the eight registered-app ones, no key in an XCom, a container's environment, the image
or a committed file.

Every numbered finding, the reviewer's own rating, and what was done. "Fixed" means a
test was written first and seen to fail.

| # | Rated | Finding | Done |
| --- | --- | --- | --- |
| T1 | high | An edited file is never uploaded if its earlier version ended `not_retrievable` | Fixed |
| B1 | high | Citations in forms Clio's own check accepts were not checked, so a source number with nothing behind it passed | Fixed |
| S1 | medium | On Windows the "owner-only" secret files are readable by every local user | Fixed |
| S2 | medium | On a Linux host the containers cannot read the key file, and the error said "no app key" | The message is fixed. The cure on Linux is in the runbook and was not run |
| T2 | medium | A passing 5xx while a job is followed makes the source `unknown`, and its job id is never asked about again | Fixed |
| T3 | medium | A sub-folder that cannot be listed is skipped in silence | Fixed |
| T4 | medium | A copy of a carried file is uploaded, then `failed` on every later run | Fixed |
| T5 | medium | A run stopped with Ctrl-C after its sources were proven is recorded `succeeded` | Fixed |
| B2 | medium | The model's answer is written into the draft as live Markdown and HTML | Fixed |
| B3 | medium | A non-answer that arrives as HTTP 200 is published as a complete draft | In part: an empty answer is rejected. Clio's "couldn't settle on a final answer" text cannot be told from an answer, so an uncited answer now says how many sources came back, and the draft counts them at the top |
| B4 | medium-low | Only a recorded "unmet" blocks the briefing; a failed or never-run verify stage does not, when stages are taken one at a time | Fixed |
| B5 | medium-low | The "wording aimed at an AI" flag is lost when Clio serves the answer from its cache | Not changed: it is in Clio. The draft now says which answers were cached, and what that means |
| B6 | low-medium | Nothing binds a state folder to its collection or host | Fixed |
| T6 | low-medium | A source removed before it was ever proven is not reported | Fixed |
| S5 | low-medium | The test overlay started without its env file runs on the pilot's config and key | Fixed |
| S3 | low | Text chosen by the server is saved whole, with no redaction and no bound | Fixed |
| S4 | low | The log filter covers less than its comments say | Fixed, and the comments now say what it does not cover (an encoded copy of the key) |
| S6 | low | A state folder beside the package is not ignored by git | Fixed |
| S7 | low | Nothing is pruned, and a kept copy removed mid-run is reported as a lost answer | In part: the second is fixed. There is still no pruning; the runbook says what may be cleared, and a test shows that clearing kept copies between runs does no harm |
| S8 | low | A failed `chmod` on the state folder is ignored silently | Fixed: a warning |
| S9 | low | A badly formed key or key file escapes as a traceback | Fixed |
| S10 | low | The same-machine advice does not work on Linux with Clio's default binding | Not changed. The README, the compose file and the runbook now say so |
| T7 | low | A person's `resubmit` is used up by an upload Clio did not take | Fixed |
| T8 | low | `absent_after_index` is carried forward without looking again | Fixed |
| T9 | low | A stage run again and killed leaves its earlier "ok" on record | Fixed |
| T10 | low | `resubmit` is accepted between two stages of a run Airflow is driving | Fixed |
| T11 | low | The ingest stage has no bound on its total time | Not changed. Recorded in the brief (13.4) and the DAG's comment |
| T12 | low | Two names differing only in Unicode normalisation fail every run opaquely | Fixed |
| T13 | low | A failing source is verified twice; `status` needs write access | Not changed. Recorded |
| B7 | low | File names reach `briefing.md` and `summary.md` unescaped | Fixed |
| B8 | low | A page number from the response is copied into a table cell | Fixed |
| B9 | low | An error code is used whole, with no bound | Fixed (with S3) |
| B10 | low | Two returned sources with the same number hide the first from the scope check | Fixed |
| B11 | low | An answer the checker cannot process fails the stage on every run, and each run asks again | Fixed |
| B12 | low | The scope is checked against the listing once, before the first question | Fixed |
| B13 | low | After a draft cut short, an unchanged run puts every question again | Not changed. The README no longer says an unchanged run never asks |
| B14 | low | Too many documents fails a retrieval check unclearly, and counts an ask that was never sent | Fixed |
| B15 | low | A reused draft can point at a file that no longer exists | Fixed, and the same for a reused retrieval report |
| B16 | | A deep state folder on Windows loses a paid answer | Fixed. Found in the live run before the reviewer reported it |

Of the reviewers' unconfirmed suspicions, one was then confirmed against real Clio code
and fixed (the proof search made of common words). The rest are listed in the brief,
section 13.4, with the two that concern Clio itself in 13.5.

The reviewers also listed 31 places where a document or a comment claimed more than the
code did. Each is now either true or corrected: the brief's section 13.3 has the table.

### Commands and results

All on the final code, after the last fix. Earlier runs of the same commands during the
phase are not counted.

**1. The package's tests** (Fixture; Windows, Python 3.12.10)

```bash
venv/Scripts/python.exe -m pytest integrations/research_automation/tests tests/test_api_v1.py \
    tests/test_enterprise_hosting.py tests/test_clio_cli.py -q -p no:cacheprovider -p no:randomly
```

Result: **354 passed, 1 skipped in 222.03s**: 201 of the integration's 202 tests (the one
skipped is for Linux) and the same 153 of Clio's as in phases 2 to 5. Clio's whole suite
was not run again; no file of Clio's has changed. No test failed before these changes
that fails now, and none was removed: the 153 of phase 5 still pass, and 49 are new.

46 of the 49 were seen to fail before their fix. Most were written in three batches
(briefing, state, credentials) and not one at a time: 16, 14 and 13 failures were read
before any of the code for that batch was written, and the three path tests and one for
a missing retrieval report singly. Three were not, and say so here:

- `test_what_clio_said_about_a_refused_upload_is_kept_without_the_key` replaced a test
  that item 4 showed was not testing its fix. It was then seen to fail with the fix undone.
- `test_kept_copies_cleared_between_runs_do_no_harm` records how the tool already
  behaved, for the runbook. No fix belongs to it.
- The Linux-only test of the `chmod` warning could first run in the image, after its code.

**2. The same tests on Linux** (Fixture; inside the test image, Python 3.12.16)

```bash
docker run --rm --network none --entrypoint python clio-research-airflow:3.4.0-test \
    -m pytest /opt/clio-research/tests -q -p no:cacheprovider
```

Result: **200 passed, 2 skipped in 107.52s**. The two skipped are the Windows path tests.

**3. The DAG's tests** (Fixture; real Airflow 3.4.0 code under `dag.test()`)

```bash
docker run --rm --network none --entrypoint python clio-research-airflow:3.4.0-test \
    /opt/clio-research/airflow-tests/run_in_image.py
```

Result: **23 passed in 25.38s**. Unchanged from phase 5: the DAG's behaviour did not change.

**4. Each fix undone in turn** (Fixture)

`ra_mutate6.py` (scratch storage) copies the integration, undoes one fix with a one-line
change, and runs the test file that should notice. On a copy, so that nothing reading
the real files ever sees a broken one.

Result: **46 of 46 caught.** A rehearsal on the day caught 44 of 45: the test for "the
key is taken out of what Clio said" passed with the fix undone, because it looked at a
failure that never carries that text. It was rewritten to look at a refused upload,
which does, and the guard is now caught.

```text
caught  B01 citation groups and case are read  <- test_an_answer_whose_only_citation_names_no_source_is_rejected_not_called_uncited
caught  B02 an absurd number is a missing citation  <- test_a_marker_with_absurdly_many_digits_is_a_missing_citation_and_is_not_asked_about_again
caught  B03 an empty answer is rejected  <- test_an_empty_answer_is_rejected - K...
caught  B04 every returned source is checked against the scope  <- test_two_returned_sources_under_one_number_cannot_hide_a_document_from_outside
caught  B05 the answer is written as plain text  <- test_the_models_answer_cannot_put_live_markdown_or_html_in_the_draft
caught  B06 a source id cannot close its code span (draft)  <- test_a_file_name_cannot_break_out_of_where_it_is_shown
caught  B07 a source id cannot close its code span (summary)  <- test_a_file_name_cannot_break_out_of_where_it_is_shown
caught  B08 a page number is a number or nothing  <- test_a_page_number_that_is_not_a_number_is_dropped
caught  B09 the scope is looked at again before publishing  <- test_a_document_replaced_while_the_questions_are_put_stops_the_draft
caught  B10 a draft that is gone is not pointed to  <- test_an_earlier_draft_that_is_gone_is_not_pointed_to
caught  B11 too many documents fails a check by name  <- test_more_documents_than_one_request_takes_fails_a_retrieval_check_by_name
caught  B12 a stage waits for the ones before it  <- test_a_stage_is_refused_while_an_earlier_one_has_not_run
caught  B13 a state folder belongs to one collection  <- test_a_state_folder_is_not_taken_over_by_another_collection_or_host
caught  B14 the uncited answer says how many sources came back  <- test_an_uncited_answer_is_shown_for_what_it_is
caught  B15 a retrieval report that is gone is made again  <- test_an_earlier_retrieval_report_that_is_gone_is_made_again
caught  P01 a state folder too deep is refused at the start  <- test_a_state_folder_too_deep_for_a_run_is_refused_before_anything_is_sent
caught  P02 temporary names are short  <- test_a_state_folder_as_deep_as_the_one_that_failed_now_ends_with_a_briefing
caught  P03 an answer that cannot be saved says so  <- test_an_answer_that_cannot_be_saved_fails_the_stage_and_says_so
caught  S01 an edit is sent after an unreadable version  <- test_an_edited_file_is_sent_although_its_last_version_could_not_be_read_back
caught  S02 the probe is made of the longer words  <- test_a_document_that_opens_with_common_words_is_still_proven_by_its_rarer_ones
caught  S03 a passing refusal of a poll keeps the job  <- test_a_passing_refusal_while_a_job_is_followed_does_not_lose_the_job[/jobs/1-job_failed-job_failed]
caught  S04 a passing refusal after the job ended keeps the job  <- test_a_passing_refusal_while_a_job_is_followed_does_not_lose_the_job[/documents-absent-absent_after_in
caught  S05 a vanished job is named as that  <- test_a_job_that_no_longer_exists_is_still_left_for_a_person
caught  S06 a carried upload holds its bytes against a copy  <- test_a_copy_is_not_uploaded_when_the_file_it_copies_is_carried_from_an_earlier_run
caught  S07 a resend request outlives an upload not taken  <- test_a_request_to_send_again_survives_an_upload_clio_did_not_take
caught  S08 no resend is taken between the stages of a live run  <- test_a_resend_cannot_be_asked_for_between_the_stages_of_a_run_under_way
caught  S09 a run stopped by hand is not a success  <- test_a_run_stopped_by_hand_is_not_recorded_as_a_success
caught  S10 a folder that cannot be listed fails the snapshot  <- test_a_folder_that_cannot_be_listed_fails_the_snapshot
caught  S11 a file gone before it was proven is reported  <- test_a_file_taken_away_before_it_was_proven_is_still_reported
caught  S12 two spellings of one name are refused by name  <- test_two_names_that_are_one_name_once_normalised_are_refused_by_name
caught  S13 a document listed later is noticed  <- test_a_document_held_back_and_later_released_is_noticed
caught  S14 a stage started again has not ended yet  <- test_a_stage_killed_on_its_second_pass_does_not_leave_its_first_pass_on_record
caught  K01 the key is taken out of a code  <- test_a_server_that_echoes_the_key_does_not_get_it_kept[request_id]
caught  K02 a code is cut to length  <- test_an_error_code_is_kept_short_and_on_one_line
caught  K03 the key is taken out of what Clio said  <- test_what_clio_said_about_a_refused_upload_is_kept_without_the_key
caught  K04 the key is taken out of a request id  <- test_a_server_that_echoes_the_key_does_not_get_it_kept[request_id]
caught  K05 child loggers are covered  <- test_the_key_is_scrubbed_from_child_loggers_and_from_tracebacks
caught  K06 tracebacks are covered  <- test_the_key_is_scrubbed_from_child_loggers_and_from_tracebacks
caught  K07 a key file that is not UTF-8 is named as that  <- test_a_key_file_written_by_windows_powershell_is_refused_with_the_reason
caught  K08 a byte order mark is accepted  <- test_a_key_file_with_a_byte_order_mark_or_an_export_is_read[\ufeffCLIO_RESEARCH_APP_KEY={key}\n]
caught  K09 an export prefix is accepted  <- test_a_key_file_with_a_byte_order_mark_or_an_export_is_read[export CLIO_RESEARCH_APP_KEY='{key}'\n]
caught  K10 an unreadable key file is not called missing  <- test_a_key_file_that_is_there_and_cannot_be_read_is_not_called_missing
caught  K11 a key no header could carry is refused  <- test_a_key_no_header_could_carry_is_refused_as_a_config_error
caught  K12 a port that is not a number is refused  <- test_an_address_whose_port_is_not_a_number_is_a_config_error
caught  K13 a kept copy that is gone is found before sending  <- test_a_kept_copy_removed_before_the_upload_fails_plainly_and_sends_nothing
caught  K14 a secret file is the owner's alone on Windows  <- test_a_secret_file_written_at_set_up_is_readable_by_its_owner_alone

0 guard(s) missed
```

The Linux-only warning and the three fixes in the compose files have no line here: the
first cannot run on this host, and the others are shown by Compose itself (item 9).

**5. The running stack, sixteen steps** (Live Airflow, stand-in Clio)

```bash
python setup_pilot.py --standin
docker compose --env-file standin/work/stack.env -f docker-compose.yaml -f docker-compose.standin.yaml up -d --build --wait
python standin/drive.py all
```

Built from nothing, on the final images. Result: **all 123 checks passed over 23 DAG runs, `drive exit 0`**. The twelve
steps of phase 5 passed again unchanged. The four new ones:

```text
[empty] an empty file, and a file Clio indexes as nothing
  triggered manual__empty-135724
  run failed:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=skipped/1  run_summary=failed/1   (state/tri…
    ok    the DAG run failed: a run with an unproven source is never green
    ok    ingest did its part, the briefing was skipped, and run_summary fails the run
    ok    summary: incomplete; the empty file is empty_local, the other absent_after_index
    ok    one upload (the file with text in it); the empty file was never sent; no question was put
  triggered manual__after-empty-135741
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    with the two files taken away the next run is green again

[transient] reads fail in passing, inside the client's own tries; no task is tried again
  edited expenses.md
  triggered manual__transient-135753
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    the DAG run succeeded
    ok    every task succeeded on its first try
    ok    the refused read was sent again by the client (two GET /me for one preflight)
    ok    one upload, sent once
    ok    summary: succeeded

[ambiguous] the stand-in takes an upload and never answers
  edited travel-policy.md
  triggered manual__ambiguous-135810
  run failed:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=skipped/1  run_summary=failed/1   (state/tri…
    ok    the DAG run failed
    ok    ingest_and_wait was not tried again: sending twice is the one thing it must not do
    ok    summary: needs_reconciliation, for that one source
    ok    the stand-in received the upload once
  the job finishes on the server; the DAG is triggered again
  triggered manual__after-ambiguous-135824
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    the next DAG run succeeded
    ok    the document was found in the listing and proven
    ok    nothing was uploaded a second time

[citation] an answer comes back citing a document from outside the approved set
  triggered manual__citation-135838 with {'regenerate': True}
  run failed:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=failed/1   (state/tri…
    ok    the DAG run failed
    ok    draft_briefing was not tried again (asking again would cost again); run_summary fails the run
    ok    summary: incomplete; the draft was rejected by name
    ok    no finished briefing exists for this run, and no XCom points at one
    ok    what was received is kept apart, headed INCOMPLETE DRAFT
    ok    none of the rejected answer is in any XCom
  triggered manual__after-citation-135852 with {'regenerate': True}
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    with the stranger gone, a regenerated draft is complete
```

**6. The pilot's cases from the command line** (Live Clio code)

`pilot_cli.py` (scratch storage) runs `python -m clio_research` as an operator would,
against the throwaway Clio, and checks each result three ways: the tool's summary, the
tool's `status`, and Clio's own listing read directly with the app's key. For the cases
that need a fault it runs a small proxy between the tool and Clio. Clio is never
tampered with.

Result: **all 72 checks passed, in twelve steps.**

```text
Pilot cases from the command line: REAL Clio code (a throwaway instance), a local model (gemma3:4b).

[initial] the first run: four sources in, a cited draft out (state folder 129 characters deep)
    ok    the collection is empty to begin with
  run 20261201T205531Z-d1fbb47d: succeeded (exit 0, 14.8 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    the run succeeded, exit 0
    ok    four sources verified
    ok    both of the operator's retrieval checks were met (one of them finds the PDF)
    ok    a complete draft was written
  rail: 'The rail fare limit is ninety euros [Source 1].' (gemma3:4b, answered)
  meals: 'Meals on a working journey are repaid up to forty euros a day, on receipts [Source 1].' (gemma3:4b, answered)
    ok    each answer cites a source, and every cited document is one of the four
  usage reported by Clio: 2 ask call(s), 2159 tokens in, 35 out
    ok    Clio lists four documents, one under each of the tool's upload names
    ok    the ledger has the same four, each with the document id Clio lists
    ok    a PDF, two Markdown files and a text file in a sub-folder among them

[unchanged] the same folder again
  run 20261201T205547Z-7bd06700: no_change (exit 0, 0.6 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    the run is no_change, exit 0
    ok    nothing was uploaded
    ok    no question was put: the earlier draft is pointed to
    ok    Clio's listing is exactly as it was

[changed] one source is edited
  edited travel-policy.md
  run 20261201T205547Z-1716bf16: succeeded (exit 0, 7.2 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    the run succeeded
    ok    one upload, three sources left as they were
    ok    Clio still lists four documents: the new version replaced the old under the same name
    ok    a new draft was written for the new set of documents
  the model's answer to the rail question: 'Staff may claim rail fares up to ninety-five euros for a single trip [Source 1].'
    ok    the rail answer cites the edited document's new id
    ok    the answer carries the edited figure (a real model read the new text)

[empty] an empty file, and a file that holds nothing to search
  run 20261201T205555Z-9d0bcbdf: incomplete (exit 3, 0.7 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=skipped
  empty.md: empty_local (None)   blank.txt: absent_after_index (None)
    ok    the run is not called a success: incomplete, exit 3
    ok    the empty file was never sent
    ok    the blank file was sent, Clio's job ended without a failure, and no document is listed for it
    ok    no briefing was drafted while a source is unproven
    ok    the four good documents are untouched
  run 20261201T205555Z-e6448053: no_change (exit 0, 0.5 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    with the two files gone the next run is clean again

[probe] a document that opens with nothing but common words (found by the review, then seen here)
  run 20261201T205556Z-23c2f6b3: succeeded (exit 0, 8.2 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    it is proven searchable (before the fix: not_retrievable, with nothing wrong in Clio)

[overlap] a second run is started while one is under way
  edited expenses.md
  first run 20261201T205604Z-5a57efb4: succeeded (exit 0)
    ok    the second run was refused with exit 5 and sent nothing
    ok    the refusal says who holds the lock
    ok    the first run was not disturbed: succeeded, one upload
    ok    Clio lists one document per name

[interrupted] the tool is killed while Clio is still indexing
  added inventory.md, 2.3 MB of made-up text, so indexing takes a while
    ok    the job id was in the ledger while the run was still going
  killed outright (no chance to tidy up) with job 40 under way
    ok    Clio's job was not cancelled by the kill
    ok    `status` shows the run left open and the job to be carried
  run 20261201T205617Z-9fc472fa: succeeded (exit 0, 203.4 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    the next run succeeded
    ok    it took up the same job and uploaded nothing
    ok    Clio lists exactly one inventory document
    ok    it is verified

[transient] reads fail in passing (a proxy between the tool and Clio answers 503)
  edited notes/meeting-rooms.txt
  run 20261201T205940Z-7b760586: succeeded (exit 0, 18.7 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
  the proxy answered 503 to: ['/api/v1/me', '/api/v1/me', '/api/v1/me']
    ok    three reads were failed by the proxy
    ok    the run still succeeded
    ok    exactly one upload reached Clio
    ok    the edited note is verified

[ambiguous] Clio takes an upload and its answer never arrives
  edited expenses.md
  run 20261201T205959Z-f6d2c04b: needs_reconciliation (exit 4, 1.0 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=stopped  verify_retrieval=ok  draft_briefing=skipped
  uploads the proxy passed to Clio: ['202 from Clio, dropped by the proxy']
  the source ended needs_reconciliation (None); run needs_reconciliation, exit 4
    ok    Clio accepted the upload (202) and the answer was dropped
    ok    the file was not sent a second time
    ok    Clio lists one expenses document, the new version
  the run did not settle it in one go; the next run is asked to
  run 20261201T210000Z-dba7f80d: succeeded (exit 0, 13.2 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    still one upload in all
    ok    the source ended verified without a second upload
    ok    the run that settled it succeeded
    ok    Clio still lists one document per name

[scope] a document the tool did not put there is in the collection
    ok    Clio lists the stranger beside the tool's documents
  run 20261201T210015Z-9ac254a6: succeeded (exit 0, 16.0 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    the run ended with a draft or a rejected one, never a silent success without checks
  the model's answer about the cafeteria: 'This is a made-up sample. Visitors may bring two guests to the canteen on Fridays [Source 1].'
  machine check: answered; citations ['cc5873022475503d']
    ok    the stranger is not in the draft's scope
    ok    no source Clio returned for the question is the stranger
    ok    the answer does not give the stranger's fact (noon)
    ok    the stranger was removed again (by this script, with the app's own delete; the tool never deletes)

[rotate] Clio's administrator rotates the app's key, with no grace period
  preflight with the old key: exit 1: preflight failed: GET /me answered 401 unauthenticated (request d1036040b862)
    ok    the old key is refused at once (401), and the tool says so
    ok    the refusal does not show the key
  run 20261201T210031Z-673c613e: failed (exit 1, 0.4 s)  preflight=failed
    ok    a run with the old key fails at preflight and sends nothing
  the new key is put in the .env beside the config; nothing else is changed or restarted
    ok    preflight passes with the new key
  run 20261201T210032Z-722490b7: no_change (exit 0, 0.5 s)  preflight=ok  snapshot_inputs=ok  ingest_and_wait=ok  verify_retrieval=ok  draft_briefing=ok
    ok    the next run carries on where the ledger left off: no_change, nothing uploaded

[leaks] the key, source text and the model's words, looked for where they must not be
    ok    no app key, current or rotated away, is in ledger (2 file(s), 122,927 bytes)
    ok    the source marker is not in ledger
    ok    the model's words are not in ledger
    ok    no app key, current or rotated away, is in summaries, manifests and retrieval reports (55 file(s), 175,466 bytes)
    ok    the source marker is not in summaries, manifests and retrieval reports
    ok    the model's words are not in summaries, manifests and retrieval reports
    ok    no app key, current or rotated away, is in everything the tool printed, in every run and command here (1 file(s), 25,434 bytes)
    ok    the source marker is not in everything the tool printed, in every run and command here
    ok    the model's words are not in everything the tool printed, in every run and command here
    ok    no app key is in any of the 101 files under the state folder
    ok    the search does find the marker where it belongs (the kept copy of the source)
    ok    and the model's words where they belong (the drafts)
    ok    the key is in no config file, only in the .env beside them

measured (wall clock, this machine):
       14.8 s   the first run: four uploads, indexing, proof, two questions (exit 0)
        0.6 s   unchanged run (exit 0)
        7.2 s   one changed source, with a new draft (exit 0)
        0.7 s   an empty and a blank source (exit 3)
        0.5 s   after the two files are taken away (exit 0)
        8.2 s   a source that opens with common words (exit 0)
      203.4 s   the run after a kill (exit 0)
       18.7 s   a run with three failed reads (exit 0)
        1.0 s   a run whose upload answer is lost (exit 4)
       13.2 s   the run after a lost answer (exit 0)
       16.0 s   a draft with a stranger in the collection (exit 0)
        0.4 s   a run with a key that was rotated away (exit 1)
        0.5 s   the first run with the new key (exit 0)

all checks passed
```

**7. A DAG run on the pilot's own compose file** (Live Airflow and live Clio code)

`setup_pilot.py` was run as the runbook says, and its three files filled in: the sources
folder, the address `http://host.docker.internal:8475` with that host allowed over plain
http, a collection made for this run, and the key. Then `docker compose build` and
`docker compose up -d --wait` on `docker-compose.yaml` alone: the image with no test code
in it, project `clio-research-airflow`, UI on `127.0.0.1:8280`.

Result: **refused at first, then every check passed.** The first request from a container was answered
`421 host_not_allowed`: a loopback Clio with no password answers to loopback names only, which is
Clio's own protection and is in its documentation (`ALLOWED_HOSTS`). Phase 5 had seen `/readyz`
answer and left `/api/v1` open; this is the answer. The throwaway Clio was started again on the same
volume with `ALLOWED_HOSTS=host.docker.internal`, as its administrator would, and the run was made.
**All 28 checks then passed, over three DAG runs.**

```text
== the pilot's own compose file: build, start ==
up and healthy after 55 s
SERVICE                 IMAGE                         STATUS                    PORTS
airflow-apiserver       clio-research-airflow:3.4.0   Up 27 seconds (healthy)   127.0.0.1:8280->8080/tcp
airflow-dag-processor   clio-research-airflow:3.4.0   Up 27 seconds (healthy)   8080/tcp
airflow-scheduler       clio-research-airflow:3.4.0   Up 27 seconds (healthy)   8080/tcp
postgres                postgres:17                   Up 54 seconds (healthy)   5432/tcp
pytest in this image: False
Real Airflow (pilot compose file, runtime image) against REAL Clio code (throwaway instance), local model.

[access] from inside the stack, before any DAG run
    FAIL  preflight from a container reached /api/v1 of the Clio on this machine as host.docker.internal
check failed: preflight from a container reached /api/v1 of the Clio on this machine as host.docker.internal
(stopped there: nothing had been triggered)

$ docker run ... -e ALLOWED_HOSTS=host.docker.internal ... (the throwaway Clio, same volume)
ready again after 3 tries, with ALLOWED_HOSTS=host.docker.internal

Real Airflow (pilot compose file, runtime image) against REAL Clio code (throwaway instance), local model.

[access] from inside the stack, before any DAG run
    ok    preflight from a container reached /api/v1 of the Clio on this machine as host.docker.internal
    ok    and printed no key
    ok    the collection is empty to begin with

[first] a manually triggered DAG run: three files in, a cited draft out
    ok    Airflow's API refuses a request with no login
    ok    the DAG arrived paused, with no schedule
    ok    unpaused by a logged-in person
  triggered manual__first-140453
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    the DAG run succeeded
  the DAG run took 22 s
    ok    six tasks, each on its first try
    ok    summary: succeeded, three sources verified
    ok    the retrieval check was met and the briefing is complete
  rail: 'Staff may claim rail fares up to ninety euros for a single trip [Source 1].' (gemma3:4b, answered)
  meals: 'Meals on a working journey are repaid up to forty euros a day, on receipts [Source 1].' (gemma3:4b, answered)
    ok    each answer cites a source, and every cited document is one of the three
    ok    Clio lists three documents, the ones the draft was limited to
    ok    each XCom holds a run id, a stage, a status and paths, and nothing else
    ok    no source text, none of the model's words and no key in any XCom

[unchanged] triggered again with nothing changed
  triggered manual__unchanged-140518
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    the DAG run succeeded
  the DAG run took 7 s
    ok    summary: no_change; no question was put
    ok    nothing was uploaded, and Clio's listing is as it was

[changed] one file is edited on the host, and the DAG is triggered
  triggered manual__changed-140528
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    the DAG run succeeded
  the DAG run took 13 s
    ok    one upload; the other two left as they were
    ok    Clio lists three documents, one of them a new version under the same name
  meals: 'Meals on a working journey are repaid up to forty-four euros a day, on receipts [Source 1].'
    ok    the new draft carries the edited figure

[leaks] the key, source text and the model's words, looked for where they must not be
    ok    the search does find a line known to be in the task logs
    ok    none of them in 19 task and service log files
    ok    Airflow's whole metadata database was dumped (96,273 characters)
    ok    none of them anywhere in the metadata database
    ok    none of them, and none of Airflow's own secrets, in the containers' output (281,596 characters)
    ok    the app key is in no Airflow container's environment or configuration
    ok    the key is in none of the 27 files of the state volume
  on disk after three runs (KiB): 276	/opt/clio-research/state 188	/opt/airflow/logs

all checks passed
```

This settles three things phase 5 left open: `/api/v1` answers a container that names
this machine `host.docker.internal` (Docker Desktop on Windows); a DAG run works on the
pilot's compose file by itself; and a key file restricted to one Windows account is
still read by the containers.

**8. Backup, loss, restore** (Live Airflow, stand-in Clio)

On the test stack, after the sixteen steps. The stand-in was left running throughout, as
a real Clio would be: it is not the integration's state. No Clio volume was touched.

```text
== 1. what is there ==
{
 "airflow_dag_runs": 23,
 "airflow_last_run_xcoms": "fd07aa0d3b486d8c",
 "airflow_log_files": "142",
 "airflow_run_states": [
  "manual__after=success",
  "manual__after=success",
  "manual__after=success",
  "manual__after=success",
  "manual__after=success",
  "manual__after=success",
  "manual__ambiguous=failed",
  "manual__backstop=failed",
  "manual__citation=failed",
  "manual__clear=success",
  "manual__deadline=failed",
  "manual__empty=failed",
  "manual__failure=failed",
  "manual__first=success",
  "manual__lock=success",
  "manual__locked=failed",
  "manual__outside=failed",
  "manual__queue=success",
  "manual__queue=success",
  "manual__resume=success",
  "manual__retry=success",
  "manual__transient=success",
  "manual__unchanged=success"
 ],
 "ledger_newest_run": "20261201T210025Z-63e08c49",
 "ledger_runs": 5,
 "ledger_sources": {
  "local:blank.txt": null,
  "local:empty.md": null,
  "local:expenses.md": "5be04c145b33d927",
  "local:notes/meeting-rooms.txt": "272d91f6c125ec7f",
  "local:travel-policy.md": "4609eb187bc8f8bc"
 },
 "state_file_count": "132",
 "state_files_sha256": "349a9c1c5807838c",
 "state_owner_and_mode": [
  "airflow:root 700",
  "airflow:root 644"
 ]
}
== 2. stop the integration (not the stand-in for Clio) ==
 Container clio-research-airflow-standin-postgres-1 Stopped 
standin-clio: Up 13 minutes (healthy)
== 3. back up its three volumes to scratch storage ==
44625 ./airflow-logs.tgz 8554601 ./postgres-data.tgz   36997 ./research-state.tgz 8636223 total   (bytes)
backup took 8 s
== 4. destroy the integration's containers and volumes ==
 Container clio-research-airflow-standin-airflow-apiserver-1 Removed 
clio-research-airflow-standin_postgres-data
clio-research-airflow-standin_airflow-logs
clio-research-airflow-standin_research-state
0
== 5. restore ==
./airflow-logs.tgz: OK
./postgres-data.tgz: OK
./research-state.tgz: OK
6
SERVICE                 STATUS
airflow-apiserver       Up 27 seconds (healthy)
airflow-dag-processor   Up 27 seconds (healthy)
airflow-scheduler       Up 27 seconds (healthy)
postgres                Up 53 seconds (healthy)
standin-clio            Up 14 minutes (healthy)
restore took 59 s
== 6. compare ==
IDENTICAL: every fact read before the backup reads the same after the restore
== 7. and it still works: a new run on the restored state ==
Stand-in test stack: real Airflow, the stand-in server in place of Clio.

[unchanged] the same folder again
  triggered manual__unchanged-140226
  run success:  preflight=success/1  snapshot_inputs=success/1  ingest_and_wait=success/1  verify_retrieval=success/1  draft_briefing=success/1  run_summary=success/1   (state/t…
    ok    the DAG run succeeded
    ok    summary: no_change
    ok    nothing was uploaded and no question was put

all checks passed
drive exit 0
```

**9. The compose files' own refusals** (Live: Compose)

```text
$ docker compose -f docker-compose.yaml -f docker-compose.standin.yaml config --quiet
  (the test overlay, with the pilot .env present and no --env-file)
error while interpolating services.standin-clio.environment.CLIO_RESEARCH_STANDIN: required variable CLIO_RESEARCH_STANDIN is missing a value: this is the test stack - start it …
exit 1

$ docker compose -f docker-compose.yaml config --quiet        (the pilot file alone, with the pilot .env)
exit 0

$ docker compose -f docker-compose.yaml config --no-interpolate        (what is built, and what is published)
      7 target: runtime
```

### The pilot's eleven cases, by kind of evidence

"CLI" is item 6, "Stack" item 5, "DAG" item 7. A fixture test is named where one covers
the case. **No case has evidence from an operator's Clio.**

| Case | Fixture | Live Airflow, stand-in | Live Clio code (CLI) | Live Airflow and live Clio code |
| --- | --- | --- | --- | --- |
| Initial ingestion | `test_ra_run.py` | Stack `first` | CLI `initial`: four files, one a PDF | DAG `first` |
| Unchanged rerun | `test_ra_repeat.py` | Stack `unchanged` | CLI `unchanged` | DAG `unchanged` |
| One changed source | `test_ra_repeat.py` | Stack `clear`, `transient` | CLI `changed`: Clio replaced the document under its name, and the model read the new text | DAG `changed` |
| One invalid or empty source | `test_ra_outcomes.py`, `test_ra_snapshot.py` | Stack `empty` | CLI `empty`: an empty file never sent; a blank one sent, indexed as nothing | Not run |
| A transient read failure | `test_ra_retries.py`, `test_ra_review_state.py` | Stack `transient`, `retry` | CLI `transient`: the 503s came from a proxy, not from Clio | Not run |
| Interrupted indexing or polling | `test_ra_recovery.py` | Stack `deadline`, `backstop` | CLI `interrupted`: the process killed outright while Clio indexed 2.3 MB | Not run |
| Ambiguous upload handling | `test_ra_recovery.py` | Stack `ambiguous` | CLI `ambiguous`: Clio answered 202, the proxy dropped it | Not run |
| Overlapping execution | `test_ra_lock.py` | Stack `lock`, `queue`, `deadline` | CLI `overlap` | Not run |
| A valid briefing | `test_ra_briefing.py` | Stack `first` (the stand-in's "model") | CLI `initial`, `changed`: a real model, made-up files | DAG `first`, `changed` |
| An out-of-scope citation rejected | `test_ra_briefing.py`, `test_ra_review_briefing.py` | Stack `citation` | **Not shown.** CLI `scope` shows the other half: with a stranger in the collection, real Clio returned nothing from it. A real server was not made to cite outside the scope, so the rejection itself has fixture and stand-in evidence only | Not run |
| No secret or source text in logs or XCom | `test_ra_safety.py`, `test_ra_review_secrets.py` | Stack `leaks` | CLI `leaks`, with a rotated key as well | DAG `leaks`: XComs, task logs, the whole metadata database, the containers' output |

### Measured runtime and usage

Wall clock on this machine (i7-8750H, Docker Desktop, the throwaway Clio and Ollama on
the same host, other work running). For scale, not a benchmark. No monetary cost is
given: the model was local.

| What | Time |
| --- | --- |
| Command line, real Clio code: the first run: four uploads, indexing, proof, two questions | 14.8 s |
| Command line, real Clio code: unchanged run | 0.6 s |
| Command line, real Clio code: one changed source, with a new draft | 7.2 s |
| Command line, real Clio code: an empty and a blank source | 0.7 s |
| Command line, real Clio code: after the two files are taken away | 0.5 s |
| Command line, real Clio code: a source that opens with common words | 8.2 s |
| Command line, real Clio code: the run after a kill | 203.4 s |
| Command line, real Clio code: a run with three failed reads | 18.7 s |
| Command line, real Clio code: a run whose upload answer is lost | 1.0 s |
| Command line, real Clio code: the run after a lost answer | 13.2 s |
| Command line, real Clio code: a draft with a stranger in the collection | 16.0 s |
| Command line, real Clio code: a run with a key that was rotated away | 0.4 s |
| Command line, real Clio code: the first run with the new key | 0.5 s |
| Airflow, real Clio code: first DAG run (three files, two questions) | 22 s |
| Airflow, real Clio code: DAG run with nothing changed | 7 s |
| Airflow, real Clio code: DAG run with one file changed and a new draft | 13 s |
| Pilot stack from `up` to healthy (images already built) | 55 s |
| Test stack, sixteen steps from nothing | about 15 minutes |
| Backup of three volumes / restore and start | 8 s / 59 s |

Usage as Clio reported it for the first draft of two questions over four small files:
2 ask calls, 2,159 tokens in, 35 out. A draft pointed to from a later run reports no calls. One answer in the first
run of all was served from Clio's answer cache, after the tool had lost it to the path
defect: Clio had kept what the tool had not.

Disk, the test stack after its sixteen steps and 24 DAG runs: the ledger and artifacts 1.1 MB, task logs 1.4 MB, Airflow's database 69 MB (its backup 8.6 MB). The pilot stack after three runs: 276 KiB of state and 188 KiB of logs. The command line's state folder after the runs of item 6, which include a 2.3 MB source kept in full: 2.8 MB. Nothing was pruned.

### Usefulness

**Not measured.** No operator has read a briefing this tool drafted, and no manual
effort was timed before or after. The two drafts quoted above answer two questions from
four files written for the purpose by the person who wrote the questions. That shows the
path works. It says nothing about whether a briefing is worth having.

### Not verified

Everything listed under phases 2 to 5 still stands, except the items marked below as now
checked. In addition, or still:

| Item | Why it matters |
| --- | --- |
| **Anything against an operator's Clio, corpus, collection or model** | The gate |
| A briefing read by a person who needs it | The plan asks for usefulness against operator-reviewed briefings |
| A capable model, a hosted model, a daily budget being spent | One small local model answered. Its failures (the fallback text, refusals, long answers, odd citation forms) were met only as fixtures |
| An out-of-scope citation coming from a real server | Fixture and stand-in only |
| The failure cases under Airflow against real Clio code | Only the first, unchanged and changed runs were made that way |
| Real file sizes and counts | The largest file was 2.3 MB and the largest folder six files |
| HTTPS, a private CA, a proxy or gateway in front of Clio | Plain http to a container on the same machine |
| Clio with an identity provider, a content policy holding documents, sensitivity labels | An open throwaway instance with none of them |
| A Linux host | Everything ran on Windows with Docker Desktop. The key file's owner and `host.docker.internal` are known to differ there |
| Revoking the app; a restore after the collection moved on | Described in the runbook, not carried out |
| Airflow's own log handling of a traceback | Could not be examined without provoking one |
| The UI in a browser | Every action went through the API |

Now checked, where earlier phases said "not verified":

| Item | Now |
| --- | --- |
| Any request against real `/api/v1` | Items 6 and 7 |
| `/api/v1` from a container to a Clio on this machine | Item 7 |
| A DAG run on the pilot compose file by itself | Item 7 |
| What Clio does with new bytes under an existing name | It replaces the document: one document per name after every edit (item 6, `changed`, `overlap`, `ambiguous`) |
| A real PDF | One hand-written page, indexed, found by a retrieval check and cited |
| A file that holds nothing to search | A completed job and no document, as commit `1030e53` intends (item 6, `empty`) |
| Backup and restore of the volumes | Item 8 |

### Limitations

Those of phases 2 to 5 stand, less what the tables above removed. Added in this phase:
the brief's section 13.4 lists twelve things found and left as they are. The three that
matter most to an operator:

- Nobody is told when a run fails, and nothing is pruned.
- After a draft is cut short, every later run asks the questions again until one
  completes or is rejected.
- A very large folder is ended by Airflow's time limit, not by the tool.

### A schedule

None is enabled, and none was. The runbook's section 12 proposes one for after the
pilot: once a day on working days, catch-up off, one active run, and only once someone
is told when a run is red.

### After the phase: the merge, and what GitHub's runners showed

Date: 2026-12-01, after the decision above. Nothing here changes it.

At the operator's instruction the work was committed, rebased onto master (`974aa21`),
merged by fast-forward as `2aabcbb` and pushed. A later instruction asked for the local
Clio and the published images to be brought up to master.

| Check | Where | Result |
| --- | --- | --- |
| The whole repository's suite, as CI runs it, on the branch before the merge | Windows | 3,801 passed, 63 skipped, **2 failed**: `tests/test_git_sources.py`, two lost-clone tests, `PermissionError` on read-only git objects. Recorded in earlier sessions as failing on Windows without this work; not run again on a clean master that day |
| Integration and contract tests on the rebased commit | Windows | 407 passed, the same 2 failed |
| The integration's tests from master's own checkout, which has Windows line endings | Windows | 201 passed, 1 skipped |
| Both images rebuilt from that checkout; the DAG's tests and the package's tests in the test image | Linux in Docker | 23 passed; 200 passed, 2 skipped |
| **Tests on GitHub for `2aabcbb`** (run 46751547286), and again when rerun | GitHub, Linux, Python 3.13 | **Failed twice**: 3,886 passed, 1 failed |
| Tests on GitHub for the commit before, `974aa21`, rerun the same hour | GitHub | Passed: 3,687 passed |
| Tests on GitHub for the fix, `4d08847` (run 46758029059) | GitHub | Passed: 3,687 passed, 13 skipped, then the integration's suite as a step of its own, 200 passed, 2 skipped |

**The merge broke one of Clio's own tests on GitHub, and I had told the operator it
would not.** Before the merge I reported that CI "collects it without trouble" and that
the cost was two minutes. Collection was fine. Running was not: a bare `pytest` put the
integration's 200 tests ahead of Clio's in one process, and
`tests/test_collection_bundle.py::test_import_with_no_model_at_all_lands_for_keyword_search`
then failed in two runs out of two. That test loads an embedding model on a new thread
and waits zero seconds for it, twice; its second attempt lost. The commit before still
passed when run again, so it was the merge and not the runner.

What was ruled out, and what was not found:

- The integration's tests leave no thread alive at the end of their run (a pytest plugin
  listed them: none) and no process (every process in a Linux container, listed from
  `/proc` after the run: none but the shell).
- The failure did not reproduce on Windows, nor in a Linux container with the
  integration's tests run first in the same process (Python 3.12; GitHub runs 3.13).
- **Why the extra tests tip that race was not found.** The zero-second wait is in Clio's
  test and can still lose on a busy runner for other reasons.

The fix (`4d08847`) does not depend on knowing: `pytest.ini` at the root names `tests/`
as what a bare `pytest` runs, which is the set it ran before the integration existed
(3,713 collected on Windows either way), and the workflow runs
`integrations/research_automation/tests` as a step of its own. This was the first time
the integration's tests ran on GitHub's runners.

Then, in order:

- The local `clio:local` image was rebuilt from master and the operator's `clio`
  container recreated on it: healthy, `/readyz` 200, its seven collection folders in
  place. No collection was opened to check its contents. Uncommitted edits by another
  session appeared in the checkout minutes after that build; the image holds committed
  code only (the hash of `api/chat.py` in the container is that of the commit).
- `v1.12.1` was tagged on `4d08847` once its Tests run was green. The release is the two
  Clio commits since `v1.12.0`; its notes say the integration is in the repository, in no
  image, and NOT VERIFIED. Publish run 46759300970: four variants, four `SMOKE OK`;
  `latest`, `slim`, `bge` and `bge-slim` each labelled 1.12.1 at `4d08847`. The Dockerfile
  is unchanged since `v1.12.0`, so nothing was run under Apptainer, and the published
  images were not pulled and run by hand.

### Next gate

There is no phase 7. What remains is the operator's: supply the deployment, the
collection, the key, the folder and the model's authorisation; run the runbook's smoke
checks there; read the briefing; decide. Until then the integration is **NOT VERIFIED**.
