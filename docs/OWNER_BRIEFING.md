# Clio: the owner's briefing

As of 2026-12-11.

A briefing for Clio's maintainer, written to be read aloud: how the system
works, where its power comes from, the decisions behind it, and what needs
watching. It is plain prose on purpose, so it can be fed to a notebook tool
(NotebookLM and the like) and turned into an audio overview.
[ARCHITECTURE.md](ARCHITECTURE.md) is the detailed map; this is the story.

## 1. What Clio is, in one breath

Clio is a self-hosted knowledge base that answers questions from your own documents with citations, and then checks its own answers with code that has no AI model in it. That last part is the product's spine. Most retrieval tools ask you to trust the model; Clio marks any sentence whose numbers, dates, identifiers or quotes are not in the passage it cites.

It has two front doors, and they are equal. People use the browser app, with three main views: Ask for cited answers, Find for the exact passage, and Library for what each source is and how sources connect: papers and books, and also notes and pages linked by Markdown, wiki links and front matter. AI agents use MCP, the Model Context Protocol, at the path `/mcp`. Claude, ChatGPT, Claude Code, Codex and Cursor can all read from it, and with permission write notes back into it. A bug in the agent door is a core bug, not a bug in an add-on.

The stack is deliberately ordinary. The backend is Python on FastAPI, and the frontend is Vue 3 with Vite, Pinia and Tailwind with DaisyUI. Everything is served from one port, 8473. Storage is per collection: a SQLite metadata database, a FAISS vector index and a SQLite full-text index for keywords, all in plain files on disk. Postgres is an opt-in alternative for the app's own database.

The licence is MIT, and there are no accounts, no login page and no telemetry. One container image runs on a laptop, a team server or an air-gapped network. A useful way to hold it in your head: "NotebookLM for files you own". The intelligence lives in whichever model you trust; Clio owns the trustworthy data layer in front of it.

The codebase is large for a solo project: about 114 service modules, around 220 test files, and roughly 3,900 backend tests plus about 850 frontend tests. A domain-specific financial edition lives on a separate branch called `fintech`, which is a superset of `master`.

## 2. How a document gets in

Every source, however it arrives, goes through one pipeline: extract, scan, chunk, embed, and write to the index. A browser upload, a synced folder, a git repository, a web link and an agent's note all end up in the same `DocumentIndexer`. That sameness is what lets governance and auditing hold everywhere.

Extraction handles PDF, Word, text, Markdown, source code with language awareness, and audio through transcription. Before anything is indexed, a content-policy scanner sorts each source into clear, flagged, quarantined or rejected. A separate scan looks for wording aimed at an AI reader, the classic prompt-injection shape, and a personal-data detector can run as well. Every file is hashed and checked against a blocklist, and the uploader's identity travels down with it.

The single biggest quality win in the project lives here. Each passage is embedded together with its source's name and its section heading, not as bare text. On the retrieval benchmark, that took recall at ten from 0.31 to 0.98. If you ever touch chunking or embedding, rerun the benchmark in `scripts/retrieval_bench.py` before you trust the change.

Spreadsheets are the deliberate exception. A CSV or Excel sheet is never chunked or embedded; it becomes a typed SQL table. The reason is simple: a total or a ranking should be computed, not guessed from passages. The extractor even sniffs past messy preamble rows to find the real header.

Anything with more than one file runs as a background job. Jobs wait in a first-in, first-out queue, at most one per collection, under a process-wide cap. Cancelling is cooperative and checked between files and before each embedding batch. An index job keeps what it needs to run again and checkpoints each completed file or URL inside its `rerun_spec`. At startup, a job that was still waiting is queued again as it was, and one that was running is marked interrupted and offered "Run again", with its staged uploads kept; rerunning skips every checkpointed item immediately without re-hashing or re-fetching completed work. Library jobs still live in memory, and a report left generating is marked failed.

## 3. From a question to a checked, cited answer

There is exactly one retrieval path and exactly one chat pipeline, and that is a rule, not an accident. Search, chat context and every MCP tool go through `DocumentIndexer.search`. Chat runs through a single generator in `api/chat.py`. The streaming endpoint, the plain endpoint and the agent's ask tool all drain that same generator.

Retrieval is hybrid. Keyword matching with BM25 and vector similarity are blended, with the balance chosen per query by a small planner. Quarantined documents are filtered out, and then a local cross-encoder reranker reorders a wider pool of candidates. The reranker runs on ONNX by default, so no PyTorch is needed. Under a burst of agent calls, a search that cannot get a reranker slot in time answers in retrieval order and says so. Bounded latency is the contract.

