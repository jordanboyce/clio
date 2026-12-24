# Clio

**A self-hosted knowledge base with cited, verifiable answers, for people and the AI agents they work with.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Container image](https://img.shields.io/badge/ghcr.io-jordanboyce%2Fclio-24292f?logo=docker&logoColor=white)](https://github.com/jordanboyce/clio/pkgs/container/clio)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/jordanboyce/clio/badge)](https://scorecard.dev/viewer/?uri=github.com/jordanboyce/clio)
[![SLSA 3](https://slsa.dev/images/gh-badge-level3.svg)](docs/OPENSSF.md)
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
  the figures (digits and written-out numbers, including scale multipliers and
  bound inversions), dates, identifiers, quotations and unambiguous negation
  or prohibition inversions appear in the passages it cites, and flags
  anything it cannot confirm for review. When the sources do not settle a
  question, the answer says so.
- **Your data stays with you.** Indexing, search and reranking run on your
  own hardware, on its GPU when it has one, and built-in **Local Models**
  (`llama.cpp`) let you run GGUF models right inside Clio alongside Ollama or
  cloud providers. There are no accounts and no telemetry. A hosted model, if
  you connect one, receives only the passages relevant to a question, and
  `OFFLINE_MODE=1` turns off cloud providers and model downloads entirely.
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

### Guided installer (Docker, prebuilt image)

Creates a small `./clio` folder with a hardened `docker-compose.yml` and a
private `.env` file, pulls the prebuilt image from GHCR (no build step), waits
for `/readyz`, and runs `scripts/preflight.py` to report where data can go:

```bash
# Linux / macOS (inspect first, preview with --dry-run, or add --mode team / --mode secure)
curl -fsSL https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.sh -o install-clio.sh
bash install-clio.sh --dry-run
bash install-clio.sh
```

```powershell
# Windows (PowerShell)
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.ps1 -OutFile install-clio.ps1
.\install-clio.ps1 -DryRun
.\install-clio.ps1
```

See [Start here: installing and piloting Clio](docs/ADOPTERS.md) for solo, team,
GPU, hardened (`--mode secure`), and 30-day pilot walkthroughs.

### Docker (single command)

```bash
docker run -d --name clio --restart unless-stopped -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

Sources, indexes and settings live in the `clio-data` volume, so the container
can be replaced at any time. To update, pull the image, remove the container
and run the same command again.

| Image | Contents |
|---|---|
| `ghcr.io/jordanboyce/clio:slim` | Search, reranking, chat, the Library, built-in local models (`llama.cpp`) and every MCP tool, with CUDA 12 GPU auto-detection on `amd64` (no OCR or transcription) |
| `ghcr.io/jordanboyce/clio:latest` | Adds OCR for scanned PDFs and transcription of audio and video, with CUDA 12 GPU auto-detection on `amd64` |
| `:bge-slim`, `:bge` | The same two, with `BAAI/bge-small-en-v1.5` as the embedding model |
| `:gpu`, `:bge-gpu` | Alias tags pointing to `:latest` and `:bge` for existing scripts |

Every release is also tagged by version (`:1.28.0`, `:1.28.0-slim`,
`:1.28.0-bge`, `:1.28.0-bge-slim`); use one to stay on a release.

### On an NVIDIA GPU

The standard `amd64` images (`:latest`, `:slim`, `:bge`, `:bge-slim`) all
include CUDA 12 GPU support out of the box (`GPU=auto` with automatic CPU
fallback). Indexing, reranking, transcription and built-in `llama.cpp` local
models all use the GPU automatically when you pass `--gpus all`:

```bash
docker run -d --name clio --gpus all -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

The host needs NVIDIA driver 525 or newer and the NVIDIA Container Toolkit
(Docker Desktop on Windows includes it with the WSL 2 backend). With
Apptainer, add `--nv` to `apptainer run`. Without a GPU, the image falls back
to the CPU automatically. See [Running on a GPU](docs/DEPLOYMENT.md#running-on-a-gpu).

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
| Superseded revisions compete with current ones. | Mark a document as replaced and none of its passages ranks above its replacement's. Replacement edges show on the Library Map, stale references are flagged when replacing or updating sources, and near-identical copies fold into one result. |
| A spreadsheet is split into text and the model totals what it sees. | CSV and XLSX become typed tables. Counts, sums and rankings run as read-only SQL, with optional deterministic financial tools (`ENABLE_FINANCE`). |
| Citations are taken on trust, or a second model grades the first. | Plain code checks every figure (digits and written-out numbers, including scale multipliers and bound inversions), date, identifier, quotation and unambiguous negation/prohibition inversion against the passage the sentence cites. |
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
whole-document reads, connection-aware metadata (`get_document_metadata`
returns links, citations, replacements, governing tasks/skills and saved
answers), change-impact feeds (`list_changes`), compact tool profiles
(`?tools=core`, `?tools=notes`) and, with a write-enabled token, a place to
save notes.
The tool list and client instructions are in
[the full guide](docs/GUIDE.md#connect-an-ai-client); a ready-to-install agent
skill is in [skills/clio](skills/clio).

## Access and security

By default Clio listens on this machine only and asks for no password, which
suits a single user. **Anyone who can reach the port can read every
collection**, so set a password before exposing it to others:

```bash
python scripts/setup.py              # asks: only me, or others on my network?
python scripts/setup.py --secure     # enables CLIO_PROFILE=secure + OFFLINE_MODE=1 (0600 .env)
```

or set `AUTH_PASSWORD=choose-a-long-passphrase` and `BIND_ADDRESS=0.0.0.0` in
`.env`. Beyond a trusted LAN, place a TLS reverse proxy or Tailscale in front
([DEPLOYMENT.md](docs/DEPLOYMENT.md)). Organisations with single sign-on get
per-person collections and sharing ([IDENTITY.md](docs/IDENTITY.md)). Every
published GHCR image is keyless-signed with **Sigstore Cosign** and carries an
attached **OCI SPDX SBOM** and **SLSA Build Provenance** — verify all three and
get a pinned digest with `bash scripts/verify_image.sh`.

## Features

| | |
|---|---|
| **Ask** | Answers grounded in your sources, with citations, a deterministic code check for unsupported specifics and polarity/bound inversions, and one-click SHA-256-sealed **Audit Evidence Packets** (`scripts/evidence_packet.py verify`). **Deep search** breaks a multi-part question into focused searches and reports the gaps. Run cloud models, Ollama, or built-in **Local Models** (`llama.cpp`). |
| **Find** | Hybrid semantic and keyword search with a local reranker, visual **Source-Highlight Map**, and optional AI-answer-first results — no model required. Codes, names, numbers and quotations stay intact. |
| **Tables** | CSV and XLSX become typed tables; counts, sums and filters run as read-only SQL, plus opt-in deterministic financial analysis (`ENABLE_FINANCE`) and PRA fault/event trees (`ENABLE_PRA`). |
| **Sources** | PDF, Office, Markdown, HTML, more than sixty programming languages split by symbol, safe UTF-8 text fallback (`INDEX_UNKNOWN_TEXT_FILES`), scanned pages (OCR), audio and video (transcribed) and images. Watched folders and git repositories stay in sync on schedule, standalone [doc_sync](integrations/doc_sync/README.md) connects QMS drops, SharePoint and Confluence over `/api/v1`, interrupted jobs resume from checkpoints, and source updates surface downstream impact. |
| **Library** | What each source is and how sources connect: interactive multi-lens **Map** (`Sources`, `Concepts`, `People`) with document links, citations, front matter, and replacement edges, plus **Tasks & skills** citing governing sources. For papers and books, screening against a question with verified quotes and citation checks. ([guide](docs/RESEARCH.md)) |
| **Reports** | Briefings, summaries, timelines, study guides and FAQs written from a collection, with citations to review before sharing. |
| **Governance** | Audit trail, sensitivity labels, hardened classification markings that travel across copies, bundles and re-indexes, disclosure exports, SHA-256 Audit Evidence Packets, and content-policy scanning. |
| **Publishing** | Export a collection as a static website with in-browser search, interactive knowledge graph, source-highlight map, approved answers and offline reader. ([guide](docs/STATIC_SEARCH.md)) |

### A look around

<details>
<summary><strong>Find — Source-Highlight Map and hybrid search</strong></summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/02-find-results-dark.png">
  <img src="docs/screenshots/02-find-results.png" alt="Clio's Find view showing the Source-Highlight Map above ten matching passages, with matched terms highlighted, a replaced badge on an older note, a PDF page thumbnail and its embedded chart." width="100%">
</picture>

</details>

<details>
<summary><strong>Library Map — links, citations and replacement chains</strong></summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/07-library-map-dark.png">
  <img src="docs/screenshots/07-library-map.png" alt="Clio's Library Map showing connected sources, an amber replacement edge from an older desk note to its field-team amendment, multi-lens switching between Sources and Concepts, and the Overview panel." width="100%">
</picture>

</details>

<details>
<summary><strong>Connect — personal MCP tokens and 40+ client configs</strong></summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/03-connect-agents-dark.png">
  <img src="docs/screenshots/03-connect-agents.png" alt="Clio's Connect view showing the agent access (MCP) switch, personal access token controls with read-only default, expiry and collection scope, and connection URLs." width="100%">
</picture>

</details>

## Deployment

A single user on a laptop, a team on a LAN or over HTTPS, a fleet of agents,
an organisation with its own identity provider, a PaaS, or a fully air-gapped
network all run the same image.
[DEPLOYMENT.md](docs/DEPLOYMENT.md) · [ENTERPRISE.md](docs/ENTERPRISE.md) ·
[ONPREM.md](docs/ONPREM.md) · [AIRGAP.md](docs/AIRGAP.md) ·
[SECURE_PROFILE.md](docs/SECURE_PROFILE.md) · for assessors,
[ASSESSMENT.md](docs/ASSESSMENT.md).

## Documentation

New to Clio? Start with [ADOPTERS.md](docs/ADOPTERS.md) (install, security
check, and 30-day pilot), explore the [regulated engineering & AS9100 brief](docs/regulated.html)
(with interactive revision-safety simulator), or share the
[conference slide deck](docs/deck.html), [2-page technical handout](docs/handout.html),
and [demo playbook](docs/PRESENTING.md).

For enterprise Day-2 sync (QMS export folders, SharePoint/OneDrive, and
Confluence over `/api/v1`), see [integrations/doc_sync](integrations/doc_sync/README.md).
To verify Cosign image signatures and extract OCI SPDX SBOMs + SLSA provenance,
run `bash scripts/verify_image.sh`; to verify SHA-256-sealed Audit Evidence
Packets offline, run `python scripts/evidence_packet.py verify packet.json`.

The [full guide](docs/GUIDE.md) covers every install route, client, setting,
the API and the FAQ. See also [How Clio retrieves](docs/RETRIEVAL.md) ·
[Architecture](docs/ARCHITECTURE.md) · [App API](docs/APP_API.md) ·
[Deep search for agents](docs/AGENTIC_RESEARCH.md) · [PRA models](docs/PRA.md) ·
[Nuclear utilities, startups & SAPHIRE](docs/NRC_SAPHIRE_USE_CASE.md) ·
[Financial analysis](docs/FINANCE.md) · [Provenance](docs/PROVENANCE.md) · [Roadmap](docs/ROADMAP.md) ·
[Engineering conventions](docs/ENGINEERING.md).

Clio is named for the Muse of history, who saw that what happened was written
down and not forgotten ([about the name](docs/BRAND.md)).

## Contributing, security and license

Clio accepts issues rather than pull requests; a precise report is the fastest
route to a fix ([CONTRIBUTING.md](CONTRIBUTING.md)). Report security issues
privately as described in [SECURITY.md](SECURITY.md). Released under the MIT
license ([LICENSE](LICENSE)).
