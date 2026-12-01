# Research automation: implementation brief

Status: **all six phases done; NOT READY, because the pilot's gate is NOT VERIFIED.**
Ingestion, repeat runs, recovery, retrieval checks, the cited briefing draft and an
optional Airflow DAG exist in `integrations/research_automation/`, with a runbook. In
phase 6 the whole of it was reviewed independently, the review's findings were fixed,
and it was run against Clio's own server code and a real model for the first time: in
a throwaway instance made for the purpose, with made-up files.
**It has never been run against an operator's Clio, corpus, collection or model.** That
is what the gate asks for, and it is blocked until the values in section 3 are
supplied, as it has been since phase 2.
This brief is the contract phases 2 to 6 built against;
[RESEARCH_AUTOMATION_EVIDENCE.md](RESEARCH_AUTOMATION_EVIDENCE.md) records what was
actually run and seen. The plan it implements is
[prompts/AIRFLOW_CLIO_AUTOMATION_PLAN.md](prompts/AIRFLOW_CLIO_AUTOMATION_PLAN.md).
Sections 9 to 13 list what phases 2 to 6 built and where that differs from the
design below. Where they disagree with an earlier section, they are the ones to believe:
**section 13.3 is a table of what the earlier sections get wrong.**

Everything under "What the API does" was read from the code at commit `1030e53` and is
cited by file and line. In phase 6 the routes this tool uses were exercised against that
code running in a throwaway instance; the rest was not.
Where a behaviour is an implementation detail and not part of the published contract,
it says so, and the design does not depend on it without a check.

## 1. What is being built

One workflow, for one dedicated test collection:

```text
preflight → snapshot_inputs → ingest_and_wait → verify_retrieval → draft_briefing
                                                      └──────→ run_summary
```

An operator-chosen local folder of PDF, Markdown and text files is the only connector.
Runs are started by hand. Output is local Markdown and JSON. The same Python stages run
from a command line (phases 2 to 4) and later from an Airflow DAG (phase 5).

Out of scope for this release: URL fetching, crawling, deleting anything in Clio,
publishing, email, schedules, frontend changes, more than one collection.

Clio already has a folder sync of its own (`POST /documents/sync-folder`, watched
sources in `services/source_watcher.py`). It is not reused here on purpose: it reads
folders on the *server's* filesystem, belongs to the web app's API, and is closed to a
registered app's credential. This integration is a client of `/api/v1` and nothing else.

## 2. What the API does

Base path `/api/v1`, contract version `1.0.0` (`api/v1.py:37`). The machine-readable
description is `docs/api/openapi-v1.json`; `tests/test_api_v1.py:717` fails when the
live API differs from it.

### 2.1 Authentication and reach

- `Authorization: Bearer <credential>`, where the credential is an app key (prefix
  `clio_app_`, `services/api_apps.py:41`) or an IdP client-credentials token for a
  registered subject. Nothing else opens `/api/v1`, on any deployment, including one with
  no authentication (`main.py:683-710`).
- The key is shown once at registration and only its hash is stored (`docs/APP_API.md`).
- An app reaches only the collections an admin granted. Any other collection answers 404
  `collection_not_found`, the same as a missing one (`api/v1.py:123-130`).
- Writing needs `can_write`. Without it an upload answers 403 `insufficient_scope`
  (`api/v1.py:133-136`).
- An app can add, replace and remove documents. It cannot re-index, reconfigure, share or
  delete a collection, and has no route to cancel a job or list jobs.
- A credential that does not verify is counted against the caller's address, and an
  address out of attempts is refused before any credential is checked
  (`main.py:625-628`, `main.py:731-735`). **A 401 is therefore never retried.**
- A collection holding data marked local only refuses an upload from an app with 403
  `external_service_blocked` (`api/deps.py:196` through `stage_uploads`;
  `services/data_controls.py:86`, `:433-445`). How the read routes answer for such a
  collection was not traced. This code is not in the error table of `docs/APP_API.md`.

### 2.2 The routes this integration uses

| Purpose | Route | Notes |
| --- | --- | --- |
| Who am I | `GET /me` | `name`, `collections[]`, `can_write`, `expires_at`, `budgets{search_per_minute, ask_per_minute, other_per_minute}` (0 is unlimited), `contract_version` |
| Collections | `GET /collections` | `collection_id`, `name`, `description`, `document_count`, `newest_upload`, `sensitivity` |
| Upload | `POST /collections/{id}/documents` | Multipart, field `files`, 1 to 100 files (`api/v1.py:41`). Answers 202 |
| Job | `GET /jobs/{job_id}` | `job_id` is an integer, 1 or more |
| List | `GET /collections/{id}/documents` | `limit` 1 to 500 (default 100), `offset`, `name_contains`, `file_type`, `sort` |
| One document | `GET /collections/{id}/documents/{document_id}` | Details |
| Text | `GET /collections/{id}/documents/{document_id}/text` | `page_number`, `max_chars` 500 to 200,000 (default 40,000) |
| Search | `POST /collections/{id}/search` | Body below |
| Ask | `POST /collections/{id}/ask` | Body below |

`DELETE /collections/{id}/documents/{document_id}` exists. **This integration never calls it.**

Request bodies refuse unknown fields (`extra="forbid"`), so a misspelt option is a 422.

**Upload, 202** (`UploadAccepted`, `api/v1.py:326-331`):
`job_id`, `collection_id`, `status`, `accepted_files`, `refused_files[{filename, error}]`.
A file can be refused at this point for an unsupported type, for its size, or for an
unusable name (`api/documents.py:486-514`). If nothing is acceptable the answer is 400
`no_acceptable_files`, and no job exists.

**Job** (`Job`, `api/v1.py:334-345`): `job_id`, `collection_id`, `status` (`pending`,
`running`, `completed`, `failed`, `cancelled`), `phase`, `processed_files`, `total_files`,
`progress_percent`, `failed_files[]`, `error`, `started_at`, `completed_at`.

- The schema types `failed_files` entries only as objects. In the code each carries
  `filename`, `error`, `reason`, `fix`, and sometimes `retry` and `code`
  (`services/upload_service.py:2027-2036`). Treat every key but `filename` as optional.
- The job's `summary` (which holds `document_ids` and `nothing_to_index`) is **not** in
  this response: the response model drops it. So a job never tells an app which
  document id a file became, nor that a file held nothing to search.
- An app can read any job in a collection it was granted, not only its own
  (`services/mcp_server.py:4578-4585`).

**List** (`DocumentList`): `collection_id`, `corpus_version`, `total_matching`, `returned`,
`offset`, `next_offset` (null on the last page), `documents[{document_id, filename,
file_type, bytes, pages, chunks, uploaded, sensitivity}]`. `name_contains` is a
case-insensitive substring match, not an exact one.

**Text** (`DocumentText`): `total_chunks_in_document`, `chunks[{chunk_id, page_number,
chunk_index, text, instruction_text}]`, `total_chars`, `truncated`. Chunks overlap.

**Search request**: `query` (1 to 10,000 characters), `top_k` (1 to 20, default 8), `mode`
(`auto`, `semantic`, `keyword`, `hybrid`), `filters{document_ids (at most 1,000),
filenames, source_formats, date_from, date_to, include_superseded}`.
**Response**: `corpus_version`, `total_results`, `results[{rank, document_id, chunk_id,
filename, page_number, similarity_score, excerpt, source_format, sensitivity,
instruction_text, superseded_by}]`, `structured_tables[]`. Excerpts are at most 2,000
characters for an app (`services/mcp_server.py:5390`).

**Ask request**: `question` (1 to 10,000), `depth` (`quick` default, `deep`), `top_k`,
`document_ids` (at most 1,000), `use_cache` (default true).
**Response**: `answer`, `sources[{n, document_id, filename, page_number, excerpt,
sensitivity, instruction_text}]`, `depth`, `cached`, `model`, `usage{input_tokens,
output_tokens}`, `corpus_version`. The answer cites `[Source N]`, matching `sources[].n`.
`sources[].document_id` may be null.

> **An empty `document_ids` list means the whole collection.** Search drops an empty
> list and runs unfiltered (`services/mcp_server.py:1037-1039`, `:1056`). Ask turns an
> empty list into "no selection" (`services/mcp_server.py:4098`). The client must refuse
> to send a scoped request with an empty list.

### 2.3 Errors

Every error is `{"detail": ..., "code": ...}`; branch on `code`.