The chat pipeline runs in this order: answer cache, provider, retrieval, prompt, agent loop, follow-up questions, usage accounting. Quick mode answers in one model pass. Deep mode runs a tool loop where the model can search, read a document's context, and query tables with SQL. That SQL runs in a sandbox: read-only, one statement, structured tables only, with a five-second budget.

Then comes the answer check, in `services/answer_check.py`. For every sentence that cites a source, each figure (digits or written-out numbers including compounds like "twenty-five" and "two hundred fifty"), identifier and quoted phrase must appear in the cited passage, and unambiguous negation or prohibition inversions are flagged as `polarity_mismatch`. For every sentence that cites nothing, any specific it states must appear somewhere in the evidence the model was given. Both checks are pure deterministic code with no LLM in the loop and never raise, so a bug in the checker can never fail a turn.

Be clear about the check's limits. It does not judge general meaning or subtle reasoning: a fair paraphrase passes, and so does a sentence that attaches a real figure to the wrong entity. Ambiguous prose words ("one", "once", "single") are left alone unless part of a compound number, and "not found" meta-statements are never flagged as polarity mismatches. That honesty is part of the design, and the public challenge page invites people to find gaps.

Two supporting pieces matter. The answer cache matches a rephrased question, but refuses a match if numbers or negations differ, and it re-fingerprints the cited sources on every hit. And every AI surface builds its model client through one function, `ai_service.create_provider`, which is where offline mode and the operator's defaults are enforced.

## 4. The agent door: MCP, tokens and tools

The MCP server is embedded in the app at `/mcp` and exposes the same primitives the in-app chat uses. Agents can search one collection or all of them, run literal or regex scans across documents, read a document's context, and query tables. Collections, documents and tables are also exposed as MCP resources. The transport is stateless streamable HTTP, with a legacy server-sent-events transport at `/mcp/sse` for older clients.

MCP itself makes no model calls. The one exception is `ask_documents`, a thin adapter over the same chat pipeline. It is advertised when the operator has configured a deployment model (`AI_PROVIDER`), or when an MCP caller supplies per-request bring-your-own-key headers (`X-AI-Provider` and `X-AI-Key`, plus optional `X-AI-Model` / `X-AI-Base-URL`), routed through the same `api/chat.py` and `ai_service.create_provider` choke points.

Access for agents is by personal token. Tokens are read-only by default, can be scoped to specific collections, expire, and can be revoked. Writing needs an explicit flag at mint time. Replacing a file a person uploaded needs a second, separate flag. Connector-style clients such as Claude Desktop or ChatGPT can instead use OAuth against the organisation's own identity provider. Clio implements only the resource-server half of the spec, with no authorisation server of its own.

Writes are careful. An agent's write stages the new bytes outside the documents folder, indexes them, swaps the file in, and only then retires the old rows. A failure before the swap changes nothing. Updates carry the document id the agent last read, so an agent cannot overwrite a version it never saw. There is deliberately no delete tool.

Three engineering choices are worth knowing. Every synchronous tool runs on a worker thread, so one slow query cannot stall every other client. Regex scans run in a separate child interpreter that is killed after ten seconds, because Python's regex engine cannot be interrupted. And every tool result passes through one function, `_tool_response`, which is where optional per-call auditing happens: metadata only, never passage text. A new tool gets auditing for free.

The tool surface is budgeted. A test caps the MCP tools at 32, so adding one is a conscious trade.

## 5. Identity, access and governance

Clio has no user accounts, and that is a design decision, not a gap. By default it is an open appliance: anyone who can reach it is the user, optionally behind a shared password. Organisations that already run sign-in plug in their own: a bearer token from their OIDC provider, or a header from an authenticating reverse proxy. `services/identity.py` is the only place a request becomes a person.

The codebase is built around choke points: each sensitive decision is made in exactly one place. Identity has one. Collection authority has one, in `require_collection_access`, with three tiers. An owner can change how a collection is built, a read-write contributor can add and remove sources, and a reader consumes. Stored credentials have one, `secret_box.py`, which encrypts keys on the way into the database. Model providers have one, as section 3 said. When you add a feature, find its choke point and go through it.

Administrator checks follow a deliberate rule. On a one-person, open install, `require_admin` is a no-op, because everyone is the admin. Once private collections are turned on, it fails closed, and private collections refuse to start without an identity provider. Admins are listed by email in `ADMIN_EMAILS`, or named by a group from the identity provider in `ADMIN_GROUPS`, so joiners and leavers are handled in the directory.

