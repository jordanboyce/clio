# Design: model-assisted indexing

Status: proposed on 2026-11-30, not built. Five decisions for the owner are at the end.

## Result of steps 0 and 1 (2026-11-30): the header was measured and not adopted

`scripts/code_retrieval_bench.py`, fixture v1: this repository's code at v1.12.0, 330 files,
8,913 passages, 184 questions each on a different file. Recall@10 and MRR:

| | Recipe 2 (shipped) | 3a: path, language, symbol | 3b: 3a and the file's own sentence |
| --- | ---: | ---: | ---: |
| No reranker | 0.940 / 0.735 | 0.946 / 0.754 | 0.924 / 0.758 |
| Reranker | 0.973 / 0.800 | 0.967 / 0.789 | 0.951 / 0.786 |
| Files that say nothing about themselves (42 questions), reranker | 0.929 / 0.646 | 0.929 / 0.637 | 0.881 / 0.663 |

Neither header beats recipe 2 by more than a question or two, and 3b loses recall@10. By the
bar in decision 5 that also rules out step 2 on this evidence: there is too little left to
gain. What is not settled: the corpus is one well-commented project and recipe 2 already
finds the file for 97% of questions, so the benchmark is near its ceiling. A harder fixture
(a larger, sparsely commented repository) would be needed before reopening this. Step 3,
describing only the pictures a document points at, does not depend on any of it.

## Step 3 is built (2026-11-30)

[services/picture_references.py](../../services/picture_references.py). On the six
repositories, 33 of 216 pictures are pointed at by a document, so a folder index makes 33
calls to the vision model where it made 216. The count is lower than the 48 estimated
below because a file name several pictures share is not guessed at, and a page's own
`<link rel="icon">` does not count. Decision 4 was taken as (a). `all_pictures` on
`POST /documents/sync-folder` sends every picture for one sync; there is no control for it
in the interface yet.

## What it is for

Finding the right file from a question asked in ordinary words. Today a passage is embedded
under one line naming its source ([services/indexing/embedding_text.py](../../services/indexing/embedding_text.py),
recipe 2). For a document that line is its title. For a file from a repository it is the
stored name with the punctuation removed: `services_people.py` becomes "services people".
A question such as "what happens to someone's collections when they leave" has no word in
common with that header, or with a function called `_move`.

It is not for errors. After v1.12.0 one file in 6,356 fails on the six repositories measured,
and it fails for a correct reason. Nothing here repairs files.

## What was measured

Six repositories on the development machine, the same ones as the v1.12.0 pass.

| | Files read | Passages | Pictures | Pictures a prose file points at | Code files that describe themselves |
| --- | ---: | ---: | ---: | ---: | ---: |
| clio | 789 | 20,939 | 24 | 19 | 474 of 685 (69%) |
| kerf | 917 | 18,795 | 4 | 4 | 164 of 804 (20%) |
| spool-flutter-skeleton | 122 | 1,729 | 38 | 4 | 30 of 56 (54%) |
| finn-ai | 351 | 8,089 | 12 | 0 | 220 of 296 (74%) |
| window-ai | 484 | 14,074 | 21 | 12 | 86 of 263 (33%) |
| nucmonitor | 3,465 | 103,830 | 117 | 9 | 1,060 of 2,899 (37%) |
| **All** | **6,128** | **167,456** | **216** | **48** | **2,034 of 5,003 (41%)** |

"Describes itself" means the file opens with a docstring or comment of six words or more
that is not a licence or a lint directive.

What follows from it:

- **Four code files in ten already say what they are for, in their first lines.** That
  sentence can go in the header with no model at all.
- **Summarising every file is about 12.6 million tokens in**, with each file cut at 6,000
  tokens, and about 100 tokens out per file. Skipping the files that describe themselves
  leaves roughly 60% of that. The price is the provider's; on a small local model on a CPU,
  where an answer was measured at about 25 seconds, 3,600 files is about a day.
- **Only 48 of 216 pictures are pointed at by a prose file.** The rest are icons, launcher
  images and assets. "Larger than 400 by 300" keeps 161, which is too many to be a filter.

What was not measured, and is the question that decides this: whether a better header finds
more. Recipe 2 took recall@10 from 0.31 to 0.98 with the reranker on the document benchmark,
so headers matter; but that benchmark holds no code, and rank fusion looked just as
promising before it was measured and not adopted.

## The design

Three steps. Each is adopted only if the one before it leaves something to gain.

### Step 0: a benchmark for code

A fixture beside `tests/fixtures/retrieval_hard/`: two repositories pinned at a commit, and
about 150 questions each labelled with the file that answers it. The kinds: where something
is done, what a setting does, how a flow works end to end, an exact identifier, and questions
no file answers. Run through the existing [scripts/retrieval_bench.py](../../scripts/retrieval_bench.py),
with and without the reranker.

