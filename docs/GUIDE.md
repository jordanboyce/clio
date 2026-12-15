# Clio: the full guide

**Ask your sources. Check the evidence. Connect your AI tools.**

This is the complete reference: every install route, every client, every
setting. The short version, with the two-minute try-out, is the
[README](../README.md).

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)
[![Container image](https://img.shields.io/badge/ghcr.io-jordanboyce%2Fclio-24292f?logo=docker&logoColor=white)](https://github.com/jordanboyce/clio/pkgs/container/clio)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white)

Clio is a self-hosted knowledge base for people and for the AI agents they
use. Add documents to a collection, ask questions that are answered with
citations, find the exact passage you need, and hand the same knowledge to
Claude, ChatGPT, Grok, Hermes Agent, Claude Code, Codex, VS Code or any other
MCP client. Indexing, search and reranking run locally; answers come from
whatever model you trust, hosted or on your own hardware. Nothing in the
product depends on a cloud service, there are no accounts to create, and the
default install needs no configuration at all.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/01-ask-cited-answer-dark.png">
  <img src="screenshots/01-ask-cited-answer.png" alt="Clio's Ask view: a question about equipment checkouts answered in two sentences, each ending in a Source citation chip, a strip of the five sources under the answer, and the Review evidence panel showing a cited passage beside a thumbnail of the PDF page it came from, with the chart embedded in that page under it." width="100%">
</picture>

Clio is named for the Muse of history: daughter of Zeus and of Mnemosyne,
memory itself, who kept the record on Mount Helicon with her eight sisters.
Her symbols are an open scroll, a chest of books, tablets and a stylus, and
her work was to see that deeds and events were written down so they would not
be forgotten. That is the job here too. The record remembers.

[Start & Pilot Guide](ADOPTERS.md) · [Regulated Engineering](regulated.html) · [Slide Deck](deck.html) · [2-Page Handout](handout.html) ·
[Deployment](DEPLOYMENT.md) · [How Clio retrieves](RETRIEVAL.md) · [Architecture](ARCHITECTURE.md) ·
[Library](RESEARCH.md) · [Deep search for agents](AGENTIC_RESEARCH.md) ·
[On-prem](ONPREM.md) · [Behind a corporate firewall](ENTERPRISE.md) · [App API](APP_API.md) ·
[Search on a static website](STATIC_SEARCH.md) · [Assessment Kit](ASSESSMENT.md) ·
[Roadmap](ROADMAP.md) · [The name](BRAND.md) · [Presenting](PRESENTING.md) ·
[Supplier quality pilot](QUALITY_PILOT.md) · [Provenance](PROVENANCE.md) · [PRA models](PRA.md) · [Financial analysis](FINANCE.md) · [Engineering conventions](ENGINEERING.md)

---

## Table of Contents

- [Try it in two minutes](#try-it-in-two-minutes)
- [Quick start](#quick-start)
- [Connect an AI client](#connect-an-ai-client)
- [If others can reach it](#if-others-can-reach-it)
- [Where people run it](#where-people-run-it)
- [What people do with it](#what-people-do-with-it)
- [A look around](#a-look-around)
- [More ways to deploy](#more-ways-to-deploy)
- [Configuration](#configuration)
- [API](#api)
- [Troubleshooting](#troubleshooting)
- [Advanced topics](#advanced-topics)
- [Development](#development)
- [FAQ](#faq)
- [License](#license)
- [Contributing](#contributing)

---

## Try it in two minutes

No documents, model or API key needed.

```bash
docker run -d --name clio -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:slim
```

1. Open http://localhost:8473 and choose **Explore with sample documents**.
   Four short fictional records land in a collection of their own, already
   searchable: a policy, an amendment that changes it for one group, an older
   desk note that disagrees with the amendment, and a checkout register.
2. Pick one of the suggested questions. With no model connected, each one
   runs as a **Find** search and shows the passages that answer it. Connect a
   model (an API key, or Ollama on this machine) and the same questions get
   written answers that cite their passages. Two of them ask about facts the
   records leave out (who approved the amendment, the late fee), to show an
   answer saying so rather than guessing.
3. Hand the same records to your agent. Claude Code, for example:

   ```bash
   claude mcp add --transport http clio http://localhost:8473/mcp
   ```

   Then type `/mcp__clio__try_clio` in Claude Code, or paste this:

   > Using the clio tools, audit the equipment register in the "Sample:
   > equipment policy" collection against EQ-17 and its amendment. For each
   > checkout, say which rule applied and whether it was on time, late,
   > covered by an approved extension, or is still out past its due date.
   > Cite the document behind each rule, and tell me what the records can't
   > settle. Write the result to audit.md.

   This is a task that needs an agent rather than a chat box. It has to take
   the rules from two documents, read every row of the register, and apply
   the right rule to each one. The records have a definite answer: four
   checkouts came back late with no extension, three were late but covered
   by one, and one is still out. Leave the **Connect** tab open under
   **Try it** while it works and you'll see each call arrive: the client
   connecting, then `deep_search`, `query_table` and the rest.

   No token is needed while Clio is reachable from this machine only; read
   [If others can reach it](#if-others-can-reach-it) before that changes.
   Every other client's setup is on the **Connect** tab too.

When you are done, delete the *Sample: equipment policy* collection and add
your own sources.

## Quick start

Pick one. Every route ends at http://localhost:8473, reachable from this
machine only, with nothing to configure and no sign-in.

**Guided hardened installer (recommended — zero clone, prebuilt image)**

Generates an inspectable `./clio` folder with a hardened `docker-compose.yml`
and a private `.env` (`chmod 600`), pulls the prebuilt GHCR image, waits for
`/readyz`, and runs `scripts/preflight.py`:

```bash
# Linux / macOS (add --mode team or --mode secure for hardened / offline posture)
curl -fsSL -o install-clio.sh https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.sh
bash install-clio.sh --dry-run
bash install-clio.sh
```

```powershell
# Windows (PowerShell)
Invoke-WebRequest -UseBasicParsing -OutFile install-clio.ps1 https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.ps1
.\install-clio.ps1 -DryRun
.\install-clio.ps1
```

**Docker, prebuilt image** (single command; the models are already inside)

```bash
docker pull ghcr.io/jordanboyce/clio:latest
docker run -d --name clio --restart unless-stopped -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

Each command is one line, so it pastes the same into a Linux or macOS shell,
PowerShell or the Windows command prompt. The image is public: no
`docker login`. Every published image is signed with **Sigstore Cosign** and
carries an attached **OCI SPDX SBOM** and **SLSA Build Provenance** — verify
all three before pulling with `bash scripts/verify_image.sh`. Your sources,
indexes and settings live in the `clio-data` volume, so the container can be
replaced at any time without losing them. `--restart unless-stopped` starts it
again after a reboot.

| Image | What it is |
|---|---|
| `ghcr.io/jordanboyce/clio:slim` | Search, reranking, chat, the Library, built-in local models (`llama.cpp`) and every MCP tool, with CUDA 12 GPU auto-detection on `amd64` (no OCR or transcription) |
| `ghcr.io/jordanboyce/clio:latest` | Everything, adding OCR for scanned PDFs and Whisper transcription of audio and video, with CUDA 12 GPU auto-detection on `amd64` and automatic CPU fallback (`--gpus all`) |
| `ghcr.io/jordanboyce/clio:bge`, `:bge-slim` | The same two, built around `BAAI/bge-small-en-v1.5` instead of `all-MiniLM-L6-v2` |
| `ghcr.io/jordanboyce/clio:gpu`, `:bge-gpu` | Alias tags pointing to `:latest` and `:bge` for existing scripts |

Every release is also tagged by its version (`:1.28.0`, `:1.28.0-slim`,
`:1.28.0-bge`, `:1.28.0-bge-slim`); name one (or pin a `sha256:` digest from
`scripts/verify_image.sh`) to stay on a release. Read
[docs/AIRGAP.md](AIRGAP.md#changing-the-embedding-model) before moving an
existing install to or from a `bge` image.

To update to a new release, pull it and replace the container (the data stays):

```bash
docker pull ghcr.io/jordanboyce/clio:latest
docker rm -f clio
docker run -d --name clio --restart unless-stopped -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

Day to day: `docker logs -f clio` shows what it is doing, and `docker stop clio`
and `docker start clio` stop and start it. Settings such as a model provider's
key go on the `docker run` line as `-e NAME=value`, or in a file passed with
`--env-file .env` ([Configuration](#configuration)).

**Docker, built from source**

```bash
docker compose up -d
```

The image builds the frontend, bakes the embedding model and the search
reranker in (nothing downloads at start), bundles OCR for scanned PDFs, and
keeps documents and indexes in `./data`. After pulling new code, rebuild with
`docker compose up -d --build`. For a lean image without PyTorch, OCR or audio
transcription (1.6 GB instead of 4.0 GB, everything an agent-facing knowledge
base needs), build with `SLIM=1 docker compose build`.

**Python 3.12 or newer**

```bash
pip install -r requirements.txt -c constraints.txt
python main.py
```

`-c constraints.txt` installs the exact versions the image and the tests use;
leave it out and pip takes the newest release of each package instead.

The search model (about 90 MB) and the reranker download in the background
the first time, with progress shown in the app; search works as soon as they
are in. Until then, and for good if this machine cannot reach
`huggingface.co` (many company networks block it), search works by keyword
only. Behind such a network, use one of the Docker images above, which have
both models inside; or set `HF_ENDPOINT` in `.env` to a mirror your network
allows; or copy the models in from a connected machine
([docs/AIRGAP.md](AIRGAP.md)). Optional extras, each a large ML runtime,
so install only what you use:

```bash
pip install -r requirements-ocr.txt -c constraints.txt       # OCR for scanned PDFs (Tesseract)
pip install -r requirements-audio.txt -c constraints.txt     # audio transcription (Whisper)
pip install -r requirements-torch.txt -c constraints.txt     # PyTorch backend: wider local embedding model catalog
pip install -r requirements-postgres.txt -c constraints.txt  # PostgreSQL for the app database
```

**Then, in the browser**

1. **Add sources** — files, a folder, a git repository, links, or text you
   type or paste in. PDF, Office,
   Markdown, text, HTML, JSON, CSV/XLSX, sixty-plus programming languages,
   audio and video recordings (the speech is transcribed, and what a video
   shows on screen can be read too) and images (described by a vision model).
   A folder or repository can be kept in sync.
2. **Ask** — pick a model in the top bar and ask; answers cite their sources
   and say when the sources do not establish something. **Find** searches
   passages and needs no model at all.
3. **Connect** — give the same knowledge to the AI client you already use
   (next section).
4. **Library** — what each source is and how your sources connect: a map of
   who cites whom and of the links between notes and pages (Markdown and wiki
   links, front matter such as `reports_to`); for papers and books, screen
   them against a question, rename downloads descriptively, follow their
   references, and prepare reviews overnight ([guide](RESEARCH.md)).

For a model that everyone on the deployment shares, set it once in `.env`
(see [Configuration](#configuration)); otherwise each person picks a provider
in Settings. The Anthropic, OpenAI, Google, OpenRouter, xAI and Ollama Cloud
APIs, and anything you run yourself (Ollama, vLLM, LM Studio, llama.cpp, any
OpenAI-compatible endpoint), all work.

## Connect an AI client

Every MCP client talks to the same endpoint:

```
http://localhost:8473/mcp
```

It is a standard MCP streamable HTTP server (stateless, one request per
call), so many agents can be connected at once. From the **Connect** tab:

1. **Generate a personal token.** Tokens are read-only by default, can expire,
   and can be limited to specific collections; revoke one from the same
   screen when a machine is retired. Tick *Allow adding and updating sources*
   to let that agent save notes and summaries back into a collection.
2. **Pick your client and take what you need.** Every connection fact
   (server URL, legacy SSE URL, header, collection id) can be copied on its
   own, and the recipes are shaped by your choices: which collections to
   scope to (none, one, or one server entry per collection), whether the
   token is written into the file, read from an environment variable in the
   client's own syntax, or left out for an open server or OAuth sign-in, the
   transport, and the server name. Each client then offers its documented
   formats (config file, CLI command, install link or secret prompt where
   one exists), as a whole file or as just the server entry to merge into a
   file you already have. *Choose clients…* under the list hides the ones
   you do not use (a per-browser preference; new clients show by default).
   Clients that only speak the older HTTP+SSE transport use `/mcp/sse` with
   the same header.

   | Kind | Clients with a recipe |
   |---|---|
   | Coding agents and IDEs | Claude Code, Codex, Pi, Gemini CLI, Qwen Code, Cursor, VS Code, Copilot CLI, Windsurf, Zed, Cline, Roo Code, Kiro, OpenCode, Amp, Factory Droid, Crush, Mistral Vibe, JetBrains, Continue |
   | Desktop and chat apps | Claude Desktop, claude.ai, ChatGPT, Grok, Hermes Agent, Goose, AnythingLLM, LibreChat, LM Studio, Warp, Open WebUI |
   | Automation and SDKs | n8n, LangChain, the Python and TypeScript MCP SDKs, the Claude Agent SDK, the OpenAI Agents SDK, the Vercel AI SDK, Pydantic AI, Google ADK, the OpenAI Responses API, the Anthropic MCP connector, the xAI API, and a generic entry (connection facts plus an mcp-remote bridge) for everything else |

3. Hosted assistants — claude.ai, ChatGPT, Grok — add the URL as a custom
   connector from their own settings. They connect from the vendor's servers,
   so the endpoint must be reachable from the internet; with an identity
   provider configured they sign in there instead of pasting a token
   ([docs/IDENTITY.md](IDENTITY.md#oauth-for-mcp-clients)).

What the agent gets, scoped server-side to the collections its credential
may see:

| Tool | Use it for |
|---|---|
| `health_check`, `list_collections`, `get_collection_info` | Orientation: what is here, which embedding model, whether reranking is active |
| `search_collection`, `search_all_collections` | One quick lookup; retrieval strategy is chosen per query |
| `deep_search` | A multi-part question: focused subqueries, literal checks, diverse cited passages, coverage gaps. `research_documents` is its old name and still works for one release |
| `find_in_documents`, `get_document_context` | Exact strings and identifiers; the surrounding text before quoting |
| `read_document` | A text source exactly as stored, with the version to pass back when editing it |
| `list_tables`, `get_table_schema`, `query_table`, `aggregate_table` | Counts, sums, filters and rankings over CSV/XLSX data, never guessed from passages |
| `pra_models`, `pra_fault_tree`, `pra_cut_sets`, `pra_importance`, `pra_event` | PRA models (SAPHIRE MAR-D, Open-PSA MEF): fault tree structure, quantified cut sets, importance measures and where an event is used; screening estimates, the PRA tool's own quantification governs ([docs/PRA_ANALYSIS.md](PRA_ANALYSIS.md)) |
| `ask_documents` | A finished, cited answer in one call — present when the deployment runs a model of its own (`AI_PROVIDER`) |
| `write_document`, `reindex_document`, `update_document_metadata` | Write-enabled tokens: save sources back, re-index one, set a sensitivity label |
| `search`, `fetch` | The two tools a ChatGPT custom connector requires, over the same scoping |

*What agents can do here* on the Connect tab lists the live catalog
(`GET /api/mcp/catalog`).

**Checking a connection.** **Try it** on the Connect tab suggests a first
task and lists the last 50 calls agents made to `/mcp` as they arrive: which
client (named from its MCP `initialize`), which tool, prompt or resource, which
collection, and whether it failed. If nothing shows up, the client is not
reaching the server. The list is metadata only: no queries and no returned
text. It is held in memory and empties on restart, and with private
collections each person sees only calls made with their own credentials
(`GET /api/mcp/activity`; the durable record is `MCP_AUDIT_TOOL_CALLS`). The
same first task is the MCP prompt `try_clio`. With the sample documents
loaded it audits the register; otherwise it tours your collections and
answers one question with citations. To see how many agents a host can serve, run
`python scripts/mcp_load.py --url http://localhost:8473/mcp --sessions 32`
([docs/DEPLOYMENT.md](DEPLOYMENT.md#capacity--scaling)).

**Agents in your browser (experimental).** Browsers are starting to carry
their own AI agents, and [WebMCP](https://developer.chrome.com/docs/ai/webmcp)
lets a page offer them tools the way an MCP server does. When Clio is open in
a browser that has it, the page registers the read-only tools above with the
browser, with no URL to paste and no token: calls use your own session and
see the collections you see, land in *Try it* like any other client's, and
are scoped to the collection you have open. Support is detected from the
browser itself, never from its name: today that is Chrome and other Chromium
browsers from version 149 with `chrome://flags/#enable-webmcp-testing` on (an
origin trial through 162), on a secure page (`localhost` or HTTPS). *Agents
in this browser* on the Connect tab says what this browser supports and has
the switch; the choice is remembered per browser. Firefox and Safari show the
note and nothing else changes.

**Agent skill and CLI.** `skills/clio/` is a ready-to-install
[Agent Skills](https://agentskills.io) folder: `SKILL.md` teaches an agent to
search, verify, cite and index safely, and `skills/clio/scripts/clio_cli.py`
(standard library only) creates collections, uploads a folder, waits for
indexing and searches, using `CLIO_URL` and `CLIO_TOKEN` from the environment.

## If others can reach it

Clio has no accounts: anyone who can open the port sees the whole corpus.
That is right for a machine only you use, and it is the default — no
password, reachable from this machine only. If other people can reach it (a
LAN, a server, a VPN), choose a shared password. One question, written to
`.env`:

```bash
python scripts/setup.py              # asks: only me, or others on my network?
```

(`--password` and `--open` answer it without asking; `run.sh` and `run.bat`
ask on first start.) By hand, the same thing is two lines in `.env`:

```bash
AUTH_PASSWORD=choose-a-long-passphrase
BIND_ADDRESS=0.0.0.0        # Docker; `python main.py` uses HOST=0.0.0.0
```

Browsers prompt for the password natively (any username); API clients send
`Authorization: Bearer <password>`; agents should use a personal MCP token
instead. Beyond a trusted LAN, put a TLS reverse proxy such as Caddy in front
or reach it over Tailscale or WireGuard — [docs/DEPLOYMENT.md](DEPLOYMENT.md)
has the complete Caddy example. An organisation that already runs single
sign-on can use it (`IDENTITY_PROVIDER=oidc` or `trusted_header`), which also
enables per-person collections and sharing ([docs/IDENTITY.md](IDENTITY.md));
a personal or small-team install does not need this.

For a locked-down host, `docker-compose.hardened.yml` runs the container
read-only, unprivileged and without Linux capabilities
([DEPLOYMENT.md](DEPLOYMENT.md#hardened-container)).

## Where people run it

| Situation | Run it as | Who gets in | Read |
|---|---|---|---|
| **Just you, on your machine** | `python main.py` or `docker compose up -d` | Loopback only; no sign-in, nothing to configure | [Quick start](#quick-start) |
| **A few people on your LAN** | Docker with `BIND_ADDRESS=0.0.0.0` and `AUTH_PASSWORD` set | Everyone who knows the shared password; one shared corpus | [DEPLOYMENT.md](DEPLOYMENT.md) |
| **A team over HTTPS** | Docker behind a TLS reverse proxy (Caddy, nginx, Traefik), or on a Tailscale / WireGuard network | The password, plus the proxy or private network as the only route in | [DEPLOYMENT.md](DEPLOYMENT.md) |
| **Agents, lots of them** | The same image (or `SLIM=1`), personal tokens per agent, `WORKER_THREADS` sized to the host | Each token sees the collections it was given; `scripts/mcp_load.py` tells you the host's envelope | [Connect an AI client](#connect-an-ai-client) |
| **An organisation that already runs sign-in** | The portable image, your own IdP (`IDENTITY_PROVIDER=oidc` or an authenticating proxy), your own models (`AI_PROVIDER`) | Identities from Keycloak, Entra ID, Okta, mTLS or Kerberos; optional private collections; OAuth sign-in for connector clients; a full audit trail | [ENTERPRISE.md](ENTERPRISE.md), [ONPREM.md](ONPREM.md), [IDENTITY.md](IDENTITY.md), [AGENCY_PILOT.md](AGENCY_PILOT.md) |
| **Fully air-gapped** | The offline bundle with `CLIO_PROFILE=secure` | As above, with cloud providers and model downloads disabled, refusal to start when unsafely exposed, and a `scripts/preflight.py` report of exactly where data can go | [AIRGAP.md](AIRGAP.md), [SECURE_PROFILE.md](SECURE_PROFILE.md) |
| **A hosted PaaS (Railway, Render, Fly.io, Coolify)** | The Dockerfile, a volume at `/app/data`, `AUTH_PASSWORD` | The password, or an SSO proxy in front | [Hosting on a PaaS](#hosting-on-a-paas-railway-render-flyio-coolify-) |

Every shape uses the same image and the same code path for authorization:
whether the request comes from the browser, the API, or an MCP client, it
goes through the app's access checks.

## What people do with it

| You want to… | Where | How it works |
|---|---|---|
| **Ask a question and see the evidence** | Ask | Grounded answers cite `[Source N]`; open the passage, the page, and the original file. The assistant says when the sources do not establish something. After every answer, code with no model checks the specifics: a cited sentence whose figures, identifiers or quotes are not in its passage is marked, and so is a sentence that cites nothing and states a specific no retrieved passage holds. An answer that cites nothing says where it searched and which files came closest, so a "not found" can be judged. Neither check judges meaning. |
| **Find the exact passage or identifier** | Find | Automatic hybrid search (meaning + keywords, balanced per query: codes, names and quotes lean on exact words) without any answer model, then a local cross-encoder reranks the best candidates — on by default, nothing leaves the machine; exact strings, numbers, and negation stay intact. |
| **Deep search a multi-part question** | Ask, MCP | Ask's **Deep search** depth and the MCP tool `deep_search` run focused subqueries, report coverage gaps and weak evidence, and span collections. [Guide](AGENTIC_RESEARCH.md). |
| **Get a finished answer in one agent call** | MCP | `ask_documents` returns the grounded, cited answer the in-app chat would give, with the same warnings a reader sees (`answer_checks`, `uncited_claims`, `unsourced`), when the deployment runs a model of its own (`AI_PROVIDER`). For agents whose own model is small or busy, or automations that just need the answer. |
| **Query spreadsheets, not just prose** | Ask, Find, MCP | CSV/XLSX become typed tables; counts, sums, filters, and rankings run as SQL, never as guessed passage search. Find returns the rows that contain every word you search for (a customer, an invoice number, a SKU), with no model needed. |
| **Search and query PRA models** | Add sources, Ask, Find, MCP | Open-PSA MEF files and SAPHIRE MAR-D exports (CAFTA through its SAPHIRE conversion) become one source each: every fault tree, gate, event tree and sequence as citable text, and basic events, gates, sequences and cut sets as SQL tables. [Guide](PRA.md). |
| **Triage, organize and review papers and books** | Library | Screens sources against your question with verdicts backed by verified quotes, renames downloads to *year – authors – title*, downloads what a source cites, maps citations between your sources, and prepares reviews overnight; works on the sources you select. Metadata comes from the source or a catalogue (OpenAlex, Crossref, arXiv, Open Library), never a model. [Guide](RESEARCH.md). |
| **Turn a collection into a document** | Reports | Source-grounded briefings, summaries, and reports with citations to review before sharing. |
| **Teach it your house style or domain** | Saved instructions | Expertise packs add instructions and terminology per collection, versioned alongside the corpus. |
| **Say what the collection is for** | Tasks & skills | Name the tasks its material supports — an outage evolution, a craft procedure, a licensing deliverable — and the skills they draw on, each citing the sources that govern or teach it. They travel with the collection: a copy or a bundle keeps every one whose cited sources come along. |
| **Give your AI assistant a private knowledge source** | Connect | Claude Desktop, claude.ai, ChatGPT, Grok and Claude Code sign in through your identity provider; every client, including Codex, VS Code, Cursor, Windsurf, AnythingLLM, Hermes Agent and any MCP SDK, can also use a personal token. Agents can write notes and summaries back when a token allows it. |
| **Index scanned pages, photos, audio, code** | Add sources | OCR (local Tesseract/Docling or a vision model), Whisper transcription, code-aware chunking, image description. |
| **Index a whole source tree** | Add sources | Sixty-plus languages and config formats chunk by symbol (functions, classes, SQL objects, Terraform resources, shell functions, Vue/Svelte scripts), with `Makefile`, `Dockerfile` and friends recognised by name. Parsing is lenient: syntax errors, odd encodings and minified files still index; binaries, lockfiles, build output and vendored dependencies are skipped. Icons, empty files and pages with no words are counted as having nothing to index, not as errors, and failures that share a cause are shown as one line. With a vision model set, it is asked only about the pictures a document in the tree points at. Every passage keeps its symbol name and line range. |
| **Keep a folder or repository in sync** | Add sources | Point Clio at a folder or a git repository once; every later sync hashes the tree, skips unchanged files, re-indexes changed ones, and can prune documents whose file was deleted. *Sync* on a remote repository fetches first. The Sources panel says when a source is out of date and why (new commits, edited files, the remote ahead, an indexing run that did not finish); *Watch* re-syncs on an interval and every real change lands in the Updates feed (and an optional signed webhook). |
| **Share an indexed collection with another Clio** | Collections | *Export* writes one `.clio.zip` (extracted text, pages, tables, vectors, and which embedding model made them) carrying each source's sensitivity label and classification marking; held sources stay behind, and so do answers derived from them. *Import* previews it, embeds the text again with this server's model (never extraction or OCR) and re-runs this server's content policy over it; importing the same bundle twice makes two collections with distinct names, and sources that share a file name keep their own bytes. |
| **Arrange it your way** | Everywhere | A ribbon down the left edge holds every destination and action, grouped by purpose; hide, show or reorder items, show names beside the icons, or drag them (Settings → Layout, or right-click it). The Sources panel is a folder tree that follows where sources came from — a synced folder or repository keeps its structure, with labels and review flags on every row — and ticking a folder selects everything in it. `⌘K` / `Ctrl+K` opens a command palette for every destination, collection, recent chat, theme and action; `?` shows the shortcuts. |
| **Put an answer on paper** | Ask, Reports, Administration | Print, or save as a PDF, from the browser: the page is the content only (no panels, no buttons), dark ink on white whichever theme is on screen, with the citations, the source list and the evidence passages kept. |
| **Work from the keyboard or with a screen reader** | Everywhere | A "Skip to content" link, one heading per view, and a browser tab that names the view and the collection ("Find · Agency records · Clio"). Errors, progress and the arrival of an answer are announced; menus and the command palette keep and return focus; Windows high-contrast mode is supported. |
| **Keep a shared corpus accountable** | Administration | Attribution on every document, an append-only audit trail (including agent reads if enabled), content-policy scanning with flag/quarantine/reject, sensitivity labels and classification markings, blocklists, an acceptable-use gate. A source's label and marking follow it through copies, folder syncs and bundle transfers, and a local-only marking keeps its collection off outside services, website exports included. |

**How it retrieves.** Passages are embedded under their source's name,
meaning and exact words are balanced per query, a replaced document never
outranks its replacement, spreadsheets are queried with SQL, and every answer
is checked by code with no model in it. What each of those is, the benchmark
figures and their limits are in [How Clio retrieves](RETRIEVAL.md).

**Privacy.** Clio is self-hosted and open source (MIT). Documents and indexes
live in the data directory on your machine; local embeddings, keyword search
and reranking never leave it. External AI is optional: a hosted model you
configure receives only the passages it is asked about, and `OFFLINE_MODE=1`
disables cloud providers and model downloads entirely.

## A look around

The pictures follow your system theme; every one has a light and a dark
version in [docs/screenshots](screenshots). The sources are the
fictional sample set from the welcome screen plus a two-page PDF with a
chart on each page and a DOCX with the depot diagram in it, indexed on a
laptop by the published image, with the answer written by a model served
through Ollama.
`scripts/screenshots.py` takes the whole set again.

**Find** returns the passages that match, without a model. A PDF page or an
image file shows a thumbnail of the page the passage came from, and a chart
embedded in that page appears under the passage.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/02-find-results-dark.png">
  <img src="screenshots/02-find-results.png" alt="The Find view: ten matching passages for a query, with the matched words highlighted, a thumbnail of the page beside the PDF result, the bar chart embedded in that page shown under its passage, and a DOCX result below." width="100%">
</picture>

**Connect** hands the same collections to Claude Code, Codex, Cursor and any
other MCP client: a personal token per device, and the exact settings each
client wants.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/03-connect-agents-dark.png">
  <img src="screenshots/03-connect-agents.png" alt="The Connect view: the agent access (MCP) switch, the personal access token form with its write, expiry and collection-scope options, and the connection details for a client." width="100%">
</picture>

<table>
  <tr>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="screenshots/05-reports-dark.png">
        <img src="screenshots/05-reports.png" alt="The Reports view: six report types (executive summary, FAQ, timeline, briefing doc, study guide, podcast script) with optional focus and instructions, and the reports saved in this collection.">
      </picture>
      <p align="center"><b>Reports</b> turn a collection into a cited document.</p>
    </td>
    <td width="50%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="screenshots/06-settings-providers-dark.png">
        <img src="screenshots/06-settings-providers.png" alt="Settings, AI Providers: a connected Ollama under On your network; Anthropic, OpenAI, Google Gemini, Grok, OpenRouter and Ollama Cloud under Hosted; and an option to connect your own endpoint.">
      </picture>
      <p align="center"><b>AI providers</b>: a cloud key, a local model, or your own endpoint.</p>
    </td>
  </tr>
</table>

## More ways to deploy

### On-premises with your own models

The image is portable by design: build it once, carry it in, configure it
there. Nothing site-specific is baked in.

```bash
# on a connected machine
./scripts/package_image.sh --tag 1.0.0 --out /media/transfer
#   Windows:  .\scripts\package_image.ps1 -Tag 1.0.0 -Out D:\transfer

# on the target host
docker load < clio-1.0.0.tar.gz
cp .env.onprem.example .env      # model endpoint, auth, data path
docker compose -f docker-compose.onprem.yml up -d
```

Point the whole deployment at a model you run — vLLM, Ollama, llama.cpp,
LM Studio, TGI, LiteLLM, or any OpenAI-compatible gateway:

```bash
AI_PROVIDER=openai_compatible
AI_BASE_URL=http://vllm.internal:8000/v1
AI_MODEL=llama-3.3-70b-instruct
AI_PROVIDER_LABEL=Acme Internal LLM
```

Then nobody configures a model in their browser: chat, report generation,
OCR, the content-policy reviewer and the MCP `ask_documents` tool all use that
endpoint. A per-request key still overrides it, so an individual can bring
their own provider. Endpoints with a private CA are handled by dropping the
`.crt` into `certs/ca/` — trusted at container start, no rebuild. Registry
users can `docker pull ghcr.io/jordanboyce/clio` instead of carrying a file.
Full guide: [docs/ONPREM.md](ONPREM.md).

### Air-gapped / offline deployment

Clio runs fully disconnected: build with `--build-arg OFFLINE_BUNDLE=1` to
bake Docling OCR into the image next to the embedding model, reranker and
Whisper model it already holds, transfer it with `docker save` /
`docker load`, and run with `OFFLINE_MODE=1`, which disables cloud AI
providers and every model download. `CLIO_PROFILE=secure` refuses to start in
a weaker shape, and `scripts/preflight.py` reports exactly where data can go.
Full walkthrough: [docs/AIRGAP.md](AIRGAP.md), [docs/SECURE_PROFILE.md](SECURE_PROFILE.md).

### Running inside an authorized environment (federal, CUI, enclave)

Clio is software, not a service: it runs inside an already-authorized
enclave and inherits that environment's controls — your network, your TLS,
your identity provider, your SIEM. No FedRAMP is involved or claimed. An
assessor's kit covers the rest: every egress path and the setting that gates
it, illustrative NIST 800-53 control mappings, the container-hardening
overlay, and the three deployment patterns worth authorizing:
[docs/ASSESSMENT.md](ASSESSMENT.md).

### Hosting on a PaaS (Railway, Render, Fly.io, Coolify, …)

The image deploys anywhere that builds from a Dockerfile. Three things to configure:

1. **Port** — the container listens on the platform's injected `PORT` (falls back to `8473`). Platforms that ask for an internal port instead (Fly, Coolify): use `8473`.
2. **Persistent volume** — mount one at `/app/data`. Everything stateful lives under that single path.
3. **Auth** — set `AUTH_PASSWORD=<secret>` before exposing a public URL. `/health` stays open for platform health checks. A shared password gives no per-person revocation or audit trail — for a standing team deployment prefer an SSO proxy ([docs/DEPLOYMENT.md](DEPLOYMENT.md)).

The models are baked into the image, so cold starts download nothing and the
container works on ephemeral filesystems as long as `/app/data` is a volume.
TLS is the platform's job — leave `SSL_CERTFILE` / `SSL_KEYFILE` unset.

**Railway:** the repo ships a [railway.json](../railway.json) (Dockerfile builder,
`/health` healthcheck, restart on failure). *New Project → Deploy from GitHub
repo*, attach a volume at `/app/data`, set `AUTH_PASSWORD`, then *Settings →
Networking → Generate Domain*. Expect a long first build; `SLIM=1` as a build
argument shortens it.

### Corporate SSL configuration

Behind a TLS-intercepting proxy or a private CA, drop the `.crt` files into
`certs/ca/`:

- **Docker, building yourself:** `docker compose up -d --build` installs them
  into the image's trust store at both the dependency and runtime stages.
- **Docker, prebuilt or air-gapped image:** the entrypoint installs whatever is
  mounted at `/certs/ca` on every start — into the system store *and* certifi's
  bundle, which is what the Python HTTP clients use. `docker-compose.onprem.yml`
  mounts `certs/ca` already; `docker compose -f docker-compose.onprem.yml restart clio`.
- **Python:** set `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` to the certificate path.

Use `certs/ca/` specifically, not `certs/`: the parent directory holds the dev
self-signed pair and is excluded from the build context so its private key
never lands in an image. Certificate contents are gitignored in both.

## Configuration

Everything is a setting in `.env`; [.env.example](../.env.example) documents all
of them. The ones that matter most:

| Setting | What it decides |
|---|---|
| `AUTH_PASSWORD`, `BIND_ADDRESS` / `HOST` | Whether others can reach it, and whether they need a password ([If others can reach it](#if-others-can-reach-it)) |
| `AI_PROVIDER`, `AI_BASE_URL`, `AI_MODEL`, `AI_API_KEY` | The model the whole deployment uses; leave empty and each person picks one in Settings → AI Providers |
| `AI_TERMINOLOGY` | The vocabulary the interface uses for the technology: `ai` (artificial intelligence, the default) or `si` (superintelligence, the spelling United States federal work moved to by executive order). Display only; a person can still choose in Settings → General |
| `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL` | Where the search index runs: the built-in local model (default), an Ollama you run, or a hosted embedding API. Changing it means re-indexing |
| `ENABLE_RERANKER`, `RERANKER_MODEL`, `RERANK_MAX_CONCURRENT` | The local cross-encoder that reorders the best candidates of every search; automatic by default |
| `WORKER_THREADS`, `RATE_LIMIT_*`, `DEEP_SEARCH_MAX_CONCURRENT`, `SCAN_MAX_CONCURRENT` | How much concurrent work one host takes before callers queue ([Capacity](DEPLOYMENT.md#capacity--scaling)) |
| `RESEARCH_LOOKUP_ENABLED`, `RESEARCH_CONTACT_EMAIL` | Catalogue lookups: whether the Library may look up printed DOIs, arXiv ids and ISBNs in OpenAlex, Crossref, arXiv and Open Library ([Library](RESEARCH.md#settings)) |
| `COLLECTION_STORAGE_LIMIT_BYTES` | Most a single collection may hold (5 GiB default); extracted figures count toward it |
| `EXTRACT_FIGURES`, `VISION_OCR_PROVIDER` | Whether pictures embedded in documents are pulled out and shown with results (on by default), and whether a vision model describes them so charts are findable by content (off unless a provider is set) |
| `OFFLINE_MODE`, `CLIO_PROFILE` | No cloud providers, no downloads, no web fetching; refuse to start when unsafely exposed |
| `DATA_CLASSIFICATIONS`, `CONTROLLED_DATA_HOSTS` | The classification markings a collection or source can carry (export controlled, CUI, proprietary, or your own), and which servers count as inside for data marked local only ([Classification](CLASSIFICATION.md)) |
| `IDENTITY_PROVIDER`, `PRIVATE_COLLECTIONS` | Your own sign-in, and per-person collections enforced against it |
| `ADMIN_EMAILS`, `ADMIN_GROUPS` | Who the administrators are: named people, or the members of a group at your identity provider ([Identity](IDENTITY.md#groups-admins-and-shared-collections-from-your-directory)) |
| `DATA_DIR` | Where documents, indexes and the app database live (`./data`) |

Everything the status bar at the bottom reports (search model, reranker, OCR,
transcription, figures, this server's AI model, catalogue lookups, web links,
git servers, MCP, the personal-data scan) can also be changed in Settings →
Features, without editing the environment. What is saved there is kept in the
app database and wins over the environment on the next start.

Provider API keys entered in the browser stay in that browser; a team key
saved under Settings → AI Providers is stored server-side for everyone on the
deployment.

---

## API

**Building an application on Clio?** Use [the app API](APP_API.md): a small,
versioned `/api/v1` with per-app credentials, limited to the collections an admin
grants. The rest of this section is the web app's own API, which changes with it.

Everything the app does is an HTTP call; http://localhost:8473/docs is the
full, interactive reference. Endpoints that work on documents take a
`collection_id` query parameter (`default` when omitted). With
`AUTH_PASSWORD` set, add `-H "Authorization: Bearer <password>"` to each call.

**Add documents** — indexed before the call returns; for big batches use the
background jobs in the docs (`/documents/upload-staged`, `/documents/index-links`, …).

```bash
curl -X POST "http://localhost:8473/documents/upload?collection_id=default" \
  -F "files=@report.pdf" -F "files=@notes.md" -F "files=@sales.xlsx"
```

```json
{
  "message": "Successfully indexed 3 document(s) to collection 'default'",
  "documents_processed": 3,
  "total_pages": 48,
  "total_chunks": 131,
  "document_ids": ["4a3a2a313e0382fa", "32283fa951905db5", "4e57ef28fa1388f9"]
}
```

**Find passages** — no model involved:

```bash
curl -X POST "http://localhost:8473/search?collection_id=default" \
  -H "Content-Type: application/json" \
  -d '{"query": "return policy for field teams", "top_k": 5}'
```

Each result carries `filename`, `page_number`, `text_snippet`,
`similarity_score`, `document_id`, `chunk_id` and a `page_url` that opens the
original file at that page; `retrieval` says how the query was searched
(the hybrid balance chosen, whether it was reranked). PDF pages and image
files also carry a `preview_url`, a thumbnail of the cited page
(`GET /documents/{id}/preview?page=N&width=320`); the app shows it beside
the passage. Other formats have no faithful page to draw and leave it null.
`figures` lists the pictures embedded in the cited page of a PDF, DOCX, PPTX
or saved HTML document (charts, diagrams, photographs), each as
`{url, figure_number, page_number, caption, width, height, description}`;
`url` is `GET /documents/{id}/figures/{n}`, served with the same access
rules as the file. The app shows them under the passage. Small images and
repeats of the same picture (logos) are left out, and `figures` is null when
the page has none. With a vision OCR provider configured, each figure is also
described and the description indexed as a chunk with
`extraction_method: "figure"`, so a chart is findable by what it shows.

**Ask** — a grounded answer with its sources. `provider` names the model
provider and `X-AI-Key` carries your key; leave the header out when a team key
is saved in Settings, or name the deployment's own provider (`AI_PROVIDER`):

```bash
curl -X POST "http://localhost:8473/api/chat?collection_id=default" \
  -H "Content-Type: application/json" \
  -H "X-AI-Key: $ANTHROPIC_API_KEY" \
  -d '{"provider": "anthropic", "depth": "quick",
       "messages": [{"role": "user", "content": "When must field teams return equipment?"}]}'
```

The reply has `message.content` (with `[Source N]` citations), `sources`, and
`ai_usage`, plus what the answer check found: `answer_checks` (cited sentences
whose figures, identifiers or quotes are not in the cited passage),
`uncited_claims` (sentences that cite nothing and state a specific found in no
retrieved passage, the question, the overview or table results), and
`searched` (where the turn looked). `POST /api/chat/stream` streams the same
turn as server-sent events, with these on the final `done` event.
`POST /api/chat/warm` (body `{"provider": "ollama"}`, same headers) has a
local Ollama model loaded before the question is sent; the app calls it when
you start typing. It sends only the model's name and does nothing for hosted
models.

**Manage documents**

```bash
curl "http://localhost:8473/documents?collection_id=default"                    # list
curl "http://localhost:8473/documents/4a3a2a313e0382fa/pdf" -o original.pdf     # the original file
curl "http://localhost:8473/documents/4a3a2a313e0382fa/chunks"                  # exactly what was indexed
curl -X DELETE "http://localhost:8473/documents/4a3a2a313e0382fa?collection_id=default"

# Many at once, as a background job (far faster than one DELETE per document)
curl -X POST "http://localhost:8473/documents/bulk-delete" -H "Content-Type: application/json" \
  -d '{"collection_id": "default", "document_ids": ["4a3a2a313e0382fa"]}'    # or "everything": true

# What was generated from a collection: Library reviews, saved reports, or both
curl "http://localhost:8473/api/collections/default/outputs"
curl -X DELETE "http://localhost:8473/api/collections/default/outputs?reviews=true&reports=true"
```

Deleting removes the document's chunks and vectors and, for an upload, its
stored file (a file indexed in place from your own folder is left alone). It
cannot be undone. Library reviews and saved reports are kept when their source
goes, so adding the same file back brings its reviews back; delete them with the
last call above, or from **Settings > Data**.

**Library** — `/api/research/*` (analysis, renaming, references,
the citation map, screening and review jobs) is listed in
[docs/RESEARCH.md](RESEARCH.md#api). **Agents** should use the MCP
endpoint rather than these routes ([Connect an AI client](#connect-an-ai-client)).

A minimal Python client:

```python
import requests

BASE = "http://localhost:8473"
PARAMS = {"collection_id": "default"}

with open("report.pdf", "rb") as f:
    print(requests.post(f"{BASE}/documents/upload", params=PARAMS, files={"files": f}).json())

hits = requests.post(f"{BASE}/search", params=PARAMS,
                     json={"query": "equipment return period", "top_k": 5}).json()["results"]
for hit in hits:
    print(f"{hit['filename']} p.{hit['page_number']}: {hit['text_snippet'][:80]}")
```

---

## Troubleshooting

**Port 8473 is already in use.** Running Python, set `PORT=8001` in `.env`.
In Docker, change the host side of the mapping in `docker-compose.yml`
(`"${BIND_ADDRESS:-127.0.0.1}:8001:8473"`).

**The search model downloads slowly or not at all.** The first run fetches
about 90 MB from Hugging Face (the Docker image has it baked in). Behind a
firewall, copy the cache from a machine that has it —
`<DATA_DIR>/models/fastembed/` for the default ONNX backend, or
`~/.cache/huggingface/hub/` for the PyTorch backend — or pre-fetch it with
`scripts/prefetch_offline_models.py` ([docs/AIRGAP.md](AIRGAP.md)). The
app shows **Download now** once the network works, and Settings → Indexing →
Embedding can switch to an Ollama you run or a hosted provider instead.

**`SSL: CERTIFICATE_VERIFY_FAILED`.** A TLS-intercepting proxy is in the way:
install its CA as described in
[Corporate SSL configuration](#corporate-ssl-configuration).

**A document fails to index.** Open the Background jobs panel (the jobs icon
in the header): the job's entry names the file and the reason. Dismissing the
entry discards that record, so note the reason first. Common causes are an encrypted or corrupted PDF
(`pdfinfo file.pdf` tells you), a spreadsheet with an unusual encoding, or a
file type Clio does not read.

**A scanned PDF indexes with 0 chunks.** It has no text layer. Turn on
*OCR scanned PDFs* in Settings → Indexing. The engine is under Advanced on the
same page: *Vision AI* (a vision-capable model from a provider you already
use, best on difficult scans) or *Local* (Tesseract:
`pip install -r requirements-ocr.txt`; on Windows without Docker also install
Tesseract and Poppler on `PATH`; Docling, `requirements-docling.txt` or
`--build-arg WITH_DOCLING=1`, is the higher-quality local option). OCR applies
to new uploads, so remove the PDF and add it again, or use *Re-index this
collection* on the same page to re-read every source.

**Search returns nothing.** Check that the collection has documents
(`curl "http://localhost:8473/documents?collection_id=…"`) and that the app is
healthy (`curl http://localhost:8473/health`); `python scripts/preflight.py`
(also shown in the About dialog) runs a full readiness check. Very specific wording can miss: try fewer words,
or Find with an exact phrase in quotes.

**The container runs out of memory or restarts.** `docker compose logs -f clio`
shows why. Large PDFs and big batches need memory during extraction and
embedding; give the container more (`mem_limit: 4g` under the service in
`docker-compose.yml`) or index in smaller batches.

**`Permission denied` on the data folder.** The container runs as an
unprivileged user (uid 10001). Give it the folder rather than opening it to
everyone: `sudo chown -R 10001:10001 ./data`.

**Answers take a long time.** Finding the passages takes well under a second;
the rest is the model reading them and writing. A small local model on a
laptop GPU (llama3.2:3b on a 6 GB card, measured) reads about 700 tokens of
prompt a second (roughly 500 words) and writes 30-40 tokens a second, and
Clio's prompts run to about 5,000 tokens, so a first answer takes 10-15 s, and a
later one 3-6 s, because Ollama keeps the unchanging start of the prompt
between questions. Ollama unloads an idle model after five minutes; Clio
starts loading it again as soon as you type, but a cold disk can still add
half a minute. To go faster: keep **Quick** answers (Deep search runs several
model rounds, and on Ollama shows the answer only when it is finished), keep
the model loaded longer with `OLLAMA_KEEP_ALIVE=1h` on the Ollama server, or
use a hosted or Ollama Cloud model. Find with *AI answer* on shows the
passages first and adds the answer when it is written.

**Ollama: "connection refused" (Errno 111) from Docker.** Inside the container,
`localhost` is the container itself. Leave `OLLAMA_BASE_URL` out of `.env`
(compose then uses `http://host.docker.internal:11434`), or set it to that
address, and run `docker compose up -d` again.

**`Cannot connect to the Docker daemon`.** Start Docker Desktop (Windows,
macOS) or the service (`sudo systemctl start docker`).

**Python errors on install or start.** Clio needs Python 3.12 or newer (the
image uses 3.13). Use a virtual environment (`python -m venv venv`, then
`source venv/bin/activate` or `venv\Scripts\activate` on Windows) and
reinstall with `pip install -r requirements.txt`.

---

## Advanced topics

### Performance & scalability

One process serves everything, with a FAISS flat index, a keyword index and
SQLite per collection. Hundreds to a few thousand documents per collection
are routine. Indexing jobs queue per collection, deep searches and reranking passes
have their own concurrency limits, and `scripts/mcp_load.py` measures what a
host serves concurrently ([docs/DEPLOYMENT.md](DEPLOYMENT.md#capacity--scaling));
`scripts/retrieval_bench.py` measures search quality and latency on a
versioned fixture corpus.

### Choosing where embeddings run

Every document chunk and every search query is turned into a vector by an
embedding model. By default that model runs inside the app on the server's
CPU through a small ONNX runtime — free and private, and light enough for a
laptop. On a server with an NVIDIA GPU, the `:gpu` image runs it (and the
reranker and Whisper) on the GPU, several times faster; see
[Running on a GPU](DEPLOYMENT.md#running-on-a-gpu). First-run setup asks where the index should run and shows the
download as it happens; **Settings → Indexing → Embedding** changes it later
(changing the model re-embeds the collection). Good local choices:

| Model | Size | Backend | Notes |
|---|---|---|---|
| `all-MiniLM-L6-v2` (default) | 90 MB | ONNX or PyTorch | Fast on any CPU, English |
| `BAAI/bge-small-en-v1.5` | 130 MB | ONNX or PyTorch | Same size class, noticeably better retrieval |
| `nomic-ai/nomic-embed-text-v1.5` | 270 MB | ONNX or PyTorch | 8k context, strong on code and long passages |
| `jinaai/jina-embeddings-v2-base-code` | 320 MB | ONNX or PyTorch | Built for source code |
| `paraphrase-multilingual-MiniLM-L12-v2` | 470 MB | ONNX or PyTorch | 50+ languages |
| `intfloat/multilingual-e5-small` | 470 MB | PyTorch only | 100 languages (`pip install -r requirements-torch.txt`) |

With the PyTorch backend installed, any
[sentence-transformers](https://www.sbert.net/docs/pretrained_models.html)
model name works as `EMBEDDING_MODEL`. Or move the work to an Ollama you
already run, or to a hosted API:

| Option | Cost | Key | Notes |
|---|---|---|---|
| Built in (`local`) | Free | none | Runs on this server. Model downloads once (~90 MB default). |
| Google Gemini (`google`) | Free tier | AI Studio key, reused from AI Providers | Good multilingual quality. |
| Mistral (`mistral`) | Free tier | own key | EU-hosted. |
| Voyage AI (`voyage`) | Free tier | own key | Retrieval-focused models. |
| Jina AI (`jina`) | Free tier | own key | Free credits without a card. |
| OpenRouter (`openrouter`) | Free tier | reused from AI Providers | Dozens of models behind one key. The `:free` ones allow 50 requests a day (1,000 after buying $10 of credit); paid ones cost cents per million tokens. |
| OpenAI (`openai`) | Paid, low cost | reused from AI Providers | Cents per thousand pages. |
| Ollama on your own server (`ollama`) | Self-hosted | none | Point `OLLAMA_BASE_URL` at a machine that has pulled an embedding model. |
| Custom endpoint (`openai_compatible`) | Depends | optional | Any OpenAI-style `/embeddings` API: LM Studio, vLLM, LiteLLM, Together, … |

Hosted options send document text to that vendor at index time and query
text at search time; `OFFLINE_MODE=true` refuses them. Ollama Cloud and xAI
(Grok) are not offered: as of September 2026 Ollama Cloud serves chat models
only and rejects embedding calls, and xAI documents an embeddings endpoint
but lists no embedding model for it.

Use **Test connection** in Settings before saving — it embeds one short
string with the unsaved values and reports the vector size or the exact
error. Changing the provider or model takes effect for re-indexes and newly
opened collections immediately (no restart), while collections already open
keep searching their existing index until you re-index them.

### Security considerations

**In the default shared-appliance mode, everyone admitted can access the team
corpus.** Enable private collections for verified per-person access; otherwise
network admission is the main trust boundary. These settings control exposure:

| Setting | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | This machine only. Docker sets `0.0.0.0` itself, where the published port controls exposure. |
| `BIND_ADDRESS` | `127.0.0.1` | Published host interface for Docker Compose. Set explicitly for a protected network deployment. |
| `AUTH_PASSWORD` | empty | No auth. Required for anything reachable beyond loopback unless an identity proxy is the exclusive ingress. |

The defaults are safe together: a loopback-only bind needs no password. Change
one and you must change the other — the app warns loudly at startup if it is
bound to the network with no password set.

**For a shared deployment, set `AUTH_PASSWORD` and put TLS in front.** Run a
reverse proxy such as Caddy or nginx, or a private network such as Tailscale,
so the proxy or network is the only route in. If your organisation already has
single sign-on, an authenticating proxy or OIDC provider works too. Full
walkthrough, including how to verify the bypass is closed:
**[docs/DEPLOYMENT.md](DEPLOYMENT.md)**.

By default everyone who gets in sees the whole corpus; Clio has no accounts
of its own. Organisations that already run sign-in — their own OIDC provider
or an authenticating proxy ([docs/IDENTITY.md](IDENTITY.md)) — can set
`PRIVATE_COLLECTIONS=true` for per-person collections: each collection is
visible only to its owner until shared (read or readwrite share links, or
with a group from your directory, so joiners and leavers are handled at the
identity provider), enforcement covers every entry point — search, documents, chat, the Library and
the `/mcp` tools — and everything created before the flag stays in a team
tier everyone sees. The mode refuses to start without an identity source it
can enforce. Details: [docs/DEPLOYMENT.md](DEPLOYMENT.md).

**MCP clients are the same people.** A personal token only ever works on
`/mcp`; under an identity provider it carries the identity of whoever minted
it. An OAuth sign-in from Claude Desktop, claude.ai, ChatGPT or Claude Code is
verified by the same rules as a browser session, so an agent sees exactly the
collections its person can, and `MCP_AUDIT_TOOL_CALLS=true` records which
credential read which document.

**Content governance.** Once several people can add sources, every document
records who added it, every upload / deletion / share / token / admin action
lands in an audit trail, anyone can report a document, and admins can remove
one and block its hash from being re-added. Documents are scanned at ingest
by local rule packs (abuse-material indicators, attack planning, weapons and
drug trade, explicit content, credential dumps, secrets); `CONTENT_POLICY_ACTION`
decides whether a finding flags, quarantines (hides until approved) or rejects
the document. A separate wording scan badges possible prompt injection;
`INJECTION_SCAN_ACTION` chooses whether that also queues an admin task
(`review`, the default), only badges the source (`warn`), or is off. Reviewer
decisions tune that scan (rules that are usually wrong are turned down, and
admins can mute a rule or allow a wording), the queue takes bulk approve and
remove, and a passage that still reads as instructions to an AI is labelled
as quoted data in search, chat and MCP results rather than hidden. Personal
data is found locally too — Microsoft Presidio when installed
(`requirements-pii.txt`), built-in patterns otherwise — and `PII_SCAN_ACTION`
decides whether a dense page is labelled confidential, queued or held;
`PII_REDACT_OUTPUTS` masks it in results.
Collections carry a sensitivity label — `restricted` ones cannot
be shared and are invisible to MCP clients without an explicitly scoped token —
and `AUP_REQUIRED=true` makes each identity accept an acceptable-use policy
before adding sources. Everything runs locally; the optional LLM second
opinion is off by default. Full description in
[docs/DEPLOYMENT.md → Content governance](DEPLOYMENT.md#content-governance).

**Also worth setting:**

1. **HTTPS** (`SSL_CERTFILE`/`SSL_KEYFILE`, or terminate at the proxy)
2. **Leave `CORS_ALLOW_ORIGINS` empty** unless a separate web app needs it. Empty
   sends no CORS headers, so other sites cannot read responses; `*` lets any page
   your browser visits read this API. Non-browser clients (MCP, curl, SDKs) are
   unaffected either way. Credentialed cross-origin requests are never allowed
   for the wildcard. A browser write from a page on another site is refused
   unless its origin is listed.
3. **`ALLOWED_HOSTS`**: the host names people reach the app under. Requests
   naming any other host are refused. A loopback install with no password
   needs nothing here; set it for anything reachable from the network.
4. **Rate limits and budgets** are built in — per-identity request limits for
   chat and search are on by default, failed sign-ins are limited per address
   (`AUTH_FAILURE_LIMIT`, 10 a minute), an MCP class and a daily
   provider-token budget per person are opt-in, and each collection has a
   storage cap (`RATE_LIMIT_*`, `CHAT_DAILY_TOKEN_BUDGET`,
   `COLLECTION_STORAGE_LIMIT_BYTES`). Tune them for your model's capacity; a
   proxy in front can add coarser protection.
5. **Air-gapped environments** — set `OFFLINE_MODE=1` to disable cloud AI
   providers, web fetching and model downloads entirely (see
   [docs/AIRGAP.md](AIRGAP.md)).

Stored credentials (the OCR vision key) are masked in `GET /api/config` and
never returned to a client.

### Backup & recovery

Everything stateful lives in the data directory (`DATA_DIR`: `./data`, or the
`/app/data` volume in Docker):

```
data/app.db                                 collections, settings, tokens, audit trail
data/answer_cache.db                        cached answers (safe to drop)
data/collections/<id>/documents/            the stored source files
data/collections/<id>/indexes/metadata.db   chunks, document records, tables, Library records
data/collections/<id>/indexes/bm25.db       keyword index
data/collections/<id>/indexes/*.index       vectors (FAISS)
data/models/                                downloaded models (re-downloadable)
```

`scripts/backup.py` takes consistent snapshots of the SQLite databases even
while the server runs, writes a SHA-256 manifest, and verifies before it
restores:

```bash
python scripts/backup.py backup  --data ./data --out clio-backup.tar.gz
python scripts/backup.py verify  clio-backup.tar.gz
python scripts/backup.py restore clio-backup.tar.gz --data ./data-restored
```

Vector indexes are plain files, so for a backup you must be able to restore,
stop the server first (`docker compose stop`) or take a volume snapshot. A
single collection can also be exported as a `.clio.zip` from the Collections
view. [DEPLOYMENT.md](DEPLOYMENT.md) shows the same commands run against
a Docker volume.

---

## Development

```bash
pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
python -m pytest                              # backend tests
scripts/update_constraints.sh                 # re-pin every dependency (needs uv); then test and review the diff
cd frontend && npm install && npm run dev     # http://localhost:5173, proxies to the backend on :8473
cd frontend && npm test && npm run lint       # frontend tests and lint
cd frontend && npm run build                  # production build into frontend/dist (served by FastAPI)
pip install -r requirements-e2e.txt && python -m pytest e2e   # browser tests against the built app
```

The backend is FastAPI on Python 3.12 or newer; the frontend is Vue 3 +
Vite + Pinia + Tailwind/DaisyUI on Node 20.19 or 22.12 and newer, built into
`frontend/dist` (gitignored) and served with immutable cache
headers for hashed assets. Docker builds it in a dedicated stage, and
`run.sh` / `run.bat` build it on first run. How the pieces fit — retrieval,
chat, MCP, governance, the Library — is in
[docs/ARCHITECTURE.md](ARCHITECTURE.md).

```
clio/
├── main.py              App assembly: middleware, lifespan, routers, frontend serving
├── config.py            Every setting, loaded from .env
├── api/                 HTTP routers, one per domain (documents, search, chat, collections,
│                        research, mcp, sharing, admin, governance, …)
├── services/            Business logic: extraction, chunking, embeddings, vector and keyword
│                        indexes, retrieval and reranking, chat tools, MCP server, governance
│   ├── indexing/        The indexing pipeline
│   └── research/        The Library (papers and books)
├── models/schemas.py    Request and response models
├── frontend/            Vue 3 app (src/components, src/stores, src/utils)
├── skills/clio/         Agent skill and a dependency-free CLI
├── skills/clio-deploy/  Agent skill for installing Clio behind a corporate firewall
├── scripts/             Setup, backup, preflight, image packaging, load and retrieval benchmarks
├── tests/               Backend test suite (pytest)
├── e2e/                 Browser tests: a real server, the built frontend, test collections
├── docs/                Deployment, architecture, identity, on-prem, air-gap, Library guides
├── Dockerfile           Multi-stage image: frontend build, dependencies, slim runtime
└── docker-compose*.yml  Standard, on-prem and hardened deployments
```

---

## FAQ

**Does it need a cloud AI provider?**
No. Without any model or API key you can add sources, search them with
**Find** (passages and spreadsheet rows, with links to the page or row), use
most of the Library (analysis, renaming, references, the citation
map), and connect AI clients over MCP, whose own model then does the
answering. Indexing, search and reranking run locally; only written answers
(**Ask**, **Reports**, Library screening verdicts and reviews, suggested questions)
and describing pictures need a model, and asking a question in Ask with none
connected runs it in Find instead. For answers, use any provider you trust —
Anthropic, OpenAI, Gemini, OpenRouter, Ollama Cloud — or a model you run
yourself (Ollama, vLLM, LM Studio, llama.cpp, any OpenAI-compatible
endpoint), set once for the whole deployment with `AI_PROVIDER`
([docs/ONPREM.md](ONPREM.md)).

**Can I use it offline?**
Yes. Search and embeddings are local after the first run (the model
downloads once; the Docker image has it built in). For a deployment that must
never reach the internet, build the offline bundle and run with
`OFFLINE_MODE=1` ([docs/AIRGAP.md](AIRGAP.md)); answers then come from a
model you host.

**Which file types does it read?**
PDF, Word (DOCX), PowerPoint (PPTX), Markdown, text, HTML, JSON/JSONL,
CSV/XLSX (as queryable tables), PRA models (Open-PSA MEF and SAPHIRE MAR-D
exports, or a zip of one; [details](PRA.md)), sixty-plus programming and configuration
languages, audio and video recordings (the speech is transcribed; what a video
shows on screen is read as well once that is turned on, see the next
question), and images (described by a vision model). Scanned PDFs are read with OCR when it is enabled, and Settings → Custom file
types teaches it a format of your own.

**Can it read the slides and shared screens in a meeting recording?**
Yes, once it is turned on: Settings → Features → Transcription → *Read what
video recordings show on screen*, or `ENABLE_SCREEN_TEXT=true`. It is off by
default. Clio then looks at the picture about once a second, and each time it
changes to something that stays put (the next slide, a shared window after a
scroll) that one frame is read: by the vision model if one is chosen for OCR,
otherwise by Tesseract. The text goes into the transcript at the moment it
appeared, as `On screen [12:40]:` followed by what was read, so a search finds
a recording by a word that was only ever on a slide, and the result says when.
A speaker's camera in the corner is ignored, and a stretch of people on camera
adds nothing.

- **What it needs.** The full image, which has the video decoder (PyAV, no
  ffmpeg binary) and Tesseract. With no OCR engine and no vision model the
  recording is transcribed as before and nothing else changes. The slim image
  has neither and refuses recordings, as it always has.
- **What it costs.** A one-hour 1080p recording on four CPU cores took
  4 minutes 30 seconds to index with speech alone and 6 minutes with the screen
  read as well: half a minute to find the pictures and the rest for Tesseract
  to read 120 of them, several at a time. At most 120 pictures are read from one
  recording, the ones shown longest, so a vision model is called at most 120
  times for it.
- **What to expect.** Tesseract reads slides well; small text in a shared
  editor or terminal comes out with mistakes, and a vision model does better
  there. A slide is timed from the first keyframe that shows it, which in
  most recordings is the moment it appears. Recordings indexed before this
  was turned on are not changed; index them again to add what they show.

**How do I know an answer is right?**
Every answer cites numbered sources you can open at the passage and page, and
says when the sources do not establish something. Find shows the passages
themselves with no model in between. In the Library a model's
statement is kept only if its quote is found in the source.

**Can several people use it?**
Yes, but Clio has no accounts. Set a shared password (`AUTH_PASSWORD`) and
everyone who knows it sees the same corpus. An organisation that already runs
single sign-on can use its own OIDC provider or an authenticating proxy for
per-person collections, sharing and an audit trail
([docs/DEPLOYMENT.md](DEPLOYMENT.md), [docs/IDENTITY.md](IDENTITY.md)).

**Can Claude Desktop, claude.ai or ChatGPT use it?**
Yes, when the deployment has an identity provider. They add the `/mcp` URL as
a custom connector and sign in there; the app is the OAuth resource server and
your IdP does the login. Claude Code, Codex, VS Code and AnythingLLM can do
the same or use a personal token from Connect
([docs/IDENTITY.md](IDENTITY.md#oauth-for-mcp-clients)).

**Can an agent add to a collection, not just read it?**
Yes, with a personal token minted with *Allow adding and updating sources*:
the `write_document` tool creates, replaces or appends text sources, indexed
and audited like an upload. There is deliberately no delete tool.

**Does it run on Windows?**
Yes: Docker Desktop, or Python with `run.bat`.

**Can I delete the embedding model cache?**
Yes. The default ONNX backend keeps it in `<DATA_DIR>/models/fastembed/` (or
`/opt/clio/models/fastembed/` inside the Docker image); the PyTorch backend
uses the Hugging Face cache under `~/.cache/huggingface/hub/`. It downloads
again on the next start, with progress shown in the app.

---

## License

Clio is open source under the [MIT License](../LICENSE), copyright Jordan Boyce.
Use it, change it and deploy it anywhere, including commercially and inside
internal systems, as long as the copyright notice and the license text travel
with the software. The license covers Clio's own code; the models it downloads
(embedding, reranker, Whisper, Docling) and the Python and npm packages it
depends on carry their own licenses.

## Contributing

Clio is a single-maintainer project and **does not accept pull requests**.
Issues are welcome and read: bug reports, feature requests, questions about a
deployment and documentation mistakes all belong in
[GitHub Issues](https://github.com/jordanboyce/clio/issues/new/choose). A pull
request opened from a fork is closed automatically with a note pointing there.
What makes a report easy to act on is in [CONTRIBUTING.md](../CONTRIBUTING.md);
security problems go through [SECURITY.md](../SECURITY.md), not a public issue.

---

**Clio** — The record remembers.