Governance travels with the data. Sources carry sensitivity labels and markings. Quarantined documents are filtered at retrieval, in the MCP document tools, and on the file-serving endpoints. Restricted collections cannot be shared and are hidden from agents unless a token is scoped to them. An append-only audit trail records uploads, decisions and, optionally, every agent tool call.

One subtle threat model is worth knowing by name. Collection guides, descriptions and expertise packs are written by people but read by other people's agents. That is a prompt-injection channel. Clio scans that text on save, wraps it in labelled provenance blocks, and tells agents it is data, not instructions.

## 6. Deployment: one image, laptop to air gap

The same container image runs everywhere, and configuration changes its posture, not its code. The image is built in stages: a Node stage builds the frontend, a dependency stage installs Python packages, and a slim runtime stage runs as an unprivileged user, ID 10001, with a health check. There are three published variants: `latest`, which is the full image; `slim`, which drops PyTorch and OCR and runs on ONNX alone; and `bge`, which uses a different embedding model.

The embedding and reranker models are baked into the image, so a fresh install works with no download. Setting `OFFLINE_MODE` turns off cloud model providers, hosted embeddings, web fetching and model downloads entirely. Only a local model through Ollama, or an OpenAI-compatible endpoint the operator runs, is allowed.

The defaults are the safe solo posture: listen on loopback only, no cross-origin access. At startup, `main.py` runs a posture check that warns about, or refuses, any configuration promising more safety than the app can deliver. One switch, `CLIO_PROFILE=secure`, hardens everything at once: offline mode on, agent-call auditing on, link fetching off, tokens limited to 90 days, and every source scanned for injected instructions and personal data. Under that profile the warnings become refusals to start.

There is a capacity story too. FAISS vector indexes are unloaded from memory when a collection sits idle and reloaded on the next read. A readers-writer lock lets searches run in parallel while any write takes the index exclusively, because FAISS crashes the process if an index changes under a search. Metrics for Prometheus are available but off by default, and they carry route templates, never document ids.

## 7. The architecture decisions, and why

These are the choices that give Clio its character. Each one trades something away on purpose, so it is worth being able to defend them.

1. **Verify with code, not with another model.** The answer check is deterministic, cheap and explainable. Asking a second model to grade the first only moves the trust problem. The cost is that the check is narrow: it catches invented specifics, not misreadings.
2. **One path for everything.** One retrieval function, one chat pipeline, one provider factory. A fix lands once and reaches the browser, the API and every agent. The cost is that this code is load-bearing, so changes there need the full suite.
3. **Choke points over scattered checks.** Identity, collection authority, credentials, providers, audit: each decided in one module. Security review becomes reading a handful of files instead of every endpoint.
4. **Tables are computed, never guessed.** Spreadsheets become SQL, because a model summing numbers from passages will eventually be wrong with confidence.
5. **No accounts.** Clio leans on the identity an organisation already runs. That removes passwords, resets and a user store from the attack surface, at the price of being an open appliance by default.
6. **Local-first models.** Embedding and reranking run on the machine, on ONNX by default. A hosted model sees only the passages it is asked about. This is what makes the air-gap story real.
7. **Agents are first-class.** MCP is not a plugin; it is the second front door, with its own tokens, write safety and audit.
8. **Budgets on the surface.** Settings and tools are capped by tests. Every new knob is a cost to every operator, so the codebase makes you pay for it consciously.
9. **Plain files on disk.** SQLite and FAISS per collection mean backups, export and import are just files, and a collection travels as a bundle.

The common thread: Clio would rather refuse, mark or say "not found" than be silently wrong.

## 8. Tests, budgets and conventions

The test suite is the real specification, and several tests exist to stop the project growing in the wrong direction. The backend has about 3,900 tests and takes around four minutes; the frontend has about 850 with Vitest, plus ESLint, plus an npm audit that fails the build on any critical advisory. None is open; five moderate ones remain, all through `@vue/test-utils`, which runs only in tests; fixing them would mean downgrading it.

Three kinds of test deserve special mention. The surface-budget test caps configuration settings at 207 (held at zero additions during hardening) and caps MCP tools at 32. The API contract test compares the stable `/api/v1` surface with a published OpenAPI file and forbids removals and type changes, so registered applications never break silently. And the retrieval benchmark measures recall, ranking quality and latency against a versioned fixture corpus.

