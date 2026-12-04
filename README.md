# Clio

**The knowledge base that marks its own made-up numbers.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Container image](https://img.shields.io/badge/ghcr.io-jordanboyce%2Fclio-24292f?logo=docker&logoColor=white)](https://github.com/jordanboyce/clio/pkgs/container/clio)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white)

Clio is a self-hosted knowledge base for people and for the AI agents they
use. Add documents, ask questions that are answered with citations, find the
exact passage, and hand the same knowledge to Claude, ChatGPT, Claude Code,
Codex, Cursor or any other MCP client.

Every answer is checked after it is written, by code with no model in it. A
sentence whose figures, dates, identifiers or quotes are not in the passage
it cites is marked, and so is a specific that no retrieved passage holds. AI
answers you can check, not AI answers you have to trust.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/01-ask-cited-answer-dark.png">
  <img src="docs/screenshots/01-ask-cited-answer.png" alt="Clio's Ask view: a question about equipment checkouts answered in two sentences, each ending in a Source citation chip, a strip of the five sources under the answer, and the Review evidence panel showing a cited passage beside a thumbnail of the PDF page it came from, with the chart embedded in that page under it." width="100%">
</picture>

## The promise

- **No accounts, no telemetry, no cloud you have to trust.** Indexing, search
  and reranking run on your machine. A hosted model you choose sees only the
  passages it is asked about, and `OFFLINE_MODE=1` turns off cloud providers
  and model downloads entirely.
- **Never silently wrong.** Answers cite `[Source N]`, say when the sources do
  not settle something, and carry the check above. An answer that cites
  nothing says where it searched.
- **MIT, one image, nothing to configure.** The same container runs on a
  laptop, a team server or an air-gapped network.

Think the check can be fooled? [Catch Clio lying](docs/CHALLENGE.md): get a
made-up specific past it and your name goes on the page. It runs with no
server and no model: `python scripts/check_answer.py case.json`.

## How it retrieves

The textbook way to answer from documents is to cut them into passages, embed
them, hand the nearest ones to a model and trust what it writes. Clio leaves
that pipeline in six places, and each one is measured or open to checking in
this repository.

| The textbook pipeline | Clio |
|---|---|
| A passage is embedded as bare text, so "the limit is 30 days" no longer says whose limit. | Each passage is embedded under its source's name, with its section heading carried along. On the benchmark in this repository, recall@10 went from 0.31 to 0.98. |
| One kind of search for every query. | Meaning and exact words together, balanced per query: a part number or a quoted phrase leans on exact words, a question on meaning. A local reranker orders the best candidates. |
| Last year's revision competes with this year's. | Mark a document as replaced and none of its passages ranks above its replacement's. Near-identical copies fold into one result. |
| A spreadsheet is cut into text and the model adds up what it sees. | CSV and XLSX become typed tables. Counts, sums and rankings run as read-only SQL. |
| The model's citations are taken on trust, or a second model grades the first. | Code with no model in it looks for every figure, date, identifier and quote in the passage the sentence cites. |
| A chat window first, an API for agents later. | The browser and every MCP tool call the same search function, and it runs on your machine. |

None of these techniques is new on its own; the claim is that Clio does all
six and shows its working. The numbers, how to rerun them and what each piece
does not do are in [How Clio retrieves](docs/RETRIEVAL.md).

## Try it in two minutes

No documents, model or API key needed.

```bash
docker run -d --name clio -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:slim
```

1. Open http://localhost:8473 and choose **Explore with sample documents**.
   Four short fictional records land in a collection of their own: a policy,
   an amendment that changes it for one group, an older desk note that
   disagrees with the amendment, and a checkout register.
2. Pick a suggested question. With no model connected it runs as a **Find**
   search and shows the passages that answer it. Connect a model (an API key,
   or Ollama on this machine) and the same questions get cited, written
   answers. Two of them ask about facts the records leave out, to show an
   answer saying so rather than guessing.
3. Hand the same records to your agent. In Claude Code:

   ```bash
   claude mcp add --transport http clio http://localhost:8473/mcp
   ```

   Then type `/mcp__clio__try_clio`, or paste:

   > Using the clio tools, audit the equipment register in the "Sample:
   > equipment policy" collection against EQ-17 and its amendment. For each
   > checkout, say which rule applied and whether it was on time, late,
   > covered by an approved extension, or is still out past its due date.
   > Cite the document behind each rule, and tell me what the records can't
   > settle. Write the result to audit.md.

   The records have a definite answer: four checkouts came back late with no
   extension, three were late but covered by one, and one is still out. Leave
   **Connect → Try it** open and watch each tool call arrive.

When you are done, delete the *Sample: equipment policy* collection and add
your own sources.

## Install it for real

```bash
docker run -d --name clio --restart unless-stopped -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

Your sources, indexes and settings live in the `clio-data` volume, so the
container can be replaced at any time: to update, pull the image, remove the
container and run the same line again. `:latest` (1.3 GB) adds OCR for scanned PDFs and audio transcription
to everything in `:slim` (0.45 GB). On a server with an NVIDIA GPU, `:gpu` (or `:bge-gpu`, built around bge-small) runs
search, reranking and transcription on it, several times faster: add `--gpus all`
to the line above and end it with `:gpu`
([Running on a GPU](docs/DEPLOYMENT.md#running-on-a-gpu)). Each release is also
tagged by version (`:1.19.0`, `:1.19.0-slim`, `:1.19.0-gpu`).

Prefer Python? `pip install -r requirements.txt -c constraints.txt && python main.py`
(3.12 or newer). Building from source, the `bge` images, PaaS hosting and the offline
bundle are in [the full guide](docs/GUIDE.md#quick-start).

## Connect your AI tools

Every MCP client uses one endpoint, `http://localhost:8473/mcp`. The
**Connect** tab issues a personal token per device (read-only by default,
scoped to the collections you choose, revocable) and writes out the exact
settings for more than forty clients: Claude Code, Claude Desktop, claude.ai,
ChatGPT, Grok, Codex, Cursor, VS Code, Windsurf, Zed, Gemini CLI, Hermes
Agent, n8n, LangChain, the MCP SDKs and more.

Agents get search, `deep_search` for multi-part questions, exact-string
lookup, SQL over spreadsheets, whole-document reads, and, with a write-enabled
token, a place to save notes back. The tool list and every client recipe are
in [the full guide](docs/GUIDE.md#connect-an-ai-client); a ready-to-install
agent skill is in [skills/clio](skills/clio).

## If others can reach it

Clio has no accounts: **anyone who can open the port sees the whole corpus.**
The default, reachable from this machine only with no password, is right for
a machine only you use. Before anyone else can reach it, set a shared
password:

```bash
python scripts/setup.py              # asks: only me, or others on my network?
```

or put `AUTH_PASSWORD=choose-a-long-passphrase` and `BIND_ADDRESS=0.0.0.0` in
`.env`. Beyond a trusted LAN, put a TLS reverse proxy or Tailscale in front
([DEPLOYMENT.md](docs/DEPLOYMENT.md)). Organisations with single sign-on can
use it for per-person collections and sharing ([IDENTITY.md](docs/IDENTITY.md)).

## What it does

| | |
|---|---|
| **Ask** | Grounded answers that cite their passages, checked for unsupported specifics after every answer. **Deep search** breaks a multi-part question into focused searches and reports the gaps. |
| **Find** | Hybrid search (meaning and exact words) with a local reranker, and no model needed. Codes, names, numbers and quotes stay intact. |
| **Tables** | CSV and XLSX become typed tables; counts, sums and filters run as SQL, never guessed from passages. |
| **Sources** | PDF, Office, Markdown, HTML, sixty-plus programming languages split by symbol, scanned pages (OCR), audio and video (transcribed) and images. A folder or git repository stays in sync. |
| **Library** | Screen papers and books against a question with verified quotes, rename downloads, map who cites whom. ([guide](docs/RESEARCH.md)) |
| **Reports** | Briefings, summaries and FAQs written from a collection, with citations to review before sharing. |
| **Governance** | Audit trail, sensitivity labels and classification markings that travel with a source, content-policy scanning. |
| **Publishing** | Export a collection as a static website with search that runs in the browser. ([guide](docs/STATIC_SEARCH.md)) |

## Where it runs

Just you on a laptop, a few people on a LAN, a team over HTTPS, a fleet of
agents, an organisation with its own identity provider, a PaaS, or a fully
air-gapped network: the same image every time.
[DEPLOYMENT.md](docs/DEPLOYMENT.md) · [ENTERPRISE.md](docs/ENTERPRISE.md) ·
[ONPREM.md](docs/ONPREM.md) · [AIRGAP.md](docs/AIRGAP.md) ·
[SECURE_PROFILE.md](docs/SECURE_PROFILE.md) · for assessors,
[ASSESSMENT.md](docs/ASSESSMENT.md).

## Everything else

The [full guide](docs/GUIDE.md) has every install route, client, setting, API
and the FAQ. Also: [How Clio retrieves](docs/RETRIEVAL.md) ·
[Architecture](docs/ARCHITECTURE.md) ·
[App API](docs/APP_API.md) · [Deep search for agents](docs/AGENTIC_RESEARCH.md) ·
[PRA models](docs/PRA.md) · [Provenance](docs/PROVENANCE.md) ·
[Roadmap](docs/ROADMAP.md) · [Engineering conventions](docs/ENGINEERING.md).

Clio is named for the Muse of history, daughter of Mnemosyne, memory itself,
whose work was to see that what happened was written down and not forgotten
([the name](docs/BRAND.md)). The record remembers.

## Contributing and license

Clio takes issues, not pull requests: a precise report is the fastest way to
a fix ([CONTRIBUTING.md](CONTRIBUTING.md)). Security problems go to
[SECURITY.md](SECURITY.md). MIT licensed ([LICENSE](LICENSE)).
