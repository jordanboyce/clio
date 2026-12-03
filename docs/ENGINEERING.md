# Engineering conventions

The rules the code follows, so that a change can be checked against them.
Each one is already applied across the codebase; the last section lists what
was found and deliberately left for later.

## HTTP

- **Status codes say what happened.** 401 means not authenticated (with a
  `WWW-Authenticate` challenge); 403 means authenticated but not allowed; 404
  means the resource is missing or the caller may not know it exists; 409
  means the request conflicts with current state (cancelling a finished job,
  publishing a team collection, suspending yourself); 410 means a share link
  that was revoked or expired; 422 means well-formed input that fails
  validation (including a configuration save that the config manager
  rejects); 413 and 429 carry `Retry-After` where it applies. A client
  mistake is never reported as a 500.
- **Creation returns 201**, including MCP tokens. Long-running work returns
  202 while a job was started and 200 when there was nothing to do.
- **`except Exception` never swallows an `HTTPException`.** Re-raise it
  first, then handle the rest.
- **A 500's reason is for whoever runs the server.** The handler in `main.py`
  passes a 500's `detail` to an admin (on a one-person install, everyone) and
  gives anyone else `{"detail", "code": "internal_error", "request_id"}`, with
  the reason logged under that id. Other statuses pass through untouched.