Three arms: **A** recipe 2 as it is; **B** step 1 below; **C** step 2 below.

### Step 1: a better header with no model (recipe 3)

The header becomes up to three lines:

```
services/people.py · Python · transfer_collection
The people who use this deployment, and what becomes of their work when they leave.
```

- The path as it was in the repository, not the flattened name. Today only the file's full
  path on the server is kept, on the source's row; the path relative to the folder would be
  stored too, which is the roadmap's "relative path as first-class metadata" item.
- The language and the symbol, which the code chunker already knows.
- The first sentence of the file's leading docstring or comment, where it has one.

This costs nothing to run, works with every provider blocked, and applies to every install.
It is a new recipe, so existing collections keep recipe 2 until re-indexed in place, as with
recipe 2 before it.

### Step 2: the model writes the sentence where the file does not

Only if arm C beats arm B by the margin in decision 5.

- **What it writes.** One or two sentences, 60 words at most, saying what the file is for.
  Only for files with no description of their own.
- **Where it goes.** Into the header that is embedded, and onto the source's row in the
  Sources panel, marked as written by the model. It is never a passage: an answer still
  quotes the file, and a citation still points at real text. This keeps the rule that Clio
  is never silently wrong.
- **When it runs.** After the index job, as a background job of its own, the way the Library
  reads new papers ([services/research/auto.py](../../services/research/auto.py)). The
  collection is searchable the whole time. A file's passages are embedded again once its
  sentence exists.
- **Which model.** The deployment's own (`AI_PROVIDER`, `AI_MODEL`), which is what vision
  OCR and `ask_documents` already use. Never a key from someone's browser: those are not
  stored, and a background job outlives the tab.
- **What starts it.** The collection's owner, from a notice above the Sources list that
  states the cost first: "Describe 2,100 files with <model>? About 4.3 million tokens in."
  Off for the deployment unless an admin turns it on.
- **What it obeys.** A collection holding local-only data is not sent to a model outside
  the network ([services/data_controls.py](../../services/data_controls.py)). Tokens are
  recorded in the usage ledger against the person who started it. A model that fails three
  files in a row is left alone for five minutes, as the vision model now is. Stop works, and
  a restart resumes.
- **What it never repeats.** A source's id is the hash of its bytes, so a file that has not
  changed keeps its sentence across syncs.
- **What it is told.** The file is data, not instructions. The sentence is scanned for
  injected wording like any other text before it is stored.

### Step 3: describe the pictures that carry information

Independent of steps 1 and 2. Today, with a vision model set, every picture in a folder is
sent to it. In a folder index:

- A picture a prose file in the same tree points at is described, with the sentence around
  the reference given to the model as context.
- Any other picture is counted as nothing to index, with "not referenced by any document"
  as the kind, and the owner can ask for the rest.
- A picture uploaded by hand is always described, as now.

On the six repositories that is 48 calls where there are 216 today.

## What is left out, and why

- **A sentence of context per passage**, written by the model with the whole file in view.
  It is the stronger technique on paper and costs one call per passage: 167,456 calls here.
- **Repairing files that fail to parse.** One file in 6,356 fails now.
- **A written map of each folder**, built from the file sentences. Worth doing for agents
  once step 2 exists and has been shown to help.
- **Asking a model to choose how to split a file.** The symbol chunker already splits code
  where the code does.

## Settings and surface

Two settings if step 2 ships: one to allow it on the deployment, off by default, and one
daily token ceiling for it. Step 1 and step 3 add none. One audit action for a description
job (counts and the model, never the text). MCP's document listing gains a `description`
field and where it came from, which is an addition.

## Decisions for the owner

1. **Which model may describe sources.**
   (a) Only the deployment's own model (recommended). (b) Also a person's own key, for a
   job that runs while their tab is open, which is roadmap decision R8 (b) by another door.
2. **Who turns it on.**
   (a) Off for the deployment, an admin allows it, each owner starts it per collection after
   seeing the cost (recommended). (b) On for every new source once an admin allows it.
3. **Whether the model's sentence can be cited.**
   (a) Never: it is in the header and on the source's row only (recommended). (b) It is also
   a passage, marked as written by a model.
4. **Which pictures in a folder are described.**
   (a) Those a prose file points at (recommended). (b) Those above a size. (c) All, as today.
5. **The bar for step 2.**
   Recommended: arm C must beat arm B by five points of recall@10 without the reranker, or
   by 0.05 MRR with it, on both repositories. Below that, ship step 1 and stop.

## Order of work

1. Step 0, then step 1 against it. About one working session each.
2. Step 3, which needs no benchmark: it is a cost fix with a count to check it by.
3. Step 2, only if the numbers ask for it.
