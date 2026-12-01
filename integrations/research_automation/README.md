# Research automation for Clio

An optional command-line client of Clio's app API (`/api/v1`). It takes the PDF,
Markdown and text files in a folder you choose, uploads the new and changed ones to one
collection, waits for Clio to index them, and proves each one can be found by search.
It writes a report of what happened to every file.

It is not part of Clio. Clio does not import it, and Clio's image does not contain it.

The design and its limits are in
[docs/RESEARCH_AUTOMATION.md](../../docs/RESEARCH_AUTOMATION.md). What has been tested,
and against what, is in
[docs/RESEARCH_AUTOMATION_EVIDENCE.md](../../docs/RESEARCH_AUTOMATION_EVIDENCE.md).
How to set it up, run it, back it up and switch it off is in [RUNBOOK.md](RUNBOOK.md).

**Status: pilot, at the end of phase 6. NOT VERIFIED for use.** It has been run against
Clio's own server code, in a throwaway instance on the developer's machine, with a small
local model answering. It has not been run against an operator's Clio, corpus, collection
or model, and that run is what its gate asks for.

It can be run again and again on the same folder, it picks up where a stopped run left
off, and when you switch it on it drafts a cited briefing from the sources it has proven.
It can also be run as an Airflow DAG: see [Under Airflow](#under-airflow).

## What you need

- Python 3.11 or newer. Nothing else: it uses the standard library only.
- A Clio deployment and a collection made for this pilot.
- A registered app, granted that collection and allowed to add documents. An admin
  makes one in **Admin → Registered apps**. The key is shown once.

## Set up

1. Copy `config.example.toml` to a folder outside version control and fill it in.
2. Give it the key, in the environment or in a `.env` file beside the config:

   ```bash
   export CLIO_RESEARCH_APP_KEY=clio_app_...
   ```

   There is no `--key` option. An argument can be read by other processes on the host
   and is kept in shell history.

## Use

Run these from this folder, or install it with `pip install -e .` to get the
`clio-research` command.

```bash
# Check the app's access. Reads only.
python -m clio_research preflight --config /path/to/research.toml

# Show what the folder holds and what it would be called in Clio. Writes nothing.
python -m clio_research run --config /path/to/research.toml --dry-run

# Do it. Run it again whenever the folder changes.
python -m clio_research run --config /path/to/research.toml

# What the ledger holds: each source's proven version, and anything unfinished. Asks nothing of Clio.
python -m clio_research status --config /path/to/research.toml

# Send one source again on the next run (see "When a run needs you").
python -m clio_research resubmit --config /path/to/research.toml --source local:reports/q3.txt

# Close a run that Airflow started and will never finish (see "Under Airflow").
python -m clio_research abandon --config /path/to/research.toml --run 20261201T101500Z-1a2b3c4d
```

`--verbose` logs each step to stderr. `--json` prints the result of a run as JSON.
`--regenerate` runs the retrieval checks and drafts the briefing afresh even though
nothing changed; the questions are put to the model again, which may cost again.

| Exit code | Meaning |
| --- | --- |
| 0 | Every source is proven, and any checks and briefing you configured went through |
| 1 | The run failed: Clio refused the app, could not be reached, or a file could not be written |
| 2 | The configuration is wrong, or there is no key |
| 3 | Incomplete: a source is not proven, a retrieval check missed, or a briefing was rejected or cut short |
| 4 | A source needs a person to look before anything more is sent for it |
| 5 | Not started: another run is using this state folder, or a run started by Airflow is still open |
| 130 | Stopped by hand (Ctrl-C). The next run carries on from where it stopped |

## Running it again

- **Nothing changed.** No upload, no search, no model call. The run reads the app's
  access and the collection's listing, confirms each document is still there, and ends
  `no_change`. One exception: if the last briefing for these inputs was cut short before
  it was settled (the model failed twice on a question, say), the questions are put
  again, within the same limits, until a draft is complete or rejected.
- **A file changed.** Only that file is uploaded, under the same name as before, so Clio
  replaces its earlier version. It becomes the source's current version only once its
  new text has been read back and found by search. This holds too when the earlier
  version was indexed and could not be proven (`not_retrievable`): the edit is sent.
- **A file was removed from the folder.** It is listed under `missing_from_input` in the
  summary, whether it had been proven or an upload for it was left unfinished. Its
  document stays in Clio. This tool never deletes anything.
- **A folder under the source folder cannot be listed.** The run fails at the snapshot
  and sends nothing: going on would take the files in it for removed.
- **A document was removed in Clio.** The source is reported as `drifted`. It is not put
  back unless you `resubmit` it.
- **The same bytes at two paths.** One upload carries both, because Clio keeps each
  file's bytes once. The second is reported as `duplicate_of` the first.
- **A file Clio could not index.** It is not sent again while its bytes are the same.
  The earlier failure and Clio's reason are carried into each summary. Save the file
  again, or `resubmit` it. A file that ended `absent_after_index` is looked for in the
  listing on every run, so a document released from review is taken up without a resend.

## Retrieval checks and the briefing draft

Both are optional, and both work only inside the documents a run has proven. If any
source in the folder is not proven, neither a check nor a question is put.

**Retrieval checks** are searches you write, each with the source you expect it to find:

```toml
[[retrieval_checks]]
id = "rail-fares"
query = "rail fares"
expect_source = "local:policy.md"
```

They are searched within the run's proven documents. The results go to
`retrieval.json`: document ids, ranks and scores, and no passages. A check that does not
find its source ends the run `incomplete` and no briefing is drafted.

**The briefing** uses the Clio deployment's own model, through Clio. It is off until
you turn it on:

```toml
[briefing]
enabled = true
title = "Travel and expenses"

[[briefing.questions]]
id = "rail"
text = "What is the rail fare limit?"
```

Only turn it on for a corpus that model is allowed to read. Each question is put with
the run's proven documents named, so Clio retrieves passages from those documents and
no others. Clio's own prompt also carries the collection's name and description and any
expertise packs attached to it; those are not sources, and this tool cannot see them.
The result is `briefing.md` and `briefing.json`, both marked as a draft.

What the tool checks in an answer, by comparing ids:

- every citation in the answer matches a source Clio returned. Citations are read in
  the forms Clio's own check reads: `[Source 1]`, `[Source 1, Source 2]` and
  `[Source 3: file, page 4]`, in any letter case;
- every source Clio returned is one of the run's proven documents;
- the answer is not empty.

If any of these fails, there is no briefing. What was received is kept under
`diagnostic/`, in files named `INCOMPLETE-briefing.*`, and the run ends `incomplete`.

What it does **not** check: whether a cited passage supports the sentence it is attached
to. That is for the person reviewing the draft. An answer with no citations is shown as
it came, with the number of sources Clio returned for it. It may be saying the documents
do not establish the point, which is a finding. It may also be the model failing to
answer: Clio reports that as ordinary text. The draft's first lines count the answers
with citations and those without.

The model's answer is written into `briefing.md` as plain text. Characters that would be
Markdown or HTML are escaped, so an answer cannot draw a heading, a link, an image or a
"checked" line of its own there. `briefing.json` has it exactly as it came. Each answer
is labelled with the model that wrote it, or as served from Clio's answer cache. A cached
answer was written for an earlier, similar question, and does not carry Clio's flag for
wording aimed at an AI.

In `briefing.json` three things are kept apart for each question: `model_output` (the
model's words), `returned_sources` (passages Clio quoted from the documents), and
`checked` (what this tool worked out).

When a new draft is made:

| Situation | What happens |
| --- | --- |
| Sources, questions and settings as in an earlier completed draft | No question is put. The summary points to that draft |
| A source, a question, `depth` or `top_k` changed | A new draft, with its own id. Earlier drafts are left as they were |
| `--regenerate` | A new draft with its own id, asked with Clio's answer cache off |
| The last draft for exactly these inputs was rejected | Not asked again; the summary says so. `--regenerate` tries again |
| The last draft was cut short (attempts used up, a budget spent, the scope changed) | Asked again on the next run, within the limits below |
| The earlier completed draft's file is no longer on disk | Not pointed to and not asked again: the run ends `incomplete` (`earlier_draft_missing`). `--regenerate` makes a new one |
| Clio has no model configured | The run is retrieval-only and still succeeds. One request is made to find this out |

Spending is bounded, not prevented:

- A question is put at most `max_attempts_per_question` times (default 2), and a run
  makes at most `max_ask_calls_per_run` calls (default 20).
- An answer that arrives is saved at once and never asked for again by that draft, even
  if the process dies straight afterwards.
- **A call whose answer is lost on the way back may have been paid for, and the retry may
  be paid for again.** Clio offers no way to ask whether a question was already
  answered. The bounds above are what limit this.
- A spent daily budget stops the asking at once. It is not retried.

A briefing is never sent anywhere and never added to the collection.

## Stopping and starting

Every step is written to the ledger before the next request is made, so a run can be
stopped at any point, including by killing the process.

- **Stopped while waiting for a job.** The job id is in the ledger. The next run waits
  for that job; it does not upload the file again.
- **A job that outlasts `job_deadline_seconds`.** The run ends `incomplete` and leaves
  the job running in Clio. The next run waits for it again.
- **Clio, or a gateway in front of it, answers 502, 503 or 504 while a job is followed.**
  The job is asked about again until `job_deadline_seconds`, then left for the next run
  with its id kept. Only a 404 for the job means it is gone.
- **Stopped by hand (Ctrl-C).** Exit 130, and the run is recorded as `incomplete`
  whatever had been proven by then.
- **Stopped after an upload was sent and before its answer was saved**, or the answer
  never arrived, or Clio answered with a server error. A job may or may not exist, and
  Clio gives an app no way to list jobs. The next run looks for the document itself for
  `reconcile_window_seconds`. If it is there, holding the bytes that were sent, the run
  carries on. If not, see below.
- **Two runs at once.** The second is refused (exit 5). The lock is the operating
  system's own, so it is released the moment a process dies and is never broken for
  being old.

## When a run needs you

Exit 4 means a source is in one of these states, and nothing more will be sent for it
until you act. Other sources are not held up.

| State | What happened | What to do |
| --- | --- | --- |
| `needs_reconciliation` | An upload's answer was lost or unclear, and the document has not appeared | Look at the job list in Clio for the upload name in the summary. If a job for it is waiting or running, run again later. If there is none, or it failed, `resubmit` the source |
| `unknown` | Clio no longer answers for the job, or the listing could not be relied on | The same |
| `version_unconfirmed` | A document has the source's name but not the id its bytes should give | Open the document in Clio. If it is an older version, `resubmit` |
| `drifted` | A document proven earlier is no longer listed under its name | If it should be there, `resubmit` |

`resubmit` is a decision to upload again. Before making it for a lost answer, check in
Clio that no job for the file is still waiting or running: sending the same file while
its first upload is still in the queue is the one thing this tool cannot rule out for you.
The command checks nothing in Clio itself. It is refused while a run started by Airflow
is open, and the request stays in force until Clio has taken the upload or answered for
the file: an upload turned away because the queue was full does not use it up.

## What a run leaves behind

Under `state.dir`:

```text
ledger.sqlite3                       each source's proven version, and how far each upload got
run.lock, run.lock.info              the lock, and a note of who took it last
artifacts/snapshots/<aa>/<sha256>    the exact bytes that were uploaded
artifacts/runs/<run_id>/manifest.json                 the inputs this run was bound to
artifacts/runs/<run_id>/summary.json, summary.md      what happened, however the run ended
artifacts/runs/<run_id>/retrieval.json                the retrieval report
artifacts/runs/<run_id>/briefing/<generation_id>/     briefing.md, briefing.json: complete drafts only
artifacts/runs/<run_id>/diagnostic/<generation_id>/   answers as received; INCOMPLETE-briefing.* if rejected
```

One state folder serves one collection on one Clio host. Pointed at another, the tool
refuses to start and says which it belongs to. On Windows keep `state.dir` short: a run
checks at its start that its longest file name fits the system's path limit, and
refuses to start if it does not.

`summary.json` (schema 4) has `schema_version`, `run_id`, `status`, `collection_id`,
`clio_host`, `snapshot_id`, `started_at`, `finished_at`, `counts`, `stages`,
`stages_not_reported`, `sources`, `missing_from_input`, `retrieval`, `briefing` and
`limitations`. Each source has
`source_id`, `upload_name`, `size`, `content_sha256`, `state`, `job_id`, `document_id`
and `detail`. `retrieval` and `briefing` say how each ended and where its file is. An
entry of `missing_from_input` has `unfinished`: the state and job id of an upload left
open for that source, or null.

The ledger, the summary and the retrieval report hold names, hashes, states and the
reasons Clio gave. They hold no source text, none of the model's words and no key. A
few short pieces of text chosen by whatever answered are kept: an error code, a request
id, and for a refused request up to 300 characters of what Clio said was wrong. Each is
cut to length, put on one line, and has the key taken out of it first.
Three places do hold text, on purpose: the snapshot folder (the sources themselves),
and the `briefing/` and `diagnostic/` folders (answers, and the passages Clio quoted).
Treat those with the care the sources need.

Nothing here is pruned automatically. Keep the state folder on local disk on one host,
and back it up as a whole while no run is under way. [RUNBOOK.md](RUNBOOK.md) says what
may be cleared by hand, and how a backup and a restore were done.

## Under Airflow

Optional. [airflow/](airflow/README.md) holds a DAG with one task for each stage and a
last task that writes the summary, and a Docker Compose stack to run it on one machine:
Airflow 3.4.0, PostgreSQL, the LocalExecutor, a login-protected UI on `127.0.0.1` only.
No schedule: a person triggers each run.

The DAG adds nothing to what a run does. It calls the same code as `clio-research run`,
one stage at a time, and shares its ledger and its lock. What differs:

- A run belongs to the Airflow run that started it. Clearing a task runs that stage
  again for the same run and the same snapshot of the folder. To take in edited files,
  trigger a new run.
- While a run started by Airflow is open, `clio-research run` is refused (exit 5).
- If an Airflow run is deleted or marked failed before its last task ran, the run it
  started stays open. `clio-research abandon --run <id>` closes it. Its unfinished
  uploads are picked up by the next run, like any others.
- A run whose stage never reported (a task killed at Airflow's time limit) is
  `incomplete`, and the summary lists the stage under `stages_not_reported`.

Setup, the stack's limits and what to do when a run is red are in
[airflow/README.md](airflow/README.md). It is a pilot setup, not a production one.

## What each source can end as

| State | Meaning |
| --- | --- |
| `verified` | Indexed, its text read back, and found by a search limited to that document, in this run |
| `current` | Verified in an earlier run, unchanged since, and its document is still listed |
| `duplicate_of` | The same bytes as another source, whose document carries both |
| `empty_local` | The file is empty. It was not uploaded |
| `rejected_local` | Too large, unreadable, or a link to somewhere outside the folder |
| `refused` | Clio refused the file when it was uploaded |
| `failed` | Clio's indexing job failed on this file. `detail` has Clio's reason and fix |
| `absent_after_index` | The job finished without a failure, and no document is listed |
| `job_failed` | The job ended failed or cancelled and the document is not there. Tried again next run |
| `ingest_timeout` | The job did not finish in time. It was left running; the next run waits for it |
| `not_retrievable` | Indexed, but its text could not be read back or found. Checked again next run |
| `not_submitted`, `unavailable` | Clio said no before any job was made. Tried again next run |
| `submitted` | Sent, with a job id, and the run stopped before the job ended |
| `snapshotted` | Not attempted, because the run stopped before reaching it |
| `needs_reconciliation`, `unknown`, `version_unconfirmed`, `drifted` | See "When a run needs you" |

`absent_after_index` has two possible causes that Clio's app API does not tell apart:
the file held nothing to search, or it is held for review by the content rules. Look at
the collection in Clio to find out which.

## Safety

- Certificates are always verified. Plain `http://` is refused unless the host is
  listed in `clio.allow_insecure_http_hosts`.
- Redirects are never followed, so the key cannot be sent to another host.
- The tool only ever adds or replaces documents under names it derives from your file
  paths. It never deletes a document, and it never touches a collection's settings.
- An upload is repeated on its own only when Clio's answer shows nothing was made: no
  connection, or a rate limit. Never after a lost answer or a server error.
- Reads that fail in passing are repeated a few times, honouring `Retry-After`. A
  refused key is tried once.
- A file edited while a run is under way does not change what is indexed: the run
  uploads the copy it took at the start.
- It does not use `HTTP_PROXY` or `HTTPS_PROXY`. It connects to Clio directly.
- The key file is UTF-8 text. A file in another encoding is refused with that reason (the
  `>` of Windows PowerShell 5.1 writes UTF-16), and a file that is there and cannot be
  read is reported as that, not as a missing key.
- The package's log has the key scrubbed from messages and tracebacks, as it is written.
  A copy in another encoding would not be recognised.

## Tests

```bash
python -m pytest integrations/research_automation/tests -q     # from the repository root
```

The path matters. A bare `python -m pytest` at the repository root runs Clio's own tests
and not these: the two suites are kept in separate processes, in CI as well.

Every test runs against `tests/ra_fixture_server.py`, a stand-in for `/api/v1` written
from reading Clio's code. Passing them shows the client does what it was written to do
against that description. It is not evidence about a real Clio deployment. In phase 6
the stand-in hid two defects that real Clio code showed at once: it matches a search by
substring where Clio drops common words, and it never produced a file name too long for
Windows. `tests/test_ra_review_*.py` and `tests/test_ra_paths.py` hold the cases an
independent review and that live run found.

The DAG has tests of its own, which need the Airflow image, and a script that drives a
running stack. Both are described in [airflow/README.md](airflow/README.md#tests).
