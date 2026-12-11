# Clio

**A self-hosted knowledge base with cited, verifiable answers, for people and the AI agents they work with.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Container image](https://img.shields.io/badge/ghcr.io-jordanboyce%2Fclio-24292f?logo=docker&logoColor=white)](https://github.com/jordanboyce/clio/pkgs/container/clio)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white)

Clio indexes your documents on your own infrastructure and answers questions
from them, citing the exact passage, page and file behind each statement. The
same knowledge is available to Claude, ChatGPT, Claude Code, Codex, Cursor and
any other MCP client, through scoped, revocable tokens.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/01-ask-cited-answer-dark.png">
  <img src="docs/screenshots/01-ask-cited-answer.png" alt="Clio's Ask view: a question about equipment checkouts answered in two sentences, each ending in a Source citation chip, a strip of the five sources under the answer, and the Review evidence panel showing the cited passage, highlighted, beside a thumbnail of the PDF page it came from, with the chart embedded in that page under it." width="100%">
</picture>

## Why Clio

- **Answers you can verify.** Each sentence cites the passage it draws on,
  and a citation opens that passage beside the original page. After every
  answer, a check written in plain code, not a second model, confirms that
  the figures, dates, identifiers and quotations the answer states appear in
  the passages it cites, and flags anything it cannot confirm for review.
  When the sources do not settle a question, the answer says so.
- **Your data stays with you.** Indexing, search and reranking run on your
  own hardware, on its GPU when it has one. There are no accounts and no
  telemetry. A hosted model, if you connect one, receives only the passages
  relevant to a question, and `OFFLINE_MODE=1` turns off cloud providers and
  model downloads entirely.
- **One image, from a laptop to an air gap.** The same MIT-licensed container
  serves a single user, a team behind single sign-on, or a disconnected
  network.

The answer check is open to inspection. It runs without a server or a model
(`python scripts/check_answer.py case.json`), and the
[answer check challenge](docs/CHALLENGE.md) invites anyone to find a case it
handles incorrectly.

## Quick start

No documents, model or API key needed:

```bash
docker run -d --name clio -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:slim
```

1. Open http://localhost:8473 and choose **Explore with sample documents**.
   Four short fictional records are added to a collection of their own: a
   policy, an amendment that changes it for one group, an older desk note
   that predates the amendment, and a checkout register.
2. Pick a suggested question. With no model connected, it runs as a **Find**
   search and shows the passages that answer it. Connect a model (an API key,
   or Ollama on the same machine) and the same questions receive written,
   cited answers. Two of them ask about facts the records do not contain, to
   show how an answer handles a gap.
3. Give the same records to an agent. In Claude Code:

   ```bash
   claude mcp add --transport http clio http://localhost:8473/mcp
   ```

   Then run `/mcp__clio__try_clio`, or ask:

   > Using the clio tools, audit the equipment register in the "Sample:
   > equipment policy" collection against EQ-17 and its amendment. For each
   > checkout, say which rule applied and whether it was on time, late,
   > covered by an approved extension, or is still out past its due date.
   > Cite the document behind each rule, and tell me what the records can't
   > settle. Write the result to audit.md.

   The records have a definite answer: four checkouts were returned late with
   no extension, three were late but covered by one, and one is still out.
   Keep **Connect → Try it** open to watch each tool call arrive.

When you are finished, delete the *Sample: equipment policy* collection and
add your own sources.

## Installation

### Docker

```bash
docker run -d --name clio --restart unless-stopped -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

Sources, indexes and settings live in the `clio-data` volume, so the container
can be replaced at any time. To update, pull the image, remove the container
and run the same command again.

| Image | Download | Contents |
|---|---|---|
| `ghcr.io/jordanboyce/clio:slim` | 0.44 GB | Search, reranking, chat, the Library and every MCP tool |
| `ghcr.io/jordanboyce/clio:latest` | 1.25 GB | Adds OCR for scanned PDFs and transcription of audio and video |
| `ghcr.io/jordanboyce/clio:gpu` | 5.5 GB | `:latest` built for NVIDIA GPUs (CUDA 12) |
| `:bge-slim`, `:bge`, `:bge-gpu` | about the same | The same three, with `BAAI/bge-small-en-v1.5` as the embedding model |

Every release is also tagged by version (`:1.19.0`, `:1.19.0-slim`,
`:1.19.0-gpu`, `:1.19.0-bge-gpu`); use one to stay on a release.

### On an NVIDIA GPU

The `:gpu` and `:bge-gpu` images run indexing, reranking and transcription on
the GPU, several times faster than on the CPU. Add `--gpus all`:

```bash
docker run -d --name clio --restart unless-stopped --gpus all -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:gpu
```

The host needs NVIDIA driver 525 or newer and the NVIDIA Container Toolkit
(Docker Desktop on Windows includes it with the WSL 2 backend). With
Apptainer, add `--nv` to `apptainer run`. Without a GPU, the image falls back
to the CPU. See [Running on a GPU](docs/DEPLOYMENT.md#running-on-a-gpu).

### Python

```bash
pip install -r requirements.txt -c constraints.txt && python main.py
```

Python 3.12 or newer. Building from source, PaaS hosting and the offline
bundle are covered in [the full guide](docs/GUIDE.md#quick-start).

## How retrieval works

A typical document question-answering system splits documents into passages,
embeds them, passes the nearest ones to a model and accepts what it writes.
Clio departs from that pipeline in six places, each measured or verifiable in
this repository.

| Typical pipeline | Clio |
|---|---|
| A passage is embedded as bare text, so "the limit is 30 days" no longer says whose limit. | Each passage is embedded under its source's name, with its section heading carried along. On the benchmark in this repository, recall@10 rose from 0.31 to 0.98. |
| One kind of search for every query. | Semantic and keyword search together, balanced per query: a part number or quoted phrase leans on exact words, a question on meaning. A local reranker orders the best candidates. |
| Superseded revisions compete with current ones. | Mark a document as replaced and none of its passages ranks above its replacement's. Near-identical copies fold into one result. |
| A spreadsheet is split into text and the model totals what it sees. | CSV and XLSX become typed tables. Counts, sums and rankings run as read-only SQL. |
| Citations are taken on trust, or a second model grades the first. | Plain code checks every figure (digits and written-out numbers), date, identifier, quotation and unambiguous negation/prohibition inversion against the passage the sentence cites. |
| A chat interface first, an API for agents later. | The browser and every MCP tool call the same search function, running on your machine. |

None of these techniques is new on its own; Clio combines all six and
documents its results. Benchmarks, instructions for rerunning them and the
limits of each technique are in [How Clio retrieves](docs/RETRIEVAL.md).

## Connecting AI tools

Every MCP client uses one endpoint, `http://localhost:8473/mcp`. The
**Connect** tab issues a personal token per device (read-only by default,
scoped to the collections you choose, revocable) and generates the exact
configuration for more than forty clients, including Claude Code, Claude
Desktop, claude.ai, ChatGPT, Grok, Codex, Cursor, VS Code, Windsurf, Zed,
Gemini CLI, n8n, LangChain and the MCP SDKs.

Agents get search, `deep_search` for multi-part questions, `ask_documents`
(using either the deployment model or per-request BYOK headers
`X-AI-Provider` / `X-AI-Key`), exact-string lookup, SQL over spreadsheets,
whole-document reads and, with a write-enabled token, a place to save notes.
The tool list and client instructions are in
[the full guide](docs/GUIDE.md#connect-an-ai-client); a ready-to-install agent
skill is in [skills/clio](skills/clio).

## Access and security

By default Clio listens on this machine only and asks for no password, which
suits a single user. **Anyone who can reach the port can read every
collection**, so set a password before exposing it to others:

```bash
python scripts/setup.py              # asks: only me, or others on my network?
```

or set `AUTH_PASSWORD=choose-a-long-passphrase` and `BIND_ADDRESS=0.0.0.0` in
`.env`. Beyond a trusted LAN, place a TLS reverse proxy or Tailscale in front
([DEPLOYMENT.md](docs/DEPLOYMENT.md)). Organisations with single sign-on get
per-person collections and sharing ([IDENTITY.md](docs/IDENTITY.md)).

## Features

| | |
|---|---|
| **Ask** | Answers grounded in your sources, with citations and a check for unsupported specifics. **Deep search** breaks a multi-part question into focused searches and reports the gaps. |
| **Find** | Hybrid semantic and keyword search with a local reranker, no model required. Codes, names, numbers and quotations stay intact. |
| **Tables** | CSV and XLSX become typed tables; counts, sums and filters run as SQL. |
| **Sources** | PDF, Office, Markdown, HTML, more than sixty programming languages split by symbol, scanned pages (OCR), audio and video (transcribed) and images. Folders and git repositories stay in sync. |
| **Library** | What each source is and how sources connect: document links, front matter and a map of the collection. For papers and books, screening against a question with verified quotes and citation maps. ([guide](docs/RESEARCH.md)) |
| **Reports** | Briefings, summaries and FAQs written from a collection, with citations to review before sharing. |
| **Governance** | Audit trail, sensitivity labels, classification markings that travel with a source, and content-policy scanning. |
| **Publishing** | Export a collection as a static website with search that runs in the browser. ([guide](docs/STATIC_SEARCH.md)) |

## Deployment

A single user on a laptop, a team on a LAN or over HTTPS, a fleet of agents,
an organisation with its own identity provider, a PaaS, or a fully air-gapped
network all run the same image.
[DEPLOYMENT.md](docs/DEPLOYMENT.md) · [ENTERPRISE.md](docs/ENTERPRISE.md) ·
[ONPREM.md](docs/ONPREM.md) · [AIRGAP.md](docs/AIRGAP.md) ·
[SECURE_PROFILE.md](docs/SECURE_PROFILE.md) · for assessors,
[ASSESSMENT.md](docs/ASSESSMENT.md).

## Documentation

The [full guide](docs/GUIDE.md) covers every install route, client, setting,
the API and the FAQ. See also [How Clio retrieves](docs/RETRIEVAL.md) ·
[Architecture](docs/ARCHITECTURE.md) · [App API](docs/APP_API.md) ·
[Deep search for agents](docs/AGENTIC_RESEARCH.md) · [PRA models](docs/PRA.md) ·
[Financial analysis](docs/FINANCE.md) · [Provenance](docs/PROVENANCE.md) · [Roadmap](docs/ROADMAP.md) ·
[Engineering conventions](docs/ENGINEERING.md).

Clio is named for the Muse of history, who saw that what happened was written
down and not forgotten ([about the name](docs/BRAND.md)).

## Contributing, security and license

Clio accepts issues rather than pull requests; a precise report is the fastest
route to a fix ([CONTRIBUTING.md](CONTRIBUTING.md)). Report security issues
privately as described in [SECURITY.md](SECURITY.md). Released under the MIT
license ([LICENSE](LICENSE)).