- **A secret never travels in a URL.** Keys go in the body or a header; a
  query string is written to every proxy's access log. `POST
  /api/agent/config` still accepts its old query form for scripts, marked
  deprecated in the spec and answered with a `Deprecation` header.
- **An unrestricted server path is an admin's call.** While
  `LOCAL_SOURCE_ROOTS` is unset, naming a server path to index needs
  `require_admin` (a no-op on a one-person install); the collection's own
  staging folder, where browser uploads land, is open to every writer.
- **A model's own code runs only for a model an operator chose.** Loading a
  sentence-transformers model with `trust_remote_code` runs Python from its
  repository with the server's privileges, so it is passed only for the
  catalog models that need it and for `EMBEDDING_MODEL`
  (`services/embedder.py: trusts_remote_code`). A collection may name its own
  model on create, update, re-index or clone; a name outside the local catalog
  needs `require_admin` there, as the server-wide model does.
- **Authorisation runs before any check that could reveal server state.**
  Path existence checks come after the write and acceptable-use checks.
- **GET does not write.** The remaining exceptions are audit entries on
  exports and a one-time user upsert on first sight, both idempotent.
- **PUT and DELETE are safe to repeat.** A second DELETE answering 404 is
  acceptable (the state is the same); a DELETE that returns a useful body
  keeps 200.

## Input

- **Request bodies are Pydantic models with constraints**: `Literal` for
  fixed sets (chat roles and scopes, artifact types, share permissions,
  research job kinds and depths), `max_length` on free text and on lists,
  `ge`/`le` on numbers. FastAPI then returns 422 on its own and hand-written
  checks are not needed.
- **Every SQL value is a parameter.** Identifiers come only from constants or
  from the table's own schema (aggregate columns are checked against it).
- **Model-written SQL is sandboxed**: a read-only connection, one statement,
  an authorizer that permits reads of the structured-data tables only (not
  `documents`, `chunks` or `sqlite_master`), a five-second progress-handler
  deadline, no `randomblob`/`zeroblob`, a 1 MB cap on any value it builds
  (`SQLITE_LIMIT_LENGTH`) and an 8 MB cap on the rows it returns.
- **Hostile files are parsed with limits.** Zip containers are sized up
  before a parser opens them (`check_zip_container`); Office, ODF, EPUB,
  PDF text and PRA model parsing runs in a helper process with a deadline and a memory cap
  (`services/extract_sandbox.py`); a document upload over
  `MAX_UPLOAD_FILE_MB` is refused before its body is read.
- **A server-side fetch connects to the address it checked.** Link fetching
  refuses anything not `is_global`, resolves once and pins the connection to
  that address, and re-checks every redirect; git follows no redirects; a
  request-chosen model endpoint passes `AI_ALLOWED_BASE_URLS`.
- **An imported bundle is data, not code.** Its `metadata.db` is opened with
  `trusted_schema=OFF` and loses its triggers and foreign views; policy,
  injection and personal-data verdicts, hashes, sizes and attribution are
  decided again here; its vectors are never loaded.
- **A CSV cell is never a formula.** Every CSV export goes through
  `services/csv_safety.py`.
- **Secrets never reach the log.** Share tokens are logged as a six-character
  prefix.
- **Indexes cover the hot predicates**: `documents(content_hash)` for upload
  de-duplication, `upload_jobs(status, collection_id)` for the pollers. An
  index that duplicates a `UNIQUE` constraint is dropped.

## Code

- **Named constants, not repeated literals**: `MCP_MAX_TOP_K`,
  `MCP_MAX_PER_COLLECTION_K`, `DEFAULT_SEMANTIC_WEIGHT`,
  `DEFAULT_OLLAMA_MODEL`, `_AUDIT_COLLECTION_LIMIT`,
  `MAX_LOCAL_FILES_PER_REQUEST`. A clamp that appears twice becomes a
  function.
- **Guard clauses over nesting.** Deep loops are extracted into a function
  that returns early.
- **Shared implementation lives in the base class.** `DatabaseBackend` holds
  the methods that are identical for SQLite and Postgres; the parity test
  checks that the two backends implement the same abstract surface.
- **Dead code is deleted**, not kept for later. A function with no reference
  anywhere in the repository, tests included, goes.
- **Duplicated construction is extracted**: one `_provider_from_headers`
  serves both the key-validation and model-listing endpoints.

## Frontend

- **List keys are identities.** Chat messages carry ids; search results key
  on `chunk_id`; history on its cache key; selected paths on the path. An
  index key is used only for a static, position-based list (citation
  numbers, key-combination parts).
- **A stream writes to the message it started**, not to whatever is active.
  `addStreamingMessage` returns the binding and every later write takes it;
  the fetch is aborted on unmount.
- **The newest request wins.** Debounced lookups carry a sequence number and
  a late reply is dropped (see `ModelPicker.vue`, `SupersedeDialog.vue`,
  `ResearchTab.vue`, `SearchTab.vue`).
- **An element that says `role="dialog"` behaves like one.** Native `<dialog>`
  with `showModal()` through `useModal()` where possible; otherwise
  `useOverlayFocus()` supplies focus-in, Tab containment, Escape and focus
  restore.
- **Every field has a name**: a visible `<label>` or an `aria-label`, never a
  placeholder alone.
- **Every view has one `h1`**, through `PageHeader.vue` (title, one quiet line
  under it, actions on the right). It carries `data-main-focus`, which is
  where the "Skip to content" link lands. The tab title and the spoken route
  change come from `utils/pageTitle.js`.
- **Counts, dates and errors are written one way.** `countOf(n, 'source')`
  for a count, `formatDate` / `formatDateTime` / `formatAgo` for time (all in
  `utils/format.js`). A message a person reads is a sentence of ours or the
  server's `detail`, never the HTTP client's wording or a bare status text.
- **Something that fails says so to a screen reader**: an inline error block
  is `role="alert"`, a wait is `role="status"`, a `<progress>` has an
  `aria-label`.
- **Print is a supported output.** The `@media print` block in `style.css`
  drops the shell and the controls; mark anything else that is screen-only
  with `no-print`.
- **Strict equality and block scoping** are enforced by ESLint (`eqeqeq`
  with the `== null` idiom allowed, `no-var`).
- Props are read-only, listeners are removed on unmount, static layout is
  utility classes rather than inline styles.

## Vocabulary

One word per concept in everything a person reads: labels, aria-labels,
titles, placeholders, messages and download names (work order C7, roadmap
U4). `frontend/src/utils/__tests__/vocabulary.test.js` fails on a retired
word in any component template. Code, ids and API fields keep their names.

| Concept | Say | Not |
|---|---|---|
| The asking view | **Ask** | Chat tab |
| One conversation in Ask | **chat** | chat session, conversation |
| The search view | **Find** | Search sources |
| Starting Find again | **Start over** | New search |
| The papers view | **Library** (and **paper** only inside it) | Research |
| What a person adds | **source** | document, doc, file (a *file* is still a file on disk) |
| What search returns and cites | **passage** | chunk, indexed text |
| Saved, generated write-ups | **Reports**, a **report** | Generate, artifact |
| Guidance attached to answers | **Saved instructions** | Expertise, pack |
| Agents over MCP | **Connect**; the switch is **agent access (MCP)** | MCP page, MCP Server |
| Where paper details come from | **catalogue** | registry |
| Ask's Quick / Deep | **Answer depth** | |
| The drawer's preset for how much is sent | **Context size** | Answer depth |

## Left for later

Found in the same review and not applied, because each is a larger change
than a convention fix. In rough order of value:

1. **One error envelope** (`{"detail", "code", ...}`) across the main API, as
   `/api/v1` already has; a global request-body size limit in middleware
   (document uploads have one, `middleware/upload_limit.py`).
2. **Refactors**: `execute_tool_calls` to a dispatch table, `create_provider`
   to a registry like `embedding_providers.py`, `_run_turn` and
   `DocumentIndexer.search` split along their stage markers, then
   `UploadService`, `mcp_server.py`, `MetadataStore` and `CodeExtractor`
   split by the sections they already have.
3. **Judgement calls**: PATCH for the partial updates that use PUT; PUT for
   the settings endpoints that use POST; 503 or 429 instead of 409 for a full
   queue; 401 with a challenge from `require_admin` when there is no identity
   at all; 204 for the delete acknowledgements the frontend does not read.
