# How Clio retrieves

The textbook way to answer from documents has four steps: cut the files into
passages, turn each passage into a vector, hand the nearest passages to a
model, and trust what the model writes. It is quick to build, and it fails in
ways that are hard to see: a passage that no longer says which policy it came
from, a part number matched by meaning instead of by spelling, last year's
revision ranked beside this year's, a total added up from fragments of a
spreadsheet, a citation nobody checked.

Clio leaves that pipeline in six places. This page says what each one is,
where the code is, what was measured, and what it does not do.

None of the techniques is new on its own. Hybrid search, reranking and
embedding a passage with its context are all known methods, and other tools
use some of them. What this page claims is narrower: Clio does all six, on
your own machine, and every number below can be rerun from this repository.
It makes no claim about any named product.

| | The textbook pipeline | Clio | Where |
|---|---|---|---|
| [1](#1-a-passage-keeps-its-sources-name) | A passage is embedded as bare text. | Each passage is embedded under its source's name, with its section heading carried along. | [embedding_text.py](../services/indexing/embedding_text.py) |
| [2](#2-meaning-and-exact-words-balanced-per-query) | One kind of search for every query. | Meaning and exact words together, balanced per query, then a local reranker. | [retrieval_planner.py](../services/retrieval_planner.py), [reranker.py](../services/reranker.py) |
| [3](#3-the-current-revision-wins) | An old revision competes with the current one. | A replaced document never ranks above its replacement. Copies fold into one result. | [supersede.py](../services/supersede.py) |
| [4](#4-spreadsheets-are-computed-not-read) | A spreadsheet is cut into text and the model adds up what it sees. | CSV and XLSX become typed tables, queried with SQL. | [structured_store.py](../services/structured_store.py) |
| [5](#5-the-answer-is-checked-by-code) | The model's citations are taken on trust, or a second model grades the first. | Code with no model in it checks each answer against the passages it cites. | [answer_check.py](../services/answer_check.py) |
| [6](#6-one-path-for-people-and-agents-on-your-machine) | A chat window first, an API for agents later. | The browser, the API and every MCP tool call one search function, and it runs locally. | [indexer.py](../services/indexing/indexer.py), [mcp_server.py](../services/mcp_server.py) |

## 1. A passage keeps its source's name

A passage that says "the limit is 30 days" carries nothing about which policy
it belongs to. Embedded alone, it looks the same as the 30-day limit in every
other document, and in a collection of similar documents the search cannot
tell them apart.

Clio embeds each passage under a header line naming its source (the file name,
tidied: `harbor-travel_policy rev-c.pdf` becomes "harbor travel policy rev c").
The section heading in force is carried from one page to the next, so a
passage at the top of page 4 still sits under the heading that started on
page 3, and a sentence cut by a page break is finished on the page it starts
on. The reranker reads the same headed text. What people read, and what
keyword search matches, is still the passage as written.

**Measured.** `tests/fixtures/retrieval_hard`: 304 generated documents in 4
collections, 226 questions in 8 categories (near-duplicate documents, answers
late in a long file, answers across a page break, paraphrases, identifiers,
revisions, questions across collections, and questions with no answer). The
embedding model is all-MiniLM-L6-v2 and the reranker is
ms-marco-MiniLM-L-6-v2, the two the image ships with. The figures are from
2026-11-19, before and after the change shipped; the full table is in
[the improvement report](prompts/improvement-report/REPORT.md#numbers).

| Passage embedded as | Reranker | Recall@5 | Recall@10 | MRR |
|---|---|---|---|---|
| Bare text | off | 0.186 | 0.219 | 0.130 |
| Bare text | on | 0.205 | 0.305 | 0.165 |
| Under its source's name | off | 0.738 | 0.829 | 0.583 |
| Under its source's name | on | **0.967** | **0.981** | **0.898** |

Run it yourself (about fifteen minutes each; no model key, no network). The
first command embeds bare text with today's code, which carries later fixes,
so it gives about 0.32 where the table's 0.31 was measured before them:

```bash
python scripts/retrieval_bench.py --fixture tests/fixtures/retrieval_hard --skip-concurrency --multipliers 3 --recipe 1   # bare text
python scripts/retrieval_bench.py --fixture tests/fixtures/retrieval_hard --skip-concurrency --multipliers 3              # as shipped
```

**Limits.** The fixture is generated, and it was built to be hard in exactly
this way: many documents that share a template. A collection of unrelated
documents gains less, because bare passages already differ. The figure is
recall of the right passage, not the quality of a written answer. A collection
indexed before this existed keeps its old vectors until it is re-indexed; the
Sources panel says so and offers to do it.

## 2. Meaning and exact words, balanced per query

Vector search finds passages that mean the same thing. That is the wrong tool
for `ERR_4021`, `QP-8.4` or a quoted phrase, which only match if they are
spelled exactly. Keyword search is the opposite.

Clio runs both for every query and blends them. A small planner, plain code
with no model, reads the query and sets the balance: an identifier, an error
code, a path or a quoted phrase leans on exact words; a full question leans on
meaning; anything else gets the deployment's default. The result carries the
balance used and the reason, so a surprising ranking can be explained.

Identifiers get their own handling in the keyword index. `QP-8.4` is indexed
as its pieces and also as one joined word, so it is not reduced to "qp" and
matched by every quality procedure. On a copy of a real collection of 32,766
passages, 300 identifiers were sampled from its own text: the passage holding
the identifier ranked first for 272 of 287, against 171 before the change
(recorded with the change, commit `eb5b089`).

A cross-encoder then rereads the best candidates (three times as many as were
asked for, at most 50) against the query and reorders them. It runs on ONNX
on the same machine. No answer model is involved at any point, which is why
Find works with no model connected.

**Limits.** The reranker costs time: on a laptop CPU, about 0.4 seconds
against 0.02 without it, on the small fixture in
[QUALITY_PILOT.md](QUALITY_PILOT.md). Under a burst of calls, a search that
cannot get a reranker slot in time answers in the first-stage order and says
so (`retrieval.reranked: false`), because a bounded wait matters more to an
agent than the last few points of ordering.

## 3. The current revision wins

A collection of real records holds revision C and revision D of the same
procedure. To a search engine they are two documents about the same thing, and
the older one often matches the question's wording better.

In Clio an owner marks a document as replaced by another (Clio suggests likely
pairs from file names and identical text; a person confirms). After that, a
passage from the replaced document never ranks above its replacement's best
passage in the same results, and every result from it is labelled with what
replaced it. It is demoted, not hidden: it still answers when it is the only
match, and a request can ask for it.

Copies are handled in the same place. A result whose text is a near-duplicate
of a higher-ranked one is folded into it, and the survivor lists where else
the text appears, so a boilerplate paragraph repeated in forty files takes one
place in the results. Two passages that differ in a number or in a word such
as "not", "must" or "unless" are never treated as copies.

**Measured.** On `retrieval_hard` with the reranker, the share of revision
questions where the current passage was found with no replaced one above it:
35% before any of this, 100% now. With the marks ignored it is 70%. The trace
of each failure is in [QUALITY_PILOT.md](QUALITY_PILOT.md#why-a-quarter-of-revision-questions-were-unsafe-and-what-changed-2026-12-03).

**Limits.** The rule acts on marks. An informal note that restates an old
value and that nobody has marked still ranks on its wording, and Clio does not
guess: text alone cannot tell an out-of-date note from a sibling part whose
current value happens to be the same.

## 4. Spreadsheets are computed, not read

Ask a passage search for the total of a column and the model receives a few
fragments of the sheet and adds up what it can see. It will answer with
confidence and be wrong.

Clio never cuts a CSV or XLSX file into passages and never embeds one. Each
sheet becomes a typed SQL table, with the real header found under whatever
preamble rows sit above it. Counts, sums, filters and rankings run as SQL, in
the app's Ask and through the MCP table tools. The query is confined: one
statement, read-only, the collection's data tables and nothing else, stopped
after five seconds.

So that rows can be found without a model, Find also returns the rows that
hold every word of the query (a customer, an invoice number, a SKU), ahead of
the passages.

**Limits.** With a model connected, the model writes the SQL, and a wrong
query gives a wrong number computed exactly. Each table step and the rows it
returned are listed under the answer, in Search activity, so the working can
be read.

## 5. The answer is checked by code

After every answer, cached ones included, a check with no model in it reads
each sentence. For a sentence that cites a source, every figure, date,
identifier and quoted string in it must be in the passage it cites. For a
sentence that cites nothing, every such specific must be somewhere in the
evidence the model was given. A sentence that fails is marked "not found in
the cited passage". It is not removed or rewritten.

The reason for code is that a second model grading the first only moves the
trust problem. The check is about 200 lines of standard-library Python, it
gives the same result every time, and it can be run on its own:

```bash
python scripts/check_answer.py case.json
```

**Limits.** It checks specifics and unambiguous negation/prohibition inversions,
never general meaning or reasoning. Written-out numbers (including compounds like
"twenty-five" and "two hundred fifty") are normalized and checked alongside
digits, while ambiguous prose words ("one", "once", "single") and "not found"
meta-statements are left alone so fair paraphrases do not false-alarm. A sentence
that attaches a real figure to the wrong entity still passes. The full list, and
a standing invitation to get an unsupported specific past it, is
[the answer check challenge](CHALLENGE.md).

## 6. One path for people and agents, on your machine

Search in the browser, the passages behind an answer, the app API and every
MCP tool an agent calls all go through one function,
`DocumentIndexer.search`. An agent in Claude Code or Cursor gets the same
ranking, the same revision labels and the same table tools a person gets in
the app. A document held in quarantine is filtered there, so no surface can
return it from a search.
`deep_search` runs several focused searches for a multi-part question and
reports which parts found strong evidence, weak evidence or none
([AGENTIC_RESEARCH.md](AGENTIC_RESEARCH.md)).

All of it is local. The embedding model, the keyword index and the reranker
run on the machine and ship inside the image, so a fresh install searches
with no download. Each collection is plain files: a SQLite database and a
FAISS index. A hosted answer model, if you connect one, receives only the
passages it is asked about, and `OFFLINE_MODE=1` turns off cloud providers
and model downloads entirely ([AIRGAP.md](AIRGAP.md)).

**Limits.** One path means that path is load-bearing: a defect there reaches
every surface at once, which is why the benchmark above is rerun after any
change to chunking, embedding or reranking. Spreadsheets are the one
exception to the single path, for the reason in section 4.

## What this page does not claim

- That Clio retrieves better than any particular product. Nothing here was
  measured against one.
- That the benchmark figures carry over to your documents. They compare
  configurations on generated fixtures. To measure your own collection, the
  method is in [QUALITY_PILOT.md](QUALITY_PILOT.md): a question set written
  with the people who know the records, scored by a reviewer.
- That a checked answer is a correct answer. The check catches invented
  specifics. A person still reads the cited passage and owns the decision.

How the pieces fit together in the code is in
[ARCHITECTURE.md](ARCHITECTURE.md#retrieval).