| Status | `code` | Client's response |
| --- | --- | --- |
| 400 | `bad_request`, `too_many_files`, `no_acceptable_files` | Not retried. Report |
| 401 | `unauthenticated` | Not retried. Stop the run |
| 403 | `insufficient_scope`, `external_service_blocked` | Not retried. Stop the run |
| 404 | `collection_not_found`, `document_not_found`, `job_not_found` | Not retried |
| 409 | `conflict` | Waiting list full (`api/documents.py:1488-1492`). Not in the published responses for upload. No job was made |
| 413 | `too_large` | Not retried |
| 422 | `validation_error` | Not retried. A client defect |
| 429 | `rate_limited` | Wait `Retry-After`, within the deadline |
| 429 | `daily_budget_spent` | Not retried (`Retry-After` is an hour). Stop asking |
| 502 | `answer_failed` | Ask only. One bounded retry, since it may be billed |
| 503 | `model_not_configured` | Ask only. Not retried. Retrieval-only result |
| 503 | `embedding_unavailable`, `database_busy`, `unavailable` | Reads: retry with `Retry-After`. Upload: see 4.3 |

`X-Request-ID` is on every response and is recorded with each failure.

Default budgets when an app has none of its own: ask 6 a minute, search 60, everything
else 120 (`config.py:759-761`, classes in `middleware/rate_limit.py:59-64`).
`GET /me` reports the ones in force.

### 2.4 How a file becomes a document

- **`document_id` is derived from the bytes.** The contract says only that it is a hash
  of the content and changes when the content does. In the code it is the first 16 hex
  characters of the file's SHA-256 (`services/indexing/indexer.py:405-406`). That formula
  is an implementation detail: the client uses it as a check, never as its only evidence.
- **The filename is the stable handle.** Uploading under an existing name replaces that
  document once the new version is indexed (`tests/test_api_v1.py:445`). Until then the
  old version stays.
- **The server may rewrite a name.** `/` and `\` become `_`, control characters become
  `_`, names over 200 bytes are cut, and on a Windows server `<>:"|?*` are replaced and
  device names are prefixed (`services/safe_names.py:51-71`). Name lookups also ignore
  ASCII case in places (`services/metadata_store.py:1796-1811`). So the client sends only
  names that pass through unchanged (5.2).
- **One collection holds each file's bytes once.** The same bytes under a second name are
  refused, as a failed file whose `reason` begins "It is identical to"
  (`services/upload_service.py:2225-2233`, `services/upload_failures.py:159-161`). The
  same bytes under the *same* name are not treated as a duplicate
  (`services/governance.py:239-241`); what that re-upload then does was not traced.
- **A file with nothing to search is not a failure.** The job completes, the file is not
  in `failed_files`, and no document appears (`services/upload_service.py:1984-2017`).
- **A document held for review is absent** from listings, search, reads and deletes
  (`tests/test_api_v1.py:475`). With `CONTENT_POLICY_ACTION=quarantine` an upload can
  complete and then look exactly like the case above. With `reject`, or for a blocked
  hash, the file is in `failed_files` with the reason "This server's content rules
  refused it." The default action is `flag`, which leaves the document visible.
- **Jobs do not survive a restart of Clio.** A running job is marked `failed` with
  "Interrupted - the server restarted while this job was running..."; a waiting one is
  queued again (`services/upload_service.py:572-619`). A job quiet for
  `JOB_STALL_TIMEOUT_SECONDS` (default an hour) is marked `failed`. In both cases files
  already indexed are kept.
- **`corpus_version` is opaque.** Compare for equality only.

### 2.5 What the API can and cannot show about an upload

| Outcome | Evidence the API gives | Reported as |
| --- | --- | --- |
| Accepted | 202, file not in `refused_files` | `accepted` |
| Refused at upload | In `refused_files`, or 400 `no_acceptable_files` | `refused`, with the server's text |
| Indexed | Job `completed`, file not in `failed_files`, exactly one listed document with that exact filename | `indexed` |
| Failed | In `failed_files` | `failed`, with `reason` and `fix` |
| Duplicate bytes | In `failed_files`; `reason` text only | `failed`, sub-reason `duplicate` only when the predicted id is also listed under another name. Otherwise plain `failed` |
| Refused by content rules | In `failed_files`; `reason` text only | `failed`. The server's reason is passed on; it is not classified further |
| Nothing to search | None. Completed, not failed, not listed | `absent_after_index` |
| Held for review | None. Completed, not failed, not listed | `absent_after_index` |
| Collection closed to apps | 403 `external_service_blocked` on upload | `unavailable` |
| Job ended badly | Job `failed` or `cancelled`, file not in `failed_files`, not listed | `job_failed` |
| Job vanished | 404 `job_not_found` for a saved id | `unknown` |

**The API cannot tell "nothing to search" from "held for review".** Both are reported
as `absent_after_index`, with one local fact added where it exists: a zero-byte file is
reported as `empty_local` and never uploaded. Neither counts as success.

## 3. What you must supply

Nothing below is assumed anywhere in the design.

| Value | Needed from | How it is given |
| --- | --- | --- |
| Clio's address | Phase 2 live test | `clio.base_url` in the config file |
| The test collection's id | Phase 2 live test | `clio.collection_id`. Create the collection yourself, for this pilot only |
| An app key with `can_write`, granted that one collection | Phase 2 live test | Environment variable `CLIO_RESEARCH_APP_KEY`, or an untracked `.env` beside the config. Register the app yourself in Admin, Registered apps |
| The input folder | Phase 2 live test | `source.root` |
| Whether the deployment's model may be used on this corpus | Phase 4 | `briefing.enabled = true`. Off by default |
| Questions and retrieval checks | Phase 4 | A list in the config file |
| A schedule | After phase 6 | Not before you approve one |

Without any of these, these still run: every fixture test, config validation, and a
dry run of the snapshot stage against a folder of sample files.

The agent does not register the app, create the collection, or read the deployment's
`.env`. If the values are absent, the live test is recorded as blocked.

## 4. Design

### 4.1 Layout

```text
integrations/research_automation/
  pyproject.toml            # package clio_research, no runtime dependencies
  README.md
  config.example.toml       # no secrets
  clio_research/
    config.py  client.py  ledger.py  lock.py  artifacts.py
    snapshot.py  ingest.py  verify.py  briefing.py  summary.py
    stages.py               # the six stage functions the CLI and the DAG both call
    cli.py
  tests/                    # test_ra_*.py, with a local HTTP fixture server
  airflow/                  # phase 5 only: dags/, docker-compose.yml, .env.example
```

- **Standard library only at runtime** (`urllib`, `ssl`, `sqlite3`, `hashlib`, `tomllib`,
  `argparse`). Three reasons: it cannot conflict with Airflow's constraint file when the
  same code runs inside Airflow's image; it installs at a site that blocks package
  indexes; and it matches `skills/clio/scripts/clio_cli.py`, which is standard library
  only for the same reason. The only development dependency is `pytest`.
- The existing CLI is not extended. It speaks the web app's API with a person's or the
  shared credential, which `/api/v1` refuses.