The written conventions live in [ENGINEERING.md](ENGINEERING.md), and they are concrete. Status codes mean what they say: 401 is unauthenticated, 403 is forbidden, 404 can also mean you may not know this exists. A client mistake is never a 500. A secret never travels in a URL. Every SQL value is a parameter. GET never writes. Authorisation runs before any check that could reveal server state. Request bodies are Pydantic models with length and range limits.

Test names read as sentences, for example `test_a_user_may_not_move_their_collection_to_an_unvetted_model`. The docs follow the same plain style, and [ARCHITECTURE.md](ARCHITECTURE.md) is the map. When you are unsure where something belongs, read the architecture file first: it names every choke point and the pitfalls that have already bitten.

The frontend has its own rules. Components use DaisyUI's semantic colour tokens, never hard-coded colours, so themes work. Raw HTML rendering is only allowed after a named sanitizer, and each use is marked in the source. The app opens with one bootstrap request instead of about 26.

## 9. The December 2026 hardening pass

The hardening pass closed one real security hole and made builds reproducible, with the suite passing.

**The security fix: remote code through embedding models.** Each collection may name its own embedding model, and the loader passed `trust_remote_code` for every name. That flag downloads Python from the model's repository and runs it with the server's privileges. So anyone who could create a collection could make the server run code they control. Now that code runs only for the two catalog models that need it and for the operator's own `EMBEDDING_MODEL`. Naming a model outside the catalog needs an admin, on create, update, re-index and clone alike. Nine new tests cover it, and five of them fail on the old code.

**One pinned set of dependencies.** Before, every build installed whatever was newest that day. Now `constraints.txt` pins 118 packages, and `constraints-pii.txt` (54 packages) plus `constraints-docling.txt` (109 packages) pin the optional Presidio and Docling extras—all generated by `scripts/update_constraints.sh`, applied by the Dockerfile, and audited in CI. PyTorch stays pinned in the Dockerfile and comes from PyTorch's CPU/CUDA index. Auditing the pinned set exposed advisories in transformers 4, so the project moved to transformers 5 and sentence-transformers 6, with a small compatibility fix in the embedder.

**Supply chain.** Every GitHub Action is now pinned to a commit hash, not a movable tag, and Dependabot proposes updates monthly in one grouped pull request. A dependency audit job runs pip-audit against all three pinned constraint files, with two accepted advisories documented.

**Smaller fixes.** The OpenAPI file was regenerated under the pinned FastAPI. Each raw-HTML render in the frontend is now annotated with the sanitizer that protects it. A network-analysis test now passes whether or not SciPy is installed, after it turned out NetworkX's SciPy path disagrees with the textbook formula that Clio follows.

## 10. What the owner has to keep doing, and the open risks

The system mostly runs itself, but a few duties are now yours on a schedule, and a few risks are known and accepted rather than solved.

**Recurring duties**

- Before each release, and whenever an advisory lands, run `scripts/update_constraints.sh`, run the full suite, read the diff of `constraints*.txt`, and commit all of them.
- Review Dependabot's monthly pull request for GitHub Actions. It changes commit hashes, so check that each new hash matches the release it claims.
- Watch the dependency-audit job. Its two accepted advisories need a fresh look when their packages release fixes.
- Treat any change to `EMBEDDING_MODEL` as a trust decision: whatever model is named there may run its own code on the server.
- Rerun the retrieval benchmark after any change to chunking, embedding or reranking.

**Known limits and open risks**

- The settings budget is capped at 207 and MCP tools at 32. Prefer zero-config features or retiring an old knob before raising a budget.
- setuptools is held at version 81 because PyTorch 2.11 requires it, which leaves two non-runtime advisories accepted until PyTorch moves.
- The answer check catches invented specifics (including written-out numbers) and unambiguous negation/prohibition inversions, not subtle misreadings or wrong reasoning. Do not describe it as more than that.
- A job that was running at a restart is marked interrupted and must be triggered via "Run again" (avoiding crash loops on hostile files), though per-item checkpoints now skip already-completed files and URLs on rerun. Library jobs and reports do not survive a restart at all (roadmap R8 waits on how a resumed job gets a model key).
- Multi-user mode is unsupported on purpose. The app refuses to start with it, and private collections are the supported way to separate people.
- The `fintech` branch is a superset of `master`. Every hardening change here needs merging into it, or the two will drift.

If you remember one thing for the next year, make it this: Clio's value is that it would rather say "not found" than be wrong. Every change should be judged by whether it keeps that promise.