- Python 3.11 or newer (for `tomllib`, and Airflow's own floor).
- Tests follow `tests/test_clio_cli.py`: real temporary files and a `http.server` stub.
  Files are named `test_ra_*.py` with no `__init__.py`, so the repository's own
  `python -m pytest` collects them without a clash. They need nothing CI does not install.
- One line is needed outside the directory: `integrations/` in `.dockerignore`. Without
  it the Dockerfile's `COPY . .` (line 280) puts the integration in Clio's image.
- `scripts/bundle_files.txt` is left alone. Nothing in the install bundle needs this.

### 4.2 Identities

Five things are kept apart, and none is derived from another's value at read time.

| Identity | What it is | Stable across |
| --- | --- | --- |
| `source_id` | `local:` + the file's path relative to `source.root`, POSIX separators, NFC | Edits to the file |
| `content_sha256` | SHA-256 of the snapshot copy's bytes | Nothing. It *is* the version |
| `upload_name` | The filename sent to Clio, derived from `source_id` only (5.2) | Edits to the file |
| `document_id` | Clio's id, read back from a listing | Nothing. Changes with the bytes |
| `snapshot_id` | SHA-256 over the sorted lines `source_id, content_sha256, size` | Runs with identical input |
| `run_id` | Made when a run is created (time-ordered, random suffix) | Retries and restarts of that run |

A run is bound to exactly one snapshot, and the binding is saved before anything is
uploaded. Phase 4 adds `generation_id` for each briefing generation.

### 4.3 State

A SQLite ledger on local persistent storage, one file, with every transition in a
transaction. An artifacts directory beside it. Both are for one host; nothing here
supports distributed workers.

Per source version (`source_id` + `content_sha256`):

```text
planned → snapshotted → submitting → submitted(job_id) → indexed → verified → current
                              │              ├→ failed | refused | absent_after_index
                              │              ├→ job_failed | ingest_timeout
                              └──────────────┴→ needs_reconciliation | unknown
```

- `submitting` is committed **before** the POST is sent. It is the record that an upload
  may be in flight.
- `submitted` is committed the moment a 202 is read, with `job_id`.
- A source becomes `current` only after its new content is verified (5.4). Until then the
  previous `current` version, if any, stays the recorded one.
- One POST carries one file. A lost response then concerns exactly one source, and one
  job maps to one source.

Run status: `succeeded`, `no_change`, `incomplete` (resumable), `needs_reconciliation`,
`failed`. Only `succeeded` and `no_change` are ever described as a successful refresh.

### 4.4 Retry and restart rules

| Situation | Rule |
| --- | --- |
| GET fails with a connection error, a timeout, or 502/503/504 | Retry with backoff, at most 4 attempts, inside the stage deadline |
| 429 `rate_limited` | Sleep `Retry-After`, inside the deadline |
| 401, 403, 404, 413, 422, 400 | Never retried |
| Upload: connection refused, DNS or TLS failure before any request bytes are sent | Not sent. Safe to retry |
| Upload: any documented 4xx, including 409 and 429 | Not accepted. No job exists |
| Upload: timeout or connection loss after the request was sent, or **any 5xx** | **Ambiguous.** Never retried automatically |
| Restart with a source in `submitted` | Resume polling the saved `job_id`. No new upload |
| Restart with a source in `submitting` | Ambiguous. Reconcile, below |
| Poll deadline reached | `ingest_timeout`. The `job_id` is kept; the job is neither cancelled nor resubmitted. The run ends `incomplete` and can be resumed |
| Job `failed` or `cancelled` | Terminal, so nothing is in flight. Look for the document; if absent, `job_failed`. The next run plans the source again |
| Ask: timeout or lost response | May have been billed. At most `max_attempts_per_question` (default 2) and `max_ask_calls_per_run` |

**Reconciling an ambiguous upload.** The API has no job listing, so a lost `job_id`
cannot be recovered. What can be read:

1. List documents with `name_contains=<upload_name>` and keep exact filename matches.
2. If one is listed and its `document_id` equals the first 16 hex characters of the
   snapshot's SHA-256, the upload landed and was indexed. Continue to verification.
3. If not, look again at intervals for a bounded window (default: the job deadline). A
   job may still be waiting or running.
4. If the window ends without that evidence, the source is `needs_reconciliation`, the
   run stops with that status, and nothing is uploaded again. An operator checks Clio's
   own job list and then runs `clio-research reconcile` to mark the source for
   resubmission or to abandon that version.

**Exactly-once is not promised.** The server has no idempotency key. What is promised is
that an ambiguous upload is never repeated without a person deciding. Whether repeating
identical bytes under the identical name is harmless is unverified (2.4) and is a
phase 3 live check.

### 4.5 Locking

- An OS advisory lock on a lock file beside the ledger (`fcntl.flock`, or
  `msvcrt.locking` on Windows), held for the life of the process. The OS releases it when
  the process dies, so recovery after a crash needs no rule about age, and a lock is
  never broken for being old.
- The ledger also holds at most one unfinished run per collection. A second
  `clio-research run` is refused while one exists, whichever of the CLI or Airflow
  started it. An unfinished run is resumed, or abandoned by an explicit command.

### 4.6 Safe defaults

- TLS verification on, with the system trust store or `clio.ca_file`. Plain `http://` is
  accepted only for hosts listed in `clio.allow_insecure_http_hosts`, which is empty by
  default; loopback has to be listed like any other.
- Connect timeout 10 s, read timeout 60 s (ask: 300 s), both configurable and bounded.
- Redirects are not followed, so a credential is never sent to another origin.
- The key is read from the environment or an untracked `.env`, never from an argument or
  the config file, and is never logged. Error messages carry the status, `code` and
  `X-Request-ID`, not response bodies.
- Only files under `source.root` after resolving links. Extensions `.pdf`, `.md`, `.txt`.
  Size limit 50 MB by default (the server's own default is 512 MB, `config.py:1017`).
- Ledger and artifact directories are created owner-only where the OS supports it.
- The ledger holds identities, hashes, states, job ids and server reason strings. It
  holds no source text. Search probes are stored as hashes.
- No schedule, no delivery, no deletion.

### 4.7 A run with no changes

Every source's `content_sha256` equals its `current` version and nothing is unresolved.
The run makes **no** `POST .../documents` and **no** `POST .../ask`. It may call `GET /me`
and list documents. It ends `no_change` with a summary and no new briefing.

Unresolved earlier work (`submitted`, `submitting`, `ingest_timeout`,
`needs_reconciliation`) is picked up first, before the no-change decision is made.

A file that has disappeared from the folder is reported as `missing_from_input`. Its
document stays in Clio and nothing is deleted. It is left out of the briefing's scope.

A `current` source whose document is no longer listed (someone removed it in Clio) is
reported as `drifted` and blocks a briefing. It is not uploaded again unless the
operator asks.

### 4.8 Reports and retention

```text
<state_dir>/ledger.sqlite3
<state_dir>/artifacts/
  snapshots/<aa>/<content_sha256>          # the exact bytes uploaded
  runs/<run_id>/manifest.json              # the snapshot, written once
  runs/<run_id>/summary.json  summary.md   # always written, including after a failure
  runs/<run_id>/retrieval.json             # phase 4
  runs/<run_id>/briefing/<generation_id>/briefing.md  briefing.json
  runs/<run_id>/diagnostic/                # anything incomplete, labelled as such
```

Files are written to a temporary name in the same directory and renamed into place.
A briefing exists at the `briefing/` path only if it is complete.

Nothing is pruned automatically in the pilot. `clio-research prune --keep-runs N` is the
only thing that removes artifacts, and it never removes a snapshot a `current` source
points at. Generated briefings are never uploaded to the collection.

Exit codes: 0 succeeded or no change, 1 failed, 2 invalid configuration, 3 incomplete,
4 needs reconciliation, 5 another run holds the lock.

## 5. Stages

### 5.1 `preflight` (no mutation)

Validates the config, then `GET /me` and `GET /collections`. Fails unless the contract
version's major is 1, the collection is among the app's, and `can_write` is true (not
required for `--dry-run`). Records budgets and the collection's `sensitivity`. Makes no
model call: whether an answer is available is found out only when one is asked for.

### 5.2 `snapshot_inputs`

Walks `source.root` in sorted order, copies each accepted file into
`artifacts/snapshots/` while hashing it, and writes the manifest. Uploads read the
snapshot copy, never the original, so a file edited during the run cannot change what is
indexed.

`upload_name` is `<slug>--<8 hex>.<ext>`: the slug is the relative path lower-cased, with
separators as `__` and anything outside `[a-z0-9._-]` as `-`, cut to fit 120 bytes; the 8
hex characters are from the SHA-256 of `source_id`. Two files with the same basename in
different folders get different names, and the name survives the server's rules on
Linux and Windows unchanged.

Two sources with identical bytes are recorded as `duplicate_of` the first in sorted
order. Only the first is uploaded, because Clio would refuse the second.

### 5.3 `ingest_and_wait`

For each source to upload: commit `submitting`, POST, commit `submitted` with `job_id`,
then poll (2 s, backing off to 15 s) to a deadline (default 30 minutes a job). Outcomes
as in 2.5 and 4.4.

### 5.4 `verify_retrieval`

For each `indexed` source:

1. Resolve the document by exact filename. Walk every page; if `corpus_version` changes
   between pages, start again, at most 3 times. Exactly one match is required.
2. Compare its `document_id` with the prediction. A mismatch is `version_unconfirmed`
   and blocks: the listed document may be the previous version.
3. `GET .../text` with a small `max_chars`. At least one chunk is required.
4. Take a short run of words from that text as a probe and search with
   `mode: "keyword"` and `filters.document_ids: [that id]`. At least one result with that
   `document_id` is required, and every result must carry it.

Only then is the source `verified` and `current`. Keyword mode is used so that the check
does not depend on the embedding model being reachable. This proves the text is
retrievable; it says nothing about whether an answer drawn from it is right.

Phase 4 adds operator-written retrieval checks, stored apart from generated prose.

### 5.5 `draft_briefing` (phase 4)

Runs only when every source in the snapshot is `verified`, `briefing.enabled` is true,
and something changed or `--regenerate` was given. For each question, `POST .../ask` with
`document_ids` set to this run's verified ids.

- An empty list is refused by the client. Over 1,000 ids fails with `scope_too_large`;
  the pilot does not batch.
- `use_cache` is true, and false for `--regenerate`. `cached` and `usage` are recorded.
- Every `[Source N]` must match a returned `sources[].n`, and every source's
  `document_id` must be non-null and in the approved set. Otherwise the question is
  marked `citation_out_of_scope` or `citation_missing` and no completed briefing is written.
- A passage with `instruction_text` set is quoted data. Nothing read from a source is
  ever followed as an instruction.
- "The documents do not establish this" is recorded as the finding. It is not retried.
- 503 `model_not_configured` ends the stage as retrieval-only, not as a failure.
- A saved completed generation is reused if a later stage is retried.

### 5.6 `run_summary`

Always runs, reads only the ledger, and writes `summary.json` and `summary.md` with
every source's outcome. It never changes a failed or incomplete run into a success.

## 6. Airflow (phase 5 only)

Checked against the official pages on 2026-11-30; phase 5 checked again before pinning.
**Section 12 is what was built**, and where it differs from this section it is the one
to believe.

| Item | Proposed | Source |
| --- | --- | --- |
| Airflow | 3.4.x (3.4.0, released 2026-11-06, is current) | Stable docs header; PyPI |
| Python in the Airflow image | 3.12 | Supported: 3.11, 3.12, 3.13, 3.14 |
| Metadata database | PostgreSQL 17 | Supported: 14 to 18. SQLite: "DO NOT use it in production" |
| Host | Linux containers on this Windows machine | Windows is supported only through WSL2 or Linux containers |
| Compose | v2.14.0 or newer, 4 GB memory at least for Docker | Docker Compose how-to |
| Dependencies | Airflow's constraint file for the pinned version and Python | Installing from PyPI |

Airflow 2 reached end of life on 2026-04-22, so there is no reason to support it.

- The official `docker-compose.yaml` uses the CeleryExecutor with Redis, and the docs say
  it gives no security guarantees for production. The pilot uses its own smaller file:
  PostgreSQL, the API server, the scheduler and the DAG processor, with the
  LocalExecutor. The docs page read in phase 1 does not describe that arrangement, so it
  has to be confirmed from the official docs in phase 5.
- How DAGs are written in Airflow 3 (the task SDK) was not on the pages read. Phase 5
  confirms it before writing the DAG.
- Compose project `clio-research-airflow`. It must not use the project name `clio`, the
  container names `clio` or `clio-proxy`, host ports 8473, 80 or 443, or the subnet
  172.30.73.0/29. The UI binds to 127.0.0.1 only.
- The ledger goes on a named Docker volume, not a folder shared from Windows, because
  SQLite locking over that kind of mount is unreliable.
- Two things to check before the first run: whether a container can reach a Clio bound
  to the host's loopback address, and whether Clio's `ALLOWED_HOSTS` accepts the name
  the container uses for it.
- The DAG passes only `run_id` and artifact paths between tasks.

## 7. Acceptance checks

**Phase 2.** (a) `clio-research run --dry-run` on a sample folder makes no POST, proven
by the fixture server's request log. (b) Fixture tests pass for: pending then completed,
a failed job, one failed file among several sources, `absent_after_index`, poll timeout,
401, and each kind of invalid config, each first seen failing for the expected reason.
(c) One source goes from file to `verified`, and `summary.json` validates against its
documented shape. (d) A test asserts the key appears in no log line or artifact. (e) The
live one-document test has recorded evidence, or is recorded as blocked.

**Phase 3.** (a) Two runs with no change: the second makes zero `POST .../documents` and
zero `POST .../ask`, counted by the fixture server. (b) One edited file: exactly one
upload, under the same `upload_name`, and it becomes `current` only after verification.
(c) Same basename in two folders: two distinct names. (d) Identical bytes at two paths:
one upload, the other `duplicate_of`. (e) Process killed after 202 is saved: the restart
polls and does not POST. (f) Process killed between sending and saving: the restart
reconciles; when inconclusive it ends `needs_reconciliation` with zero further POSTs.
(g) A second process is refused while the first holds the lock; a killed process's lock
is free at once. (h) A listing whose `corpus_version` changes mid-walk restarts, and gives
up after 3. (i) `Retry-After` is honoured and 401 is never retried.

**Phase 4.** (a) No ask request ever carries an empty or missing `document_ids`, asserted
at the client. (b) A citation outside the approved set, and a `[Source N]` with no source,
each stop a completed briefing. (c) No model configured gives a retrieval-only result.
(d) An incomplete source set gives no briefing. (e) A retried downstream stage reuses the
saved generation with zero further ask calls. (f) A failed write leaves nothing at the
completed path. (g) Retrieval results and generated prose are in separate files.

**Phase 5.** (a) The DAG imports with no network call and shows six tasks. (b) A real,
manually triggered run finishes against the test collection with artifacts on the
volume, or the blocker is recorded. (c) A forced failure in `draft_briefing` is retried
without `ingest_and_wait` running again. (d) `run_summary` runs after an upstream
failure and the DAG run is still failed. (e) No schedule, catch-up off, one active run.
(f) XCom holds only ids and paths.

**Phase 6.** The eleven pilot cases in the plan, each labelled as fixture, real Clio or
real Airflow evidence; an independent review with a reproducing test for each fix;
Clio's own tests still passing, with any failure that predates this work listed apart;
a runbook whose stop and restore steps were carried out; and a ready or not-ready decision.

## 8. Open points

1. **Where the work is committed.** Decided 2026-11-30: a separate worktree
   (`.claude/worktrees/research-automation`), with commits left to the operator. Nothing
   has been committed.
2. **`.dockerignore`.** Done in phase 2: `integrations/` is excluded from Clio's image.
3. **Same bytes, same name, uploaded twice.** Unverified. Phase 3 live check.
4. **A local-only collection and the read routes.** Not traced. The client treats any
   403 or 404 on its own collection as final.
5. **Another worktree exists** (`.claude/worktrees/agent-ab25018f19e28325f`, at `1e549e1`).
   It and the untracked `docs/prompts/MODEL_INDEXING_DESIGN.md` are left untouched.
   Two other untracked files appeared during phase 1 that this work did not create
   (`scripts/code_retrieval_bench.py` and its test), so something else is writing to
   this checkout. That makes a separate worktree the safer place for phase 2.

## 9. What phase 2 built

One run of one folder into one collection, by hand: `preflight`, `snapshot_inputs`,
`ingest_and_wait`, `verify_retrieval`, and a summary written however the run ends. How
to use it is in [the integration's README](../integrations/research_automation/README.md).

```bash
python -m clio_research preflight --config research.toml
python -m clio_research run --config research.toml --dry-run
python -m clio_research run --config research.toml
```

Where it differs from, or adds to, the design above:

| Section | In phase 2 |
| --- | --- |
| 4.3 States | Three more states exist: `not_submitted` (Clio said no before any job was made, or could not be reached), `not_retrievable` (indexed, but its text could not be read back or found; `detail.why` says which), and `rejected_local` (too large, unreadable, or a link out of the folder) |
| 4.3 Stages | A stage ends `ok`, `stopped` or `failed`. `stopped` means the stage ended early on purpose and later sources were left `snapshotted` |
| 4.4 Reads | Only job polling is repeated after a failed read, until the job deadline. Other reads are tried once. Bounded retries and `Retry-After` are phase 3 |
| 4.4 Uploads | A lost answer, any 5xx, a 2xx that cannot be read, or a redirect ends the source as `needs_reconciliation` and stops the stage. Nothing is sent again. The reconciling steps themselves (looking for the document over a window, and the `reconcile` command) are phase 3 |
| 4.4 Deadline | A job that outlasts its deadline stops the stage. Clio runs one job a collection at a time, so nothing more is queued behind a job that may never end |
| 4.4 Refusals | 401, 403 and 404 on an upload fail the stage. 409 and 429 stop it. Other 4xx mark that one source `refused` and the run carries on |
| 4.5 Locking | Not built. Two runs at once are not prevented yet. Phase 3 |
| 4.7 No change | Not built. Every run uploads every source. Phase 3 |
| 4.8 Exit codes | 0, 1, 2, 3 and 4 as designed. 5 (locked) arrives with the lock |
| 5.1 Dry run | With no key, a dry run still lists what it would upload and reports the preflight as skipped. It writes nothing, not even the state folder |
| 5.2 Duplicates | Identical bytes at two paths are not detected locally yet. Both are uploaded and Clio fails the second. Phase 3 |
| 5.4 Listing | A listing whose `corpus_version` changes between pages ends the source as `unknown`. The bounded restart is phase 3 |
| 5.4 Scope | A search limited to one document that returns a passage from another fails the stage, since nothing can then be trusted |
| 5.6 Summary | Written by the run itself after its last stage, including when a stage raises an unexpected error. Only the error's type is kept, never its message |
| 4.6 Proxies | The client connects directly. It does not read `HTTP_PROXY` or `HTTPS_PROXY` |

The ledger has three tables (`runs`, `run_sources`, `stage_outcomes`) and is written one
transaction a change. It holds one run's sources; the table of each source's current
version across runs is phase 3.

Phase 3 has since changed several rows of this table: reads are retried, the lock
exists, unchanged sources are skipped, duplicates are detected and a changed listing is
walked again. Section 10 has the present behaviour.

## 10. What phase 3 built

Running again, and starting again after being stopped. The gate was: an unchanged
second run sends nothing; one edited file updates only itself; a restart after an
ambiguous upload does not silently send twice. All three hold against the stand-in
server, as tests and as the real command line run in separate processes.

### 10.1 How unfinished work is carried

Section 4.5 said the ledger would hold one unfinished run, to be resumed or abandoned.
What was built is simpler for a person to use: **every `clio-research run` is a new
run, and it first finishes what earlier runs left unfinished.**

- The ledger gained a `sources` table: for each source, the version last proven
  searchable. It is written only in the transaction that records the proof.
- A `run_sources` row in an *open* state is unfinished work: `submitting`, `submitted`,
  `ingest_timeout`, `needs_reconciliation`, `unknown`, `indexed`, `not_retrievable`,
  `version_unconfirmed`.
- At the start of the ingest stage, for each source: if an earlier run left an open row
  for the same bytes, that row is moved onto the new run (the old one becomes
  `superseded`) and carried on from where it stopped. Nothing is uploaded for it.
- If the file was edited while its earlier upload is still unsettled, the earlier upload
  is settled first, in place. While its end is unknown, the new version is **not** sent
  on top of it; the source is reported with `waiting_on_sha256`.
- A run found still marked `running` belonged to a process that died (a live one holds
  the lock). It is closed as `interrupted`.

### 10.2 What is sent, and what is not

| Situation | What happens |
| --- | --- |
| Bytes equal the proven version, document still listed under its one id | `current`. No request beyond the listing |
| Bytes equal the proven version, document not listed, or listed with another id | `drifted`. Nothing sent. Needs a person |
| Bytes changed | Uploaded under the same name. `current` moves only after verification |
| Same bytes already failed, were refused, or left no document | That end is carried into this run's summary (`carried_from_run`). Not sent again |
| Same bytes as another source in this run | `duplicate_of` that source. One upload. Proven only if its original is |
| `job_failed`, `not_submitted`, `unavailable` last time | Sent again: nothing was in flight and the cause may have passed |
| Indexed last time but not verified (`not_retrievable`) | Verified again. Not uploaded again |
| A person ran `resubmit` for the source | Uploaded, whatever the ledger held. The request is used up when the upload is sent |
| File no longer in the folder | Listed under `missing_from_input`. Nothing deleted, ever |

A walk of the whole listing is made once a run, only when some source is unchanged, to
confirm those documents are still there. If the collection keeps changing under the walk
(section 10.4), the stage stops before sending anything.

### 10.3 Reconciling an upload whose answer was lost

As section 4.4 set out, with these particulars:

- The document is looked for by exact filename, and counts only if exactly one is listed
  and its id is the one the uploaded bytes should give. The window is
  `reconcile_window_seconds` (default 300), and it is used again on every later run, so
  a document that appears overnight settles the source without anyone acting.
- A job id that Clio no longer answers for (404) is treated the same way.
- A source that cannot be settled blocks only itself. Other sources are uploaded and
  verified as usual, and the run ends `needs_reconciliation` (exit 4).
- A *fresh* lost answer or server error still stops the ingest stage at once, as in
  phase 2: if Clio cannot answer an upload, more uploads are not sent after it.
- There is one command for a person, `clio-research resubmit --source ID`. It closes the
  source's open rows as `abandoned` and marks it to be uploaded on the next run. There
  is no command to accept a document the tool could not confirm.
- `version_unconfirmed` and `drifted` now also end a run as `needs_reconciliation`, not
  `incomplete`: each needs a person before anything more is sent.

### 10.4 Retries

| Request | Repeated after | Never repeated after |
| --- | --- | --- |
| Any read, and a scoped search | No connection; no answer; 502, 503, 504; 429 `rate_limited` | 401, 403, 404, 422, 429 `daily_budget_spent`, any other 4xx |
| An upload | No connection made; 429 `rate_limited` | A lost answer; any 5xx; anything else |

At most `read_attempts` tries (default 4). The wait starts at `retry_backoff_seconds`
and doubles; `Retry-After` replaces it when Clio sends one. No wait is started that
would pass `retry_deadline_seconds` (default 120) in total, so a `Retry-After` of an
hour fails at once. An upload is repeated after a rate limit because the limiter turns
a request away before any route runs (`middleware/rate_limit.py`), so no job exists.

A listing walk is restarted when `corpus_version` changes between pages, at most 3
times, then given up on.

A run stopped with Ctrl-C records its stage as `cancelled`, writes its summary and exits
130. Its state is whatever the ledger held at that moment, and the next run carries on.

### 10.5 The lock, and runs driven one stage at a time

- `run.lock` in the state folder is held with the operating system's file lock
  (`msvcrt.locking` on Windows, `flock` elsewhere) for the life of the process. A second
  process is refused with exit 5. The lock is never judged by its age.
- For phase 5, the stages can be called one at a time: `stages.start_run`,
  `stages.run_stage(config, key, run_id, name)`, `stages.finish_run`,
  `stages.abandon_run`. Each call takes the lock, opens the ledger, does one thing and
  lets go. Only the run id passes between calls.
- A stage called again for the same run does its work once: the snapshot is kept, and
  the ingest stage picks up its own open rows.
- No process holds the lock between two such calls, so a staged run is also marked in
  the ledger. While one is unfinished, a new run is refused (`RunInProgress`, exit 5)
  until it is finished or abandoned.

### 10.6 Not built, or different from the design

| Section | Now |
| --- | --- |
| 4.5 "resumed, or abandoned by an explicit command" | True only for staged runs. An ordinary run needs neither |
| 4.8 `prune` | Not built. Nothing is ever removed from the state folder |
| 4.8 Exit codes | 5 and 130 added |
| 4.8 Summary | Schema 2: `missing_from_input` added; status `no_change` added |
| 5.2 Duplicates | Detected within a run. A file *moved* to a new path is a new source whose bytes Clio already holds under the old name: Clio refuses it, and it is reported `failed` with Clio's reason. The old name is listed under `missing_from_input`. **Not tested**: this is from reading Clio's code (section 2.4), and the stand-in server does not refuse duplicates |
| A duplicate that had its own document before | That older document stays in Clio under the duplicate's name. It is out of date and is not removed. **Not tested**: it follows from never deleting |
| 4.6 Permissions | The state folder is made owner-only on Linux and macOS. On Windows it inherits the permissions of its parent folder |
| Ledger versions | A ledger written by phase 2 (schema 1) is refused with a message. There is no migration, because none was in use |

Still unverified, and still an operator's judgement: what Clio does when the same bytes
are uploaded twice under the same name (section 8, point 3). `resubmit` is a decision
to find out.

## 11. What phase 4 built

Retrieval checks written by the operator, and a cited briefing draft. A fifth stage,
`draft_briefing`, follows `verify_retrieval`. The gate was an inspectable local cited
draft, a reproducible source manifest and a retrieval report. All three are produced
against the stand-in server. **A real briefing has not been generated**, so no cited
passage has been read against a real answer by a person: that part of the gate is not met.

### 11.1 Scope

One rule governs both the checks and the questions: they are put to the documents this
run has proven, and to nothing else.

- The scope is built from the ledger: sources in the run that are `verified` or
  `current`, and duplicates of those. It is never built from what Clio lists, so a
  document someone else added cannot enter it.
- It is all or nothing. If any source in the run is not proven, there is no scope, no
  check is run and no question is put. A briefing from part of a folder would read as
  if it covered the whole.
- Every request names the scope's document ids. An empty list is refused before sending
  (it would mean the whole collection). More than 1,000 is refused too: it is not
  trimmed and not split.
- Before the first question, the listing is read once more. Each proven document must
  still be listed, alone, under its name with its id. If not, the stage stops with
  `scope_changed`.
- A result from outside the scope is treated as a fault, not filtered away: for a
  retrieval check the stage fails; for an answer the briefing is rejected.

### 11.2 Retrieval checks

`[[retrieval_checks]]` in the config: `id`, `query`, `mode` (default `auto`), `top_k`
(default 5), and optionally `expect_source`, a source id.

- Results go to `runs/<run_id>/retrieval.json` with the proof recorded for each source.
  The file holds ids, ranks and scores. It holds no passages and none of the model's
  words, and it is written by code that never sees an answer.
- A check with `expect_source` is `expectation_met` when a passage from that source is
  among the results, else `expectation_not_met`. One unmet expectation ends the stage
  `stopped`, the run `incomplete`, and blocks the briefing.
- A check without an expectation is recorded and blocks nothing.
- Checks are not run again when an earlier report already met them for exactly the same
  sources and checks. So a run in which nothing changed still makes no search.

### 11.3 The briefing

`[briefing]` in the config, off by default. Each question is one call to
`POST .../ask` with `document_ids` set to the scope, `depth`, `top_k`, and `use_cache`.

What is checked in each answer, by comparing ids and nothing else:

| Finding | Status | Effect |
| --- | --- | --- |
| Markers present, each matching a returned source, every returned source in scope | `answered` | Kept |
| No markers, every returned source in scope | `no_citations` | Kept, and said plainly in the draft. Not retried: it may be the model saying the documents do not establish the point |
| A returned source whose document is not in scope, or has no document id | `citation_out_of_scope` | The briefing is rejected |
| A `[Source N]` with no source N returned | `citation_missing` | The briefing is rejected |

Returned sources are judged whether or not the answer cites them: a passage handed to
the model from outside the scope has shaped the answer either way. Nothing here checks
that a cited passage supports its sentence, and the draft says so.

Once an answer is rejected, the remaining questions are not put.

A passage that Clio marks with `instruction_text` is recorded as flagged and noted in
the draft. Passages and answers are only ever stored and displayed; nothing in them is
read as an instruction to this tool.

What is written:

| Path | Holds | Exists when |
| --- | --- | --- |
| `runs/<run_id>/briefing/<generation_id>/briefing.md`, `briefing.json` | The draft | Only when complete. Both files are written into a folder beside the destination, which is then renamed into place |
| `runs/<run_id>/diagnostic/<generation_id>/answers/<question>.json` | Each answer as received | As soon as it arrives |
| `runs/<run_id>/diagnostic/<generation_id>/INCOMPLETE-briefing.md`, `.json` | What there was when the draft was rejected or cut short, headed "INCOMPLETE DRAFT" | Only then |

In `briefing.json` each question has three separate fields: `model_output` (the model's
words), `returned_sources` (passages Clio quoted), and `checked` (what this tool worked
out). The file also carries the run, snapshot and generation ids, the scope, the
settings, usage as Clio reported it, and the limits of what was checked.

### 11.4 When a draft is made, and its identity

A draft's inputs are fingerprinted: the scope (source ids, content hashes, document ids)
with the questions, `depth` and `top_k`.

| Situation | Outcome |
| --- | --- |
| A completed draft exists for this fingerprint | `reused`. No question is put |
| The last draft for this fingerprint was rejected | `rejected`, carried, with `carried_from_run`. No question is put |
| Neither | A new generation, with a new `generation_id` |
| `--regenerate` | Always a new generation, with `use_cache` false. The flag is stored on the run in the ledger, so a stage reads it from there |
| The stage is run again for the same run | It carries on with that run's generation. Saved answers are read from disk; only missing ones are asked for |

Earlier drafts are never overwritten. A run whose sources are unchanged but which drafted
a new briefing ends `succeeded`, not `no_change`.

### 11.5 Spend

- A question's attempt is counted in the ledger **before** the call is made.
- `max_attempts_per_question` (default 2) and `max_ask_calls_per_run` (default 20) are
  both enforced from the ledger, so they hold across a restart.
- The client repeats an ask only when Clio's answer shows no model ran: no connection, or
  429 `rate_limited`. After a 5xx or a lost answer the attempt is spent and the next one
  counts against the bound.
- 429 `daily_budget_spent` stops the asking at once, whatever `Retry-After` says.
- 503 `model_not_configured` ends the stage as retrieval-only. The run still succeeds.
  It costs one request each run to learn this, since the tool cannot know a model was
  added except by asking.

**Exactly-once generation is not promised.** An answer generated and then lost on the way
back has been paid for, and Clio has no way to be asked whether it was. The retry may
cost again. The bounds limit how often; they cannot make it never.

### 11.6 Different from the design

| Section | Now |
| --- | --- |
| 5.5 "something changed or `--regenerate`" | Decided by the fingerprint instead, so a draft that failed for a passing reason is made on the next run without a flag, and one already made is never made twice |
| 5.5 `use_cache` | True, and false for `--regenerate`, as designed |
| 5.4 "Phase 4 adds operator-written retrieval checks" | Built into the `verify_retrieval` stage, not a stage of their own |
| 4.8 Layout | `retrieval.json`, `briefing/` and `diagnostic/` as designed. Answers as received are also kept, under `diagnostic/` |
| 4.8 Summary | Schema 3: `retrieval` and `briefing` added, each a status and a path |
| Stage statuses | `skipped` added, for a stage that had nothing to do |
| Ledger | Schema 3: `retrieval_reports`, `generations`, `generation_questions`, and `options` on a run. Schema 2 ledgers are refused |

Not built: a way to accept a rejected draft, any delivery of a draft, and any check of
what an answer says.

## 12. What phase 5 built

An optional Airflow integration around the package: one DAG whose six tasks call the
stages already proven, a single-host Docker Compose stack to run it, and the small layer
of the package the DAG calls. Everything is under `integrations/research_automation/airflow/`
except that layer. The gate was "a real Airflow run with persisted artifacts and
demonstrated recovery, or an explicit blocker". **Both halves apply:** real Airflow runs
were made, with artifacts on a volume and recovery demonstrated, against the stand-in
server; **a run against a real Clio is still blocked**, for the same reason as in every
phase since the second.

### 12.1 What is pinned

Checked against the official pages and then inside the image itself on 2026-12-01.

| Piece | Pinned | How it was checked |
| --- | --- | --- |
| Airflow | 3.4.0 | Stable docs header, PyPI, and `airflow version` in the image |
| Image | `apache/airflow:3.4.0-python3.12` | Digest in the evidence ledger. Python 3.12.16 inside |
| Task SDK | 1.4.0 | `airflow.sdk` is where a DAG is written in Airflow 3 |
| Providers | Only what the image ships (FAB 3.10.2 for the login) | Nothing is added or upgraded |
| Metadata database | `postgres:17` | Supported: 14 to 18 |
| Executor | LocalExecutor | The image's default; tasks are processes of the scheduler |
| The package | Standard library only, installed `--no-deps --no-build-isolation` | Airflow's constraint set is exactly as shipped |
| Test-only | `pytest==9.2.0`, in a separate image target | The pilot image has no test code |

Airflow's official Compose file is for the CeleryExecutor and says it is not for
production. This stack is its own smaller file, written from that one: the same
environment variables and health checks, without Celery, Redis, the worker or the
triggerer.

### 12.2 The stack

Compose project `clio-research-airflow`, with its own network and three named volumes.

| Service | Does | Reaches |
| --- | --- | --- |
| `postgres` | Airflow's metadata | No published port |
| `airflow-init` | Migrates the database, creates the admin user, makes the pool `clio_api` (1 slot), then exits | |
| `airflow-apiserver` | The UI and API | Published on `127.0.0.1` only (port 8280 by default). Login required |
| `airflow-scheduler` | Schedules, and runs the tasks | The only long-running service with the config, the sources and the state volume |
| `airflow-dag-processor` | Parses the DAG | Has no config, no key, no sources |
| `cli` (profile `tools`) | The `clio-research` command against the same ledger | Same mounts as the scheduler |

- **Volumes:** `research-state` (ledger, snapshots, reports, briefings), `airflow-logs`,
  `postgres-data`. The sources and the config are mounted read-only from the host.
- **The DAG and the package are in the image**, not mounted: what runs is what was built.
- **Secrets:** `setup_pilot.py` generates Airflow's own (database password, Fernet key,
  two signing keys, the admin password) into an untracked `.env` and prints none of
  them. The compose file names them and holds none.
- **The Clio app key is not in `.env` and not in any container's environment.** It is in
  `config/.env`, beside the config, and the package reads it there when a task runs.
  So it is absent from `docker inspect`, from an interpolated compose file, and from
  the services that never run a task.
- A second compose file, `docker-compose.standin.yaml`, is for tests only. It adds the
  stand-in server and makes the whole thing a separate project
  (`clio-research-airflow-standin`) with separate volumes, so a test never shares a
  ledger with a pilot.

### 12.3 The DAG

`clio_research`, in `airflow/dags/clio_research_dag.py`. Six tasks: the five stages in a
chain, and `run_summary` downstream of all five with the trigger rule `all_done`.
No schedule, catch-up off, one active run, new DAGs paused.

The DAG decides nothing about the work. Each task calls
`clio_research.orchestrate.run_stage` (or `summarise`), gets a verdict, and turns it
into the one Airflow outcome it stands for:

| The stage ended | Verdict | The task | Then |
| --- | --- | --- | --- |
| `ok` | proceed | succeeds | The next stage runs |
| `stopped` (went as far as it could: a job still running, a file that failed, a check unmet, a rejected draft) | proceed | succeeds | Later stages still do their part, as from the command line. `run_summary` fails the run |
| `skipped` | skip | skipped | `run_summary` still runs |
| `failed`, and the failure was in passing | retry | fails with an ordinary error | Airflow's one retry, after the delay |
| `failed` otherwise; or the run was closed, or another run is under way | fail | fails with `AirflowFailException` | No retry. Later stages do not run. `run_summary` runs and fails the run |
| The lock is held by another process | retry | as above | |

`run_summary` closes the run, writes the summary, and fails unless the run is
`succeeded` or `no_change`. It also asks Airflow whether any stage's task failed, and
fails if one did, because a task can fail without its stage ever running.

What is left in XCom is one entry for each task, under the key `reference`: the run id,
the stage, its status word and the paths of files written. It is left before the task
succeeds or fails, so a failed run still says where its summary is.

Parsing the DAG reads a handful of environment variables and nothing else.

### 12.4 A run bound to its trigger

The DAG run's name (`clio_research/<Airflow run id>`) is stored on the package's run as
`external_id`.

- `preflight` starts the run. Run again for the same DAG run, it finds the run it made
  and starts nothing. Every other task looks the run up by the same name.
- So a cleared task works on the same run, and the run keeps the snapshot it took: a
  file edited since is not picked up until a new trigger.
- A stage is refused for a run that a later run has overtaken (`RunClosed`). Sending
  from an older snapshot could put old bytes over newer documents.
- A stage run again for the newest run, after that run was closed, reopens it. While it
  is open, the command line is refused, exactly as during a first pass.
- A run left open by a DAG run that was deleted or marked failed is closed by a person:
  `clio-research abandon --run <id>`. Nothing closes another trigger's run by itself.

### 12.5 Retries and time limits

Four bounds, each with one job, so that none multiplies another:

| Layer | Bound | Covers |
| --- | --- | --- |
| The client | `read_attempts` tries over at most `retry_deadline_seconds` | A read that failed in passing. Seconds |
| A stage's own deadlines | `job_deadline_seconds`, `reconcile_window_seconds`, the briefing's caps | Waiting. The stage ends itself, records why, and keeps every job id |
| Airflow's retry | One, after `CLIO_RESEARCH_RETRY_DELAY_MINUTES` (2) | Only a `retry` verdict, or a task killed at its limit. Minutes |
| Airflow's time limit | 10 minutes to 4 hours by task | A stage that hangs. The backstop |

What that adds up to:

- A read is tried at most `read_attempts` × 2 times for one stage of one run.
- An upload is sent at most once, whatever any layer does. The ledger records the
  intent before sending and never resends on doubt.
- The questions put to the model stay within `max_ask_calls_per_run` across every try
  of the task, because the count is in the ledger.
- A task killed at Airflow's limit is tried once more by Airflow. That second try waits
  on the same job and sends nothing. The longest `ingest_and_wait` can hold a slot is
  therefore twice its limit plus the delay.

### 12.6 What changed in the package

| Change | Why |
| --- | --- |
| `clio_research/orchestrate.py`, new | The verdicts above, with no import from any orchestrator, so they are tested without one |
| `clio_research/redact.py`, new | The log filter, shared by the command line and the DAG's tasks |
| Ledger schema 4: `external_id` on a run | Section 12.4. A schema 3 ledger is refused, as before: none is in use |
| `stages.start_run(external_id=…)`, `find_run`, `settle_run`, `RunClosed`, reopening | Section 12.4 |
| A failed stage's detail carries `retryable` | So the retry decision is made where the error is understood |
| Summary schema 4: `stages_not_reported`; a run with a stage that never reported is `incomplete` | A task killed from outside leaves no outcome. Such a run was being called a success when its sources happened to be proven |
| `clio-research abandon --run` | The function existed; there was no way for a person to call it |

A run made in one go from the command line is unchanged, including one stopped with
Ctrl-C.

### 12.7 Different from the design (section 6)

| Section 6 said | Now |
| --- | --- |
| "PostgreSQL, the API server, the scheduler and the DAG processor" | As designed. No triggerer |
| Login | The FAB auth manager, as in the official file, with a generated admin password. The default simple auth manager prints its password in the server log |
| "The UI binds to 127.0.0.1 only" | As designed: `127.0.0.1:8280` |
| Whether a container can reach a Clio bound to this machine's loopback address | It can: `GET /readyz` on `http://host.docker.internal:8473` answered 200 from a container. Only that unauthenticated route was tried |
| Whether Clio accepts the name the container uses | It did for `/readyz`. Not tried for `/api/v1`, which needs a key |
| "The DAG passes only `run_id` and artifact paths" | Also the stage name and a status word |
| The key in the environment | In a file beside the config instead (section 12.2). The environment variable still works, and wins, as from the command line |

Not built: any schedule; alerts or callbacks on failure; pruning of logs, snapshots or
old runs; backup and restore of the volumes; TLS on the UI; more than one host. A
schedule is the operator's to choose and enable.

## 13. What phase 6 changed

Phase 6 added no feature. It was a review, the fixes the review called for, a run
against real Clio code, and the runbook. What was run and seen is in the evidence
ledger; this section says how the tool now behaves where that differs from sections 1
to 12, and corrects what those sections say.

### 13.1 How the review was done

Three reviewers, each started with the code, the documents and a list of things to look
for, and none of my conclusions: one on credentials, scope, containers and storage; one
on state, locks, repeat runs, failure and retries; one on the briefing, citations and
text from outside. Each wrote scripts that showed a defect happening, against the
stand-in. Every finding acted on was first written as a test and seen to fail. After
the fixes, each one was undone in turn with a one-line change to confirm a test notices
(46 of 46).

The tool was also run against Clio's own server code for the first time, in a throwaway
container made for the purpose (the image on this machine with this worktree's server
code copied over it, its own volume, its own port, one collection and one registered
app, made-up sample documents, a small local model). That is real Clio code and a real
model. It is not the operator's Clio, corpus, collection or model, and it does not meet
the gate. It found two defects no test had: both are in the tables below.

### 13.2 Behaviour that changed

**The briefing**

| Before | Now |
| --- | --- |
| Only `[Source N]`, exactly so, was read as a citation. `[Source 1, Source 9]`, `[source 7]` and `[Source 12: file, page 3]` went unchecked, though Clio's own check reads them | Read in the forms Clio's check reads (`services/answer_check.py`). A number with no source behind it rejects the draft |
| An empty answer made a complete draft | Rejected (`empty_answer`) |
| Two returned sources under one number could hide a document from outside the scope | Every returned source is checked; a malformed list rejects the draft (`sources_malformed`) |
| The model's answer was written into `briefing.md` as it came: an image, a link, HTML or a forged "checked" line would be live | Written as plain text, every markup character escaped. `briefing.json` keeps it exactly |
| A file name, a page number or an error code from a response could add markup to `briefing.md` or `summary.md` | File names are in code spans that cannot be closed from inside; a page number is a number or nothing; a code is one short word |
| An uncited answer was labelled `no_citations` and nothing more | The draft says how many sources Clio returned for it, counts cited and uncited answers at the top, and names the model or the answer cache for each answer |
| The scope was compared with Clio's listing once, before the first question | Again before a draft of more than one answer is published |
| A reused draft or retrieval report was pointed to whether or not its file still existed | A missing draft ends the run `incomplete` (`earlier_draft_missing`); a missing report is made again |
| A marker with thousands of digits crashed the stage on every run, and every run asked again | A missing citation; the draft is rejected and not asked about again |
| More than 1,000 proven documents failed a retrieval check as "unexpected ScopeTooLarge" | Fails by name, and no ask call is counted for a question that was never sent |

**Repeat runs and recovery**

| Before | Now |
| --- | --- |
| A file edited after its earlier version ended `not_retrievable` was never sent | Sent. The earlier row is closed as `superseded` |
| A document whose text opens with common words was `not_retrievable` on every run against real Clio, with nothing wrong: the proof search was its first four words, and Clio's keyword search drops common words | The probe is the four longest words of the opening text |
| A 502/503/504 while a job was followed, or on the listing read after it ended, made the source `unknown` and the job id was never asked about again | The job is asked about until its deadline, then left for the next run with its id kept. Only a 404 means the job is gone, and that is recorded as `job_no_longer_answers` |
| A copy of a file was uploaded under its own name when the file it copies had been carried over from an earlier run | Reported `duplicate_of`, as on a first run |
| A person's `resubmit` was used up by an upload Clio did not take (queue full, no connection) | Stays in force until Clio takes the upload or answers for the file |
| `resubmit` was accepted between two stages of a run Airflow was driving, and abandoned that run's rows | Refused while such a run is open |
| A run stopped with Ctrl-C after its sources were proven was recorded `succeeded` | `incomplete`. The exit code is still 130 |
| A folder under `source.root` that could not be listed was skipped: its files were taken for removed and new ones missed | The snapshot stage fails and nothing is sent |
| A file removed before it was ever proven was not reported | Listed under `missing_from_input`, with the upload left unfinished for it |
| `absent_after_index` was carried forward without looking again | The listing is read on each run; a document that has appeared goes on to be verified |
| A stage run again for a reopened run, and killed, left its earlier "ok" on record | A stage's outcome is cleared when it starts |
| A stage could be run although an earlier stage of the same run had failed or never ran | Refused, naming the earlier stage |
| Two file names differing only in Unicode normalisation failed every run with "unexpected IntegrityError" | Refused by name |
| A kept copy removed between the snapshot and the upload was reported as a lost answer | Fails plainly before anything is sent |

**Credentials, the key file, state on disk**

| Before | Now |
| --- | --- |
| An error code, a request id and what Clio said were kept as received. A gateway that echoes request headers could put the key in the ledger and the summary | Each is cut to length, put on one line and has the key taken out before anything else sees it |
| The log filter saw only lines logged through the package's own logger | Also every handler present when the key is first known, so child loggers are covered, and traceback text |
| A UTF-16 key file (what `>` writes in Windows PowerShell 5.1) raised a traceback | Refused with the reason. A byte order mark and an `export ` prefix are accepted |
| A key file that is there and cannot be read was reported as "no app key" | Reported as that |
| On Windows the secret files written by `setup_pilot.py` took the folder's access list, which commonly lets every local user read them | Restricted to the account running the script, or a warning is printed |
| A state folder could be pointed at another collection or host: everything was then "current" and the earlier collection's draft was reused | The ledger is bound to the host and collection of its first use; another is refused |
| A deep `state.dir` on Windows lost an answer the model had already produced: its temporary file name passed the path limit | Temporary names are 24 characters shorter, and a run checks at its start, by trying, that its longest file name fits |
| The test overlay started without its env file came up on the pilot's config and key | Refuses to start. The pilot's compose file no longer takes its build target from the environment |
| A config, key file or state folder placed beside the package was not ignored by git | Ignored |

### 13.3 Corrections to earlier sections

| Section | It says | What is true |
| --- | --- | --- |
| 2.5, 10.3 | Only a 404 for a saved job id leads to `unknown` | True now. It was not before phase 6 |
| 4.4 | `clio-research reconcile` | The command is `resubmit` (section 10) |
| 4.4, 12.5 | A read is tried at most `read_attempts` × 2 times for one stage | One listing walk may start over up to three times, and a job poll repeats until the job's deadline. Each single request is tried at most `read_attempts` times |
| 4.6 | An error carries "not response bodies" | It carries a code of at most 64 characters, a request id, and for a 4xx at most 300 characters of Clio's `detail`, each with the key removed |
| 4.6 | State folders are owner-only "where the OS supports it" | A failed attempt is now logged. On Windows the state folder inherits its parent's access list; only the pilot's two secret files are restricted |
| 4.7, 11.4 | An unchanged run makes no model call | Unless the last draft for these inputs was cut short before it was settled: then the questions are put again, within the caps |
| 4.7 | A file gone from the folder is reported | Now also when it was never proven |
| 4.8 | `clio-research prune --keep-runs N` | Not built. The runbook says what may be cleared by hand |
| 5.5, 11.1 | More than 1,000 ids "fails with `scope_too_large`" | For the briefing. A retrieval check fails its stage with a message that says the same |
| 10.2 | Identical bytes: one upload | Now also when the first file was carried from an earlier run |
| 10.2 | `resubmit` is used up when the upload is sent | When Clio takes the upload, may have, or answers for the file |
| 11.1, README | The answer "cannot draw on anything else in the collection" | Clio retrieves from the named documents only. Its prompt also carries the collection's name and description and any expertise packs attached, which are not sources |
| 11.3 | Every `[Source N]` marker is checked | Every citation in a form Clio's own check reads |
| 11.3 | A passage marked `instruction_text` is flagged in the draft | Not when Clio serves the answer from its cache: the cache does not keep the flag (13.5). The draft now says when an answer was cached |
| 11.6 | Summary and ledger "schema 3" | Both are 4 since phase 5 |
| 12.5 | An upload is sent at most once | At most one upload reaches a route in Clio. A send turned away by the rate limiter, or made with no connection, is repeated by the client |
| 12.5 | After a kill at Airflow's limit the second try "sends nothing" | It sends nothing again. It goes on to upload the sources the first try had not reached |
| 12.7 | Whether `/api/v1` answers a container using `host.docker.internal` | Not by default. `/readyz` does, which is what phase 5 saw. For every other route a loopback Clio with no password answers to loopback names only: `421 host_not_allowed`. With `ALLOWED_HOSTS=host.docker.internal` set on Clio by its administrator it answers. Seen both ways on Docker Desktop for Windows (evidence, phase 6) |
| 12.7 | "Not built: backup and restore of the volumes" | Still no command. The runbook has the procedure, and it was carried out on the test stack |

### 13.4 Found and left as it is

Each of these was shown or argued by a reviewer and is recorded here, not fixed.

- **After a draft is cut short, the next run puts every question again**, including ones
  already answered and saved. Bounded by `max_ask_calls_per_run` for each run. Under a
  schedule with a failing model this spends on every run.
- **The ingest stage has no deadline for a whole folder**, only for each job. A very
  large folder is ended by Airflow's limit, and an upload cut off in the middle of its
  request is then settled by looking for its document.
- **A failure Clio marks as worth retrying** (storage full, embedding model out of
  reach) is carried forward like any other per-file failure until the file changes or a
  person asks for a resend.
- **An upload answered 409** is taken to mean nothing was made. Clio can answer 409
  after the job was queued (13.5); the next run would then send the same bytes under the
  same name while the first job waits.
- **`status` needs to be able to write** beside the ledger, as SQLite does.
- **The lock reports any failure to lock as "another run is using this folder"**,
  including a file system that does not support locks.
- **`verify_retrieval` looks twice at a source that fails**, and a source's `detail`
  keeps the reason of a failure it later got past.
- **`resubmit` and `abandon` with a config that names another collection** end in a
  traceback, not a message. No secret is in it.
- **An expected source written in decomposed Unicode** in a retrieval check never
  matches. It fails closed.
- **Plain http is allowed to any host the operator lists**, not only local ones, and a
  summary does not say a run went over plain http.
- **On a Linux host** the key file made by `setup_pilot.py` cannot be read by the
  containers until its owner is changed. Not run on Linux.
- **Nothing is pruned, and nobody is told when a run fails.**

### 13.5 Two findings in Clio itself

Neither is in this integration and neither was changed. Both were read in the code, not
run.

- **An answer served from the answer cache loses the "wording aimed at an AI" flag.**
  `api/chat.py` stores and rebuilds cached sources without `instruction_text`. The
  cache also matches by similarity, so an answer written for one wording can be served
  for another, and `/api/v1` does not say which question it was written for.
- **An upload can be answered 409 after its job was queued.** `api/documents.py` turns
  any `RuntimeError` into a 409, including one raised after the job row exists.
