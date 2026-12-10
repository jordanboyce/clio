# Self-hosting Clio

**It just works. There is nothing to set up.** Start it, open the browser,
add sources, ask questions:

```bash
docker compose up -d      # or: python main.py
# open http://127.0.0.1:8473
```

There is no sign-in, no account to create and no configuration to write.
Clio is built to run on hardware you control: a laptop, a home server, a
machine under a desk, a VM at work. Nothing in the product depends on a cloud
service, a hosted identity service or an outbound connection. You run one
process, point a browser at it, and decide who else can reach it.

Clio has **no accounts**. By default it is an **open appliance**: everyone who
can reach it sees the whole corpus - every collection, every document, every
table, and the same `/mcp` knowledge surface (subject to restricted-source
handling). That is the right default for a machine only you use, and it is why
the app listens on loopback until you say otherwise. If others can reach the
port, [set `AUTH_PASSWORD`](#b-others-can-reach-it-set-a-password).

## The security model in one paragraph

Out of the box nothing but the network protects the app, so the network
default is closed: Python binds `127.0.0.1` and Docker Compose publishes
`127.0.0.1:8473`. To let other people in you make two decisions: how they are
**let in** (almost always a shared `AUTH_PASSWORD`; an organisation with its
own sign-in can use [an identity provider](IDENTITY.md) instead), and how the
connection is **protected** (TLS from a reverse proxy, or a private network
such as Tailscale). The app warns at startup if it is reachable from the
network with no authentication, and refuses to start on an identity
configuration it cannot enforce.

| Setting | Default | What it controls |
|---|---|---|
| `HOST` | `127.0.0.1` | Which interfaces accept connections. Docker sets `0.0.0.0` inside the container; there the published port is the boundary. |
| `BIND_ADDRESS` | `127.0.0.1` | Host interface published by Docker Compose. Set `0.0.0.0` to accept connections from other machines. |
| `AUTH_PASSWORD` | empty | A shared secret required on every request except the probes (`/livez`, `/readyz`, and `/health`, which then says no more than its status). Browsers prompt for it natively (HTTP Basic, any username); API and MCP clients send `Authorization: Bearer <password>`. It does not open [`/api/v1`](APP_API.md), which takes a registered app's credential. |
| `CORS_ALLOW_ORIGINS` | empty | Which *other* web origins may read responses in a browser. Empty is correct unless a separate web app calls the API. A browser write (POST, PUT, PATCH, DELETE) from a page on another site is refused with 403 unless its origin is listed here; clients that are not browsers are unaffected. |
| `ALLOWED_HOSTS` | empty | The host names the app answers to (formerly `MCP_ALLOWED_HOSTS`, still read); any other `Host` header gets 421. Loopback names are always allowed. Empty: a loopback install with no password answers to loopback names only, anything else to any name. List the name people use whenever the app is reachable from the network. |
| `AUTH_FAILURE_LIMIT` / `AUTH_FAILURE_WINDOW_SECONDS` | `10` / `60` | Failed sign-ins one client address may make per window before its credentialed requests get 429 with `Retry-After`. `0` turns it off. |
| `PRIVATE_COLLECTIONS` | `false` | Per-person collections. Only for organisations that already run sign-in; requires `IDENTITY_PROVIDER`. See [IDENTITY.md](IDENTITY.md). |

The legacy `ENABLE_MULTI_USER` flag always refuses to start; see
[Private collections](#private-collections) for the supported replacement.

## Choose a deployment shape

### A. Just you, on your machine

```bash
python main.py            # http://127.0.0.1:8473
# or
docker compose up -d      # http://127.0.0.1:8473
```

Neither default exposes the app to your LAN, and neither needs any
configuration. `./run.sh` / `run.bat` bootstrap a virtual environment and
build the frontend on first run. Add `AUTH_PASSWORD` later if this changes;
nothing about your data changes when you do.

### B. Others can reach it: set a password

For a few people on your LAN or at one site, or a household. Let the machine
accept connections from the network and put a shared password in front:

```bash
# .env
BIND_ADDRESS=0.0.0.0          # Docker; for python main.py use HOST=0.0.0.0
AUTH_PASSWORD=choose-a-long-passphrase
```

Then `docker compose up -d` (or restart). Browsers prompt for the password
natively (any username); API and MCP clients send
`Authorization: Bearer <password>`. Everyone who knows it sees the same
corpus, so this fits a group that is cleared to see everything. It cannot
revoke one person without changing the password for all, and it keeps no record
of who did what. Agents should use [personal MCP tokens](#mcp-clients) rather
than the shared password.

Once the server is reachable from the network, a chat request can no longer
point the server's model calls at an address of its own choosing: only
`AI_BASE_URL` and `OLLAMA_BASE_URL` are called, and the startup log says so.
List other endpoints people may pick in `AI_ALLOWED_BASE_URLS`, or set it to
`any` for the old open behaviour. A loopback-only install is unaffected.

Over plain `http://` on a trusted LAN this works, but the password crosses the
wire in the clear. Prefer shape C, or a private network (shape D), as soon as
anyone is not sitting in the same room.

### C. A team, over HTTPS, behind a reverse proxy

Put a TLS-terminating proxy (Caddy, nginx, Traefik) in front, keep Clio off
the public network, and let the proxy be the only thing that talks to it. Keep
`AUTH_PASSWORD` set so the proxy is not the only gate.

**1. Bind Clio to loopback or the internal network only.** With Compose the
default `127.0.0.1:8473` is already right when the proxy runs on the same
host. If the proxy is another container, drop the `ports:` mapping and share
a Docker network instead:

```yaml
services:
  clio:
    # ports: ["127.0.0.1:8473:8473"]   # removed: only the proxy can reach it
    expose:
      - "8473"
    networks: [web]
  caddy:
    image: caddy:2
    ports: ["80:80", "443:443"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
    networks: [web]
networks:
  web: {}
volumes:
  caddy-data: {}
```

**2. Point the proxy at Clio.** A complete Caddyfile (automatic HTTPS, with
a real hostname that resolves to the machine):

```
clio.example.org {
    encode zstd gzip
    reverse_proxy clio:8473 {
        flush_interval -1          # do not buffer streamed chat answers
    }
}
```

Use `reverse_proxy 127.0.0.1:8473` when Caddy runs on the host rather than
in a container. For nginx the equivalent is `proxy_pass`, with
`proxy_buffering off;` and the usual `X-Forwarded-*` headers.

**3. Tell Clio to trust the proxy's forwarding headers, from the proxy
only.** Rate limiting needs the real client address, not the proxy's, and
uvicorn only honours `X-Forwarded-For` from peers it is told to trust:

```bash
# .env - the proxy's address as Clio sees it
FORWARDED_ALLOW_IPS=172.18.0.0/16      # the Docker network, or the proxy's IP
```

Do not set it to `*` unless the proxy is genuinely the only thing that can
open a connection to Clio: any peer in that list can claim to be any client.
The failed sign-in limit counts by this address too, so without it one
person guessing passwords locks everyone out for a minute.

Also list the public name, so Clio refuses requests that name any other host:

```bash
ALLOWED_HOSTS=clio.example.org
```

**4. Verify the bypass is closed.** From another machine, try the app
directly, not through the proxy:

```bash
curl -sS --max-time 5 http://<host>:8473/health && echo "REACHABLE - fix this"
```

That must fail. Then check `https://clio.example.org/` loads (and prompts for
the password, if you set one).

Any TLS-terminating proxy works the same way. You can also let Clio serve
HTTPS itself with `SSL_CERTFILE` and `SSL_KEYFILE` (`certs/generate-cert.sh`
makes a self-signed pair for testing), which is fine for a single box but
leaves certificate renewal to you.

### D. A team, over a private network

Tailscale, WireGuard, or a corporate VPN. The network is the boundary:
members of the network can reach Clio, nobody else can, and there is no
public address to attack. Bind to the private interface (or publish the port
only on it); add `AUTH_PASSWORD` too if the network is wider than the people
who should use Clio.

With Tailscale the shortest path is `tailscale serve`, which gives you
HTTPS on your tailnet name with a managed certificate and no proxy to run:

```bash
tailscale serve --bg 8473      # https://<machine>.<tailnet>.ts.net
```

Keep Clio on `127.0.0.1` (the default) and let `tailscale serve` proxy to it;
set `FORWARDED_ALLOW_IPS=127.0.0.1`, which is already uvicorn's default.

### E. On-premises appliance, own models

Shape B, C or D plus a model you run: the image is loaded from a file or an
internal registry, `AI_PROVIDER` / `AI_BASE_URL` / `AI_MODEL` point the whole
deployment at your endpoint, and nobody configures a provider in a browser.
Combine with `OFFLINE_MODE=1` when the deployment must not reach the
internet at all. Use `docker-compose.onprem.yml`; the walkthrough is
[ONPREM.md](ONPREM.md), and the disconnected specialisation is
[AIRGAP.md](AIRGAP.md).

If the site already has an identity provider and wants per-person collections,
use it: `IDENTITY_PROVIDER=oidc` against your IdP, or `trusted_header` behind
the proxy that already authenticates ([IDENTITY.md](IDENTITY.md)). Events then
get a real actor, and `MCP_AUDIT_TOOL_CALLS=true` extends that to what agents
read. This is optional and only for organisations that already run sign-in;
Clio does not provide accounts itself.

### F. HPC cluster with Apptainer

Apptainer and Singularity run the published image as your own user, on a
read-only copy of it, so your data lives in a folder you bind in:

```bash
apptainer pull clio.sif docker://ghcr.io/jordanboyce/clio:slim
mkdir -p /path/to/clio-data
apptainer run --cleanenv --env HOST=127.0.0.1 \
  --bind /path/to/clio-data:/app/data clio.sif
```

Then tunnel to the node running it, and open `http://localhost:8473`:

```bash
ssh -J <login-node> -L 8473:127.0.0.1:8473 <compute-node>
```

- **Keep `HOST=127.0.0.1` on a shared node.** The image otherwise listens on
  every interface, and other users of the cluster could reach it. If you need
  it reachable from elsewhere, set `AUTH_PASSWORD` too.
- **A path that is already visible works too.** Instead of the bind, you can
  set `--env DATA_DIR=<path>` to a folder Apptainer already mounts, such as one
  under your home directory.
- **Choose the disk with care.** Clio keeps SQLite databases in WAL mode, which
  SQLite does not support on network filesystems such as NFS or Lustre. Prefer
  a local disk, and test first if your only option is shared storage.
- **Set `--env PORT=<port>`** if another user already holds 8473.
- **Short on home quota?** Point `APPTAINER_CACHEDIR` and `APPTAINER_TMPDIR` at
  scratch before pulling.

Use `:latest` instead of `:slim` for OCR of scanned PDFs and audio
transcription. Both run on the CPU. On a GPU node, pull `:gpu` and add `--nv`
to `apptainer run`; see [Running on a GPU](#running-on-a-gpu).

## MCP clients

`/mcp` is part of the same app, so it sits behind the same door - with one
wrinkle: **MCP clients authenticate with a token, not by signing in.**

- **Personal access tokens (recommended for people).** Settings -> MCP ->
  Personal access tokens lets anyone who can already use the app mint their
  own bearer token
  for Claude Code, Codex, or GitHub Copilot without touching the server's
  `.env`. The tab hands back ready-to-paste config
  for each client with the token already filled in. A token only ever works
  against `/mcp`; it cannot reach the rest of the API or the UI, and it's
  revocable per-token from the same screen. Under
  [private collections](#private-collections) it carries the identity of
  whoever created it, so it sees exactly that person's collections.
  Tokens are **read-only by default**; tick *Allow adding and updating
  sources* when generating one to let the agent use the `write_document`
  tool (save notes, summaries, markdown into a collection). A write still
  needs write permission on the collection, passes the content policy scan,
  is attributed to the token's owner, and lands in the audit trail.
  Two more knobs at mint time: an **expiry** (30 days, 90 days or a year -
  the form defaults to 90 days; an expired token is refused exactly like a
  revoked one) and **Limit this token to specific collections**,
  which makes the ticked collections the *only* ones the agent can see over
  MCP, whatever their sensitivity - the right shape for a client that works
  on one project. Without that limit a token sees everything its owner can,
  plus any restricted collections it was explicitly granted. The table shows
  each token's expiry, last use and call count, so idle or runaway agents are
  easy to spot and revoke.
  `MCP_TOKEN_MAX_DAYS` (default 365, 90 under `CLIO_PROFILE=secure`) is the
  longest lifetime a token may have: a longer one is refused, and a token
  minted with no expiry gets this one. Set it to `0` to allow tokens that
  never expire. Tokens minted before the limit keep working; the table
  marks them *Rotate*, and the server log names each one the first time it
  is used.
- With `AUTH_PASSWORD` alone (no personal token), clients send
  `Authorization: Bearer <password>` and work normally, but anonymously -
  see below.
- **Any other MCP client.** `/mcp` is a standard MCP *streamable HTTP*
  endpoint (stateless, JSON responses, served at `/mcp` with no redirect),
  so anything that speaks the protocol attaches with the URL and a bearer
  header. The Connect tab writes the exact configuration for each of:
  Claude Code, Codex, Pi, Gemini CLI, Cursor, VS Code, Copilot CLI,
  Windsurf, Zed, Cline, Roo Code, Kiro, OpenCode (coding agents and IDEs); Claude
  Desktop, claude.ai, ChatGPT, Grok, Hermes Agent, Goose, AnythingLLM,
  LibreChat, Open WebUI (desktop and chat apps); n8n, LangChain, the Python
  and TypeScript MCP SDKs, the OpenAI Responses API, the Anthropic Messages
  API MCP connector and the xAI API (automation, frameworks and APIs), plus
  a generic entry with the three facts every other client needs. Hosted
  assistants (claude.ai, ChatGPT, Grok) connect from the vendor's servers,
  so the endpoint must be reachable from the internet and they sign in
  with OAuth (the shape above) rather than a pasted token. Clients that
  still only speak the older HTTP+SSE transport use `/mcp/sse` (same
  header, same scoping; the server announces its message endpoint on
  connect) - prefer streamable HTTP whenever the client offers it, since
  SSE sessions live in process memory for the life of the stream. Whatever
  the client, the first call to make is `health_check` (it reports the
  collections, the embedding model and whether reranking is active), then
  `list_collections`.
- **A finished answer in one call.** When the deployment runs a model of
  its own (`AI_PROVIDER`, see shape **E**), the tool list gains
  `ask_documents`: the client sends a question and receives the grounded,
  cited answer the in-app chat would give, with the numbered sources. It is
  the right call for a client whose own model is small or busy, or for an
  automation that just needs the answer; everything else stays
  evidence-first (`deep_search`, `search_collection`), because the
  intelligence belongs to the client's model. It does not exist without a
  deployment model, so a client never plans around it in vain.
- **Sign in from the client (OAuth).** Claude Desktop, claude.ai, ChatGPT
  and Claude Code (`claude mcp login`) can attach with just the endpoint
  URL and a browser sign-in at your identity provider - no token to paste
  or revoke. It needs an authorization server for `/mcp`: an `oidc`
  deployment has one already (set `MCP_PUBLIC_URL`); otherwise name one with
  `MCP_OAUTH_ISSUER` + `MCP_OAUTH_AUDIENCE`. Without one, use personal
  tokens. The token resolves to the same person a browser session would.
  Hosted clients (claude.ai, ChatGPT)
  connect from the vendor's servers, so the endpoint must be reachable from
  the internet for them; clients that run on your machine do not need that.
  Details, per-IdP client registration and the optional required scope:
  [IDENTITY.md](IDENTITY.md#oauth-for-mcp-clients).

Whatever the client, it gets the same full-corpus access as everyone else -
unless [private collections](#private-collections) are on, where a personal
token is an identity that collections can be shared to, and a
password-authenticated client reaches team collections only.

## Private collections

`PRIVATE_COLLECTIONS=true` turns per-person ownership on. It exists because
its predecessor — an `ENABLE_MULTI_USER` flag that filtered only the
collection *list* while search, documents, chat, and every `/mcp` tool acted
on any `collection_id` unchecked — advertised an isolation boundary without
being one. That flag still refuses to start; this mode is the real version of
what it pretended to be.

**It is for organisations that already run sign-in, and requires a verified
identity source.** Clio has no accounts of its own. Ownership enforced against
an identity anyone can forge is worthless, so the app refuses to start with the
flag on and no source it can enforce. Set `IDENTITY_PROVIDER` to one of:

- `oidc` — a bearer JWT from your own identity provider (Keycloak, Entra ID,
  Okta, PingFederate). The answer for shapes **C** and **E** when the site
  already has single sign-on.
- `trusted_header` — an authenticating reverse proxy (mTLS terminator,
  Kerberos front end, site SSO proxy) has already established who the caller
  is and passes it in a header.

Full configuration, and the guards each one needs, in
[IDENTITY.md](IDENTITY.md). For a personal or small-team install leave
`PRIVATE_COLLECTIONS=false`; everyone then shares one corpus behind
`AUTH_PASSWORD`.

What changes when it is on:

- **Every collection has an owner** — the identity that created it. A
  collection is visible only to its owner until shared: the collection list,
  search, chat retrieval (including "search all collections"), document
  serving, and every `/mcp` tool all enforce it. An inaccessible collection
  id answers exactly like a missing one, so ids cannot be probed. Indexing
  jobs follow their collection: job status, the progress stream, the jobs
  list and `/api/reindex/status` show only jobs in collections the caller
  can see, cancelling needs write access, and a deployment-wide re-index is
  visible to admins only.
- **Everything that existed before stays shared.** Collections owned by
  `default` — all pre-existing data, including the default collection — form
  a *team* tier that everyone can see and write. Flipping the flag on changes
  nothing about existing data; new collections are simply private to their
  creators. A team collection has no single owner, so once `ADMIN_EMAILS` is
  set its owner-tier actions (deleting, relabelling, re-indexing, exporting,
  changing how it is built) belong to the admins, and everyone else is a
  contributor who adds and removes sources. With no admin list, everyone
  keeps the owner tier, as before.
- **Groups from your directory.** An owner can also share a collection with a
  group at your identity provider, read or read-write. Everyone in the group
  sees it with nothing to accept, and leaving the group ends the access at
  the next request. `ADMIN_GROUPS` names admins the same way. See
  [IDENTITY.md](IDENTITY.md#groups-admins-and-shared-collections-from-your-directory).
- **Sharing is built in.** An owner creates a share link (read or readwrite,
  optional expiry) from the collection's ⋮ menu, or shares directly with an
  email address; the recipient accepts in the same dialog. Shares are
  revocable, and deletion stays owner-only.
- **Three tiers, not two.** `owner` decides how a collection is *built*:
  re-indexing, chunk size, embedding model, the guide, the sensitivity
  label, publishing and deletion. `readwrite` is a *contributor* — it adds
  and removes sources, and nothing else; re-indexing on an owner's behalf
  would rewrite their index under them, so that authority never leaves the
  owner. `read` consumes: search, chat, MCP. The gate is
  `api/deps.require_collection_access(..., write=True | owner=True)`; a new
  endpoint that reconfigures a collection must pass `owner=True`.
- **Publishing releases a reviewed collection to everyone, read-only.** An
  owner ticks "Share with everyone, read-only" in the collection's edit
  dialog. From then on every person the identity provider admits can search it, ask about it
  and reach it from their AI tools over MCP, while the owner alone keeps
  the ability to add sources or change how it is built. This is the shape
  for material that has been reviewed and released — a handbook, a policy
  set, a reference corpus — where wide reach and a single accountable
  maintainer both matter. Two refusals guard it: a `restricted` sensitivity
  label is a boundary (the same rule that blocks sharing), and a *team*
  collection cannot be published, because it has no single owner to keep
  that authority — publishing it would lock it with nobody able to unlock
  it. An explicit share still wins over publication, so a collaborator with
  a readwrite share keeps it.
- **Anyone who can read a collection can clone it.** `POST
  /api/collections/{id}/clone` copies its sources into a new collection
  owned by the caller, inheriting chunk size, embedding model, guide and
  sensitivity, and starts a background indexing job. The copy is never
  published. This is the answer to "I need this corpus chunked differently":
  take your own copy rather than edit someone else's. The copy counts
  against the caller's storage cap, and the whole transfer is checked
  before any bytes move.
- **MCP clients map to identities.** A personal access token (see
  [MCP clients](#mcp-clients)) carries the identity of whoever generated it —
  no separate name to share collections to. A client authenticating with
  `AUTH_PASSWORD` alone has no identity and sees team collections only, as
  does any password-authenticated browser session.

Two deliberate limits, so the boundary stays honest: password callers cannot
own or accept anything (no identity), and if you need a harder wall than
application-level checks — different compliance regimes, different tenants —
run a second instance. Separate instances remain a stronger boundary than any
in-app flag.

## Content governance

Once several people can add sources, two questions follow: *who put this
here?* and *should it be here at all?* The app answers both with a set of
controls that are on by default and need no configuration, plus three
settings for the deployment's policy. Everything below is domain-neutral —
it applies to any corpus.

**Always on**

- **Attribution.** Every document row records the verified identity that
  added it (`uploaded_by`); the sidebar shows it under private collections.
  Background index jobs capture the identity that started them.
- **Audit trail.** Uploads, index jobs, deletions (documents and whole
  collections), shares (create, accept, revoke), MCP tokens (create, revoke),
  policy decisions, reports, label changes, policy acknowledgements,
  deployment settings and embedding model changes (field names and model ids,
  never values), the team AI key being stored or removed (provider only) and
  every admin action land in an
  append-only `audit_events` table, as do sign-ins (once per caller, method
  and address an hour), failed sign-ins and lockouts. Every row carries the
  source address, the request id (the `X-Request-ID` the caller was answered
  with) and the sign-in method (`password`, `mcp_token`, the identity
  verifier, `app_key`, or `open` where nothing is asked), so a shared-password
  action is at least attributable to an address and a moment. Admin tab →
  *Audit trail* filters it, pages back through it and exports CSV;
  `GET /api/admin/audit` returns `next_before`, the cursor for the next older
  page. `AUDIT_RETENTION_DAYS` (default 365, `0` = forever) is the only knob,
  and it is separate from the search-history sweep.
- **Report.** Anyone who can read a collection can report one of its
  documents (the flag icon in the sidebar). The report is audited and, when
  `RESEND_API_KEY` is set, emailed to `ADMIN_EMAILS`.
- **Hash blocklist.** Admin removal with *Remove & block* records the file's
  sha256; the same bytes are refused at every ingest path in every
  collection afterwards. Hashes can also be added by hand from an
  organisation's own list.
- **Sensitivity labels.** Every collection carries `public`, `internal`
  (default), `confidential` or `restricted`; a document can override it.
  The label travels on every search result, chat citation and MCP result.
  `restricted` is the one label that is a boundary: the collection cannot be
  shared or published, and MCP clients see it only through a personal token
  explicitly scoped to it (MCP tab → token generator). Labelling a shared or
  published collection `restricted` revokes its shares and withdraws the
  publication (both audited); from then on only its owner reaches it.

**The scanner** (`CONTENT_POLICY_ACTION`, default `flag`)

Every page of extracted text — including OCR output, image descriptions,
audio transcripts, the first rows of spreadsheets, and source code for the
secrets pack — is run through local regex rule packs at ingest: child sexual
abuse material *indicators* (solicitation and slang, not mere mention),
attack planning and incitement, weapons and drug trade, explicit content,
credential dumps, and secrets. Nothing leaves the machine. The knob decides
what a finding does: `flag` indexes with a badge, `quarantine` indexes but
hides the document from search, chat and MCP until an admin approves it,
`reject` refuses it, `off` skips the scan. Findings in the two critical
categories are always at least quarantined. Secrets never flag on their own
but make the document default to `confidential`. A quarantined document can
be removed only by an admin (Admin tab, or a delete as an admin); to anyone
else it answers like a missing document, and a bulk delete leaves it in place.

Set `CONTENT_POLICY_LLM_REVIEW=true` to add a second opinion from the chat
LLM on a sample of pages. It can escalate a document; it never clears a
rule-pack finding. It sends content to a provider chat already trusts, and
costs tokens per upload, so it is off by default. Air-gapped deployments can
point it at local Ollama.

**Trust no one** (`TRUST_NO_ONE`, default off; on under `CLIO_PROFILE=secure`)

One switch for the two scans below, in Settings, Features. Off, the people
adding sources are trusted: no source is checked for prompt-injection wording
or personal data, and nothing is masked, whatever `INJECTION_SCAN_ACTION` and
`PII_SCAN_ACTION` say. On, those two decide what each scan does. The content
policy and the blocklist are not part of it and always apply. A deployment
upgraded from a release before this switch scanned by default; set
`TRUST_NO_ONE=true` to keep that.

**Prompt-injection wording** (`INJECTION_SCAN_ACTION`, default `review`, when Trust no one is on)

A separate, local scan looks for text that tries to steer an AI reading the
document (instruction overrides, chat-format tokens, exfiltration). It badges
the source; it never hides or rejects it. `review` also queues a medium or
high verdict for an admin. `warn` keeps the badge and skips the queue — the
right setting when ordinary prose is filling the list. `off` skips the scan.
Low-confidence matches stay on the source and are not a task. Approving a
document (one row, the checked rows, or **Approve all shown**) dismisses the
warning; re-indexing the same file does not put it back.

The scan is tuned from what reviewers decide, and from the Admin tab directly:

- **Feedback.** Approving a document counts one miss against every rule that
  flagged it; removing it counts one hit. A rule dismissed at least five times
  and right less than 20% of the time is *turned down*: scanned one severity
  level lower (so it badges but no longer queues on its own) until an admin
  resets its statistics. The counts are visible under **Scanner tuning**.
- **Mute a rule.** From a document's evidence (*Mute rule*) or the tuning
  table. A muted rule produces nothing, and warnings already stored are
  re-read without it, so the queue empties at once. Reversible.
- **Allow a wording.** *Allow wording* on an excerpt, or type a phrase. A
  match that contains the phrase, or sits inside it, is ignored everywhere
  ("act as a fiduciary", a house boilerplate line). Reversible.
- **Fewer trips to begin with.** Text inside Markdown code fences or
  blockquotes, and text introduced as an example, a definition or training
  material, is read as a quotation of an attack rather than one. Markdown
  `<s>` strikethrough and "New task:" headings no longer count as model tokens
  or instruction overrides.

Every tuning change is audited (`admin.injection_tuning`). Tuning is stored in
the app database (no migration) and applies to every collection.

**Instruction-like passages in results.** A passage that still reads as
instructions to an AI is never hidden — it is evidence — but it is labelled
wherever retrieval hands it out. Search results and chat sources carry
`instruction_text` (`{level, categories, excerpts, note}`), the Find and Ask
tabs show it as a quoted passage with a badge, chat and search synthesis put
it in a fenced `<<<DOCUMENT-TEXT>>>` block headed *INSTRUCTION-LIKE TEXT* with
a system-prompt rule saying it is quoted content, and MCP results
(`search_collection`, `find_in_documents`, `get_document_context`, `ask`)
carry the same field beside the excerpt, with the rule in the server
instructions. The label follows the same tuning as the ingest scan.

**Personal data** (`PII_SCAN_ACTION`, default `label`, when Trust no one is on)

A local scan for personal data: Microsoft Presidio when it is installed
(`pip install -r requirements-pii.txt` and a spaCy English model; in Docker,
`--build-arg WITH_PII=1`), otherwise a built-in set of patterns (email
addresses, phone numbers, Luhn-valid card numbers, IBANs, US SSNs, IP
addresses). Presidio adds names, addresses, passports, driver licences, bank
numbers and context-aware scoring; `PII_ENTITIES` chooses the entity types
(blank = a default set without `PERSON` and `LOCATION`, which are noisy). The
Admin tab's Policy card says which engine is answering.

A page counts as personal data when it holds at least `PII_FLAG_THRESHOLD`
entities (default 10): a signature block is not a customer export. Only
counts and masked previews (`j*******@a****com`) are ever stored. A dense page
is the `pii` category of the content scan, and `PII_SCAN_ACTION` decides what
it does regardless of `CONTENT_POLICY_ACTION`: `label` records it and
defaults the document's sensitivity to `confidential` without queueing it;
`flag` also queues it for review ("Flagged by the content scan: personal data
(18 items)"); `quarantine` hides it until an admin approves; `off` skips the
scan. Code files are not scanned for personal data.

`PII_REDACT_OUTPUTS=true` masks personal data in everything retrieval hands
out — search results, chat context and sources, MCP excerpts, chunk views —
replacing each item with its type (`<EMAIL_ADDRESS>`). The stored file is
untouched, so downloading the original still shows the data; the switch is
for deployments where agents and people should see the document but not the
people in it. All of this is editable live in Admin tab → *Policy*.

Be honest about coverage. This detects **text signals**. It cannot detect
abuse imagery (that needs licensed hash databases that are not available
for self-hosting) and it misses anything phrased to evade keywords. It is a
tripwire; attribution, the audit trail and fast admin takedown are the
controls. And "criminal" is contextual — a security team indexing threat
intelligence is legitimate — which is why the default flags and reviews
rather than blocks.

**Acceptable-use acknowledgement** (`AUP_REQUIRED`, default `false`)

With it on, every identity must accept the policy (once per `AUP_VERSION`)
before adding sources; the app blocks the ingest endpoints until they do
and shows the policy as a takeover. Bump the version to re-prompt everyone;
set `AUP_TEXT` (markdown) to replace the built-in policy. Acceptance is
recorded per identity, so this only takes effect under
`PRIVATE_COLLECTIONS`. All three settings are editable live in Admin tab →
*Policy*.

**Admin actions** (Admin tab → *Content review*)

Approve a held or flagged document, remove it with or without blocking its
hash, act on user reports, and suspend an identity. A suspended identity is
refused (403, `account_suspended`) on every request, however it signs in
(identity provider, proxy header or MCP token), and every MCP token it holds
is revoked. **Reinstate** in the same panel lets it back in; its old tokens
stay revoked. Suspension leaves the person's documents in place; removal is a
separate, reviewable decision. Password and open deployments have no
identity to suspend.

**People** (Admin tab → *People*) lists everyone who has signed in, owns a
collection or holds an agent token, with when they were last seen and what
they hold. **Offboard** suspends a leaver, revokes their tokens and gives
their private collections to the person you name, which is the only way a
private collection changes owner: see
[When someone leaves](IDENTITY.md#when-someone-leaves).

Decisions can be made in bulk: check rows (or *Select all shown* under the
current filter) and **Approve selected**, **Remove & block selected** or
**Remove selected** act on all of them in one call
(`POST /api/admin/review/resolve`, `POST /api/admin/review/remove`, at most
500 items each, every document audited individually). *Approve all shown*
stays for the whole filtered view. Removing counts as confirming any open
prompt-injection warning on the document; approving counts as dismissing it.

## Old versions and duplicate text

Policy sets accumulate v2 next to v3, and the same paragraph in several files.
Clio handles both at search time and never hides anything.

**Replaced by.** A collection owner marks a document as replaced by another one
in the same collection (Sources → the *Replaced by…* button on a row, or
`POST /documents/{id}/supersede` with `{"replaced_by": "<document_id>", "note": "…"}`;
`DELETE` on the same path clears it; `clio_cli.py supersede mark|clear`). Search
then ranks the older document `SUPERSEDED_PENALTY` (default `0.15`, on the same
0–1 scale as the reranker probability) below an equally relevant current
passage, and never above the replacement's best passage in the same results,
however much better the old wording matched the question. It still appears
when it is the only match, and every result from it carries
`superseded_by: {document_id, filename}`. Chat, deep search and MCP tell the
model to prefer the current version and to say so when it cites the older one.
For "what did v2 say" questions a search passes `filters.include_superseded: true`
(MCP/chat tool argument, `/search` body, `clio_cli.py search --include-superseded`):
the penalty is skipped and the label stays.

Rules: both documents must be in the collection, a document cannot replace itself
or close a loop, and a quarantined document cannot be named as the replacement
(its name would show in results). Deleting the replacement clears the mark on the
older document. Re-indexing the older document, or a full or per-extension
reindex, keeps the mark. Each change is in the audit log
(`document.supersede`, `document.supersede_cleared`) and drops cached chat answers.
The column is added by an automatic migration (schema 3.8); older databases open
unchanged.

**Suggestions.** `GET /documents/supersede-suggestions?collection_id=…` (read
access) lists likely pairs: file names that differ by a version, year or
revision token (`v2`/`v3`, `2025`/`2026`, `rev B`), `(1)` / `- Copy` duplicates,
and different files with identical opening text. Nothing is applied; owners accept
or dismiss each one in the Sources panel (dismissals are remembered in that
browser only).

**Duplicate text.** After ranking, a result whose text is the same as a
higher-ranked one after normalising case, whitespace and punctuation, or whose
word-3-gram Jaccard similarity is at least `DUPLICATE_SIMILARITY_THRESHOLD`
(default `0.95`), is folded into it. The surviving result carries
`duplicates: [{document_id, filename, page}]` (at most 5) and `duplicate_count`, so
a citation can say "also in …". Passages that differ in a number, or in a word like
*may*/*must*/*not*, are never merged. `top_k` is refilled from the next-ranked
candidates. A document the user selected as a source always keeps its own result.
Turn it off with `COLLAPSE_DUPLICATES=false`. The one cost: when copies were
found and the reranker is off, that search runs a second, wider retrieval.

## Capacity & scaling

Clio is **one process by design**: the FAISS indexes, background-job
registry, and SSE progress queues all live in the process's memory, so
`uvicorn --workers N` or multiple replicas would silently diverge. Scale
**vertically** (more CPU/RAM on one host), and run a **second independent
instance** when you need a harder wall — different tenants, different
compliance regimes. `DB_BACKEND=postgresql` moves only the app metadata
database; vectors and per-collection stores stay on local disk, so it is
neither HA nor a path to replicas.

The comfortable envelope is a team appliance: **roughly 10–50 people** on
an always-on host, plus the agents they connect — an agent turn fans out
several MCP calls at once, so plan for calls, not seats. Two shared
chokepoints define it — the worker-thread pool (`WORKER_THREADS`, 64 by
default: every MCP tool call, chat turn and upload runs in one; a chat turn
holds its slot for the whole agent loop, up to ~11 provider round-trips) and
the CPU-bound work every query passes through (one embedding lock, at most
`SCAN_MAX_CONCURRENT` scans of a large collection, and
at most `RERANK_MAX_CONCURRENT` cross-encoder passes). The event loop itself
only accepts connections and relays results, so a slow query never freezes
the UI or other clients. There is no seat limit; the host is the limit.

`scripts/mcp_load.py` is the way to find that limit for your host and
corpus: it opens N MCP sessions, fires a realistic mix of tool calls for a
fixed time, and reports per-tool latency percentiles plus the latency of a
`/health` probe that runs alongside (the event loop's responsiveness, which
is what every *other* client feels). Run it against a staging copy before
handing out the URL, and again after changing `WORKER_THREADS` or the
reranker settings:

```bash
python scripts/mcp_load.py --url https://clio.example.org/mcp --token <personal token> --sessions 32 --duration 60
```

What protects the deployment when many people share it:

| Knob | Default | What it does |
|---|---|---|
| `RATE_LIMIT_CHAT_PER_MINUTE` | 6 | Per-identity chat requests/min |
| `RATE_LIMIT_SEARCH_PER_MINUTE` | 60 | Per-identity calls to `/search`/min |
| `RATE_LIMIT_DOCUMENTS_PER_MINUTE` | 600 | Per-identity calls under `/documents`/min: uploads, listings, page previews, job polling |
| `RATE_LIMIT_DEFAULT_PER_MINUTE` | 120 | Everything else under `/api` |
| `RATE_LIMIT_MCP_PER_MINUTE` | 0 | `/mcp` agent calls, keyed per personal token; 0 = unlimited |
| `DEEP_SEARCH_MAX_CONCURRENT` | 3 | Parallel `deep_search` and `ask_documents` calls; extra callers queue (`RESEARCH_MAX_CONCURRENT` before R9, still read) |
| `DEEP_SEARCH_QUEUE_TIMEOUT_SECONDS` | 60 | How long a queued deep search waits before a retryable "busy" error (`RESEARCH_QUEUE_TIMEOUT_SECONDS` before R9, still read) |
| `WORKER_THREADS` | 64 | Worker threads shared by every MCP tool call, chat turn, upload and document read; callers queue beyond it |
| `SCAN_MAX_CONCURRENT` | half the CPUs | Vector scans of large collections (50,000 chunks or more) running at once across all collections; extra searches wait in arrival order and smaller collections skip the line. `0` = unbounded. The default cannot see a container CPU quota such as `docker --cpus`, so set it by hand there |
| `RERANK_MAX_CONCURRENT` | 2 | Cross-encoder reranking passes in flight at once (each uses every core); `0` = unbounded |
| `RERANK_QUEUE_TIMEOUT_SECONDS` | 1 | A search that waits longer than this for a reranking slot answers in retrieval order and says so (`retrieval.reranked: false`) |
| `CHAT_DAILY_TOKEN_BUDGET` | 0 (off) | Provider tokens one identity may spend on chat per UTC day. Cached answers stay free once capped. |
| `MAX_CONCURRENT_INDEX_JOBS` | 2 | Indexing jobs across all collections |
| `INDEX_IDLE_UNLOAD_SECONDS` | 1800 | Release a collection's vectors from memory after this long without a search or write; the next use reads them back (about a second per 400,000 chunks). `0` keeps every opened collection in memory until restart |
| `POSTGRES_POOL_MAX` | 20 | With `DB_BACKEND=postgresql`, the most database connections this process opens. Keep it below the server's `max_connections` |
| `POSTGRES_POOL_TIMEOUT_SECONDS` | 10 | How long a call waits for a free database connection before a **503** with `Retry-After` |
| `COLLECTION_STORAGE_LIMIT_BYTES` | 5 GiB | Most a single collection may hold, as the sum of its source files. Every ingest path (upload, staged upload, local/repo index jobs, `write_document` over MCP) refuses a file that would cross it with a **413** carrying the numbers; the Sources panel and the collections overview show usage. `0` = unlimited. |
| `MAX_UPLOAD_FILE_MB` | 512 | One uploaded file. A document upload request declared larger is answered **413** before its body is read (so a multi-file request must fit too), and each file is checked again before it is staged. `0` = unlimited |
| `ARCHIVE_MAX_UNCOMPRESSED_MB`, `ARCHIVE_MAX_MEMBERS`, `ARCHIVE_MAX_COMPRESSION_RATIO`, `ARCHIVE_MAX_XML_ELEMENTS` | 200, 10000, 100, 5000000 | Checked before a DOCX, PPTX, XLSX, ODF or EPUB file is parsed: what it unpacks to, its number of parts, how far any part over 1 MB is compressed, and its XML elements (not for spreadsheets, which are streamed). A file over one fails on its own with a message naming the limit. Decks with large embedded videos may need the size raised. `0` turns one off |
| `BUNDLE_MAX_MEMBERS`, `BUNDLE_MAX_UNCOMPRESSED_MB`, `BUNDLE_MAX_MANIFEST_MB` | 100000, 51200, 64 | Checked before a collection bundle's import preview or import reads it: its number of entries (from the zip's end record, before the directory is parsed), what it unpacks to in total, and the size of `manifest.json`, the one entry read into memory. `ARCHIVE_MAX_COMPRESSION_RATIO` applies to every entry over 1 MB too. A bundle over a limit is refused with a **400** naming it, and nothing is kept. A bundle carrying a very repetitive text original over 1 MB may need the ratio raised. `0` turns one off |
| `EXTRACT_ISOLATION`, `EXTRACT_TIMEOUT_SECONDS`, `EXTRACT_MEMORY_LIMIT_MB` | true, 300, 2048 | Office, ODF, EPUB and PDF text are parsed in a helper process; a file that takes longer, needs more address space than the limit beyond the helper's own (Linux), or crashes the parser fails on its own and indexing carries on. Figure extraction runs in the same helpers under the same limits; a file whose pictures fail keeps its text. Up to `BULK_EXTRACT_WORKERS` helpers run, each exits after five idle minutes. `false` parses inside the server process, and runs OCR and transcription there too |
| `OCR_TIMEOUT_SECONDS`, `OCR_MEMORY_LIMIT_MB` | 1800, 4096 | Local OCR (Docling, Tesseract) runs in an OCR helper with these limits; a scan over one fails on its own with a **422** naming it. Vision OCR, a call to a model endpoint, runs in the server |
| `TRANSCRIBE_TIMEOUT_SECONDS`, `TRANSCRIBE_MEMORY_LIMIT_MB` | 7200, 4096 | Whisper transcription runs in an audio helper that keeps its model loaded between recordings; a recording over a limit fails on its own with a **422**. A recording longer than fifteen minutes is handed to Whisper in pieces of about ten, cut where it is quietest, because Whisper's first pass takes memory in proportion to what it is given: an hour handed over whole needed 4.3 GB and was refused at this default, and in pieces it peaks at about 1.8 GB. A two-hour recording indexes at the defaults. With `ENABLE_SCREEN_TEXT`, the pass that finds what a video shows on screen runs in the same helper under the same limits; if that pass runs out of time the recording is still indexed from its speech. On a CPU, transcribing takes roughly as long as the recording, so raise the timeout for recordings over two hours |
| `SEARCH_HISTORY_RETENTION_DAYS` | 30 | Search log (stores result snippets) |
| `USAGE_RETENTION_DAYS` | 180 | Per-turn chat usage rows |

Jobs across a restart. An index job (upload, folder, repository or link) keeps on its row what it needs to run again. One still waiting for its turn when the server stopped is queued again at start; one that was running is listed as interrupted with **Run again**, which starts a new job for the files that are still there and not yet indexed (`POST /documents/upload/{job_id}/rerun`). Browser uploads staged for either are kept for a day for that. A running job that reports no progress for `JOB_STALL_TIMEOUT_SECONDS` (default 3600, 0 = never) is stopped the same way, so its collection's queue moves on. Reports being generated are marked failed at start: they need the model key the browser sent, which is never stored, so generate them again.

Identity for the limits is the verified identity when there is one, else the
client IP — which behind a reverse proxy is the address uvicorn reports, so
set `FORWARDED_ALLOW_IPS` to the proxy (see shape **C**). Failed sign-ins
are counted the same way, so without it one person guessing a password
locks out everyone behind the proxy. The readiness report
(`/api/system/readiness`) warns when every request so far (at least 50) has
come from one private address on a server reachable from the network, and
names the `FORWARDED_ALLOW_IPS` value to set. A
**429 response** means "you, specifically, are over a limit — wait the
`Retry-After` seconds," not that the server is down; the UI says so. With
`ADMIN_EMAILS` or `ADMIN_GROUPS` set, the Admin tab shows per-person spend,
live process stats, and the rate-limit counters; the same data is at
`/api/admin/usage` and `/api/admin/stats`. It also lists every personal MCP
token on the deployment, with who holds it, what it reaches and when it was
last used, and revokes any of them (`GET` and `DELETE
/api/admin/mcp-tokens`); and what each collection holds, largest first,
against the per-collection cap and the free space on the data volume
(`GET /api/admin/storage`). *People* shows what each person owns in total
(`GET /api/admin/people`).

### Parallel searches of one collection

Searches of the same collection run at the same time. Anything that changes its
index runs alone, because FAISS crashes the process if a write overlaps a search:
adds, deletes, saves and the swap in a document re-index. A waiting write holds
back new searches, so constant searching cannot keep it out, and it waits only for
the searches already running.

Measured on one host with a 6-core, 12-thread i7-8750H and 32 GiB of RAM, using
random 384-dimension vectors, top 10, for 15 seconds per run. The old and new code
took turns. Linux is a container under Docker Desktop on that same host.

| Vectors | Platform | 8 callers before | 8 callers after | Gain | Median time per search, before → after |
|---|---|---|---|---|---|
| 100,000 | Windows | 74 /s | 326 /s | 4.4× | 105 → 24 ms |
| 500,000 | Windows | 16 /s | 63 /s | 3.9× | 491 → 121 ms |
| 1,000,000 | Windows | 8.5 /s | 31 /s | 3.6× | 942 → 251 ms |
| 100,000 | Linux | 93 /s | 307 /s | 3.3× | 83 → 25 ms |
| 500,000 | Linux | 23 /s | 54 /s | 2.3× | 342 → 142 ms |
| 1,000,000 | Linux | 11.5 /s | 19.5 /s | 1.7× | 689 → 425 ms |

**These numbers cover only the vector scan.** A real search also passes through
the embedding lock and the reranker slots described above, which this change does
not touch, so end-to-end gains will be smaller. Use `scripts/mcp_load.py` to measure
your own host.

What else the same runs showed, at 1,000,000 vectors on Windows unless stated:

- **Eight callers do not make eight times the throughput.** Each search takes
  longer as more run at once, at 96 ms alone and about 250 ms with eight. The
  smaller gain in the Linux container is explained under
  [Why Linux gains less than Windows](#why-linux-gains-less-than-windows).
- **More searches than that lowers throughput.** With no limit on scans it peaked at
  8 callers (32 /s) and fell to 20 /s at 12 and at 16, still above the old lock.
  `SCAN_MAX_CONCURRENT` now holds it near the peak, as described below.
- **OpenMP has to stay capped.** A single-query search gains nothing from OpenMP
  threads: one caller takes the same time either way, but uncapped it keeps about
  11 cores busy instead of 1.3. Each searching thread also gets its own team, 136 OS
  threads at eight callers against 37, and with the new lock but no cap eight
  callers reached only 10 /s. Clio caps it on each search thread, because on Linux
  a cap set at startup does not reach threads started later. The cap does not
  depend on `OMP_NUM_THREADS`.
- **Writes wait less.** With eight callers searching, the median wait for the lock
  fell from 851 ms to 165 ms, and the longest from 958 ms to 267 ms.
- **Filtered searches gain the same way.** With a filter allowing a tenth of the
  collection, eight callers went from 15.5 /s to 67 /s.
- **Searches still wait for writes.** A save of a 1.44 GiB index holds the lock for
  about 1.5 seconds, and removing 1,000 ids for about 0.4 seconds.

### Taking turns on large scans

`SCAN_MAX_CONCURRENT` caps how many scans of large collections run at once, across
all collections. It defaults to half the CPUs the process may use. Further searches
wait in arrival order. Collections under 50,000 chunks skip the line, and `0` turns
the limit off.

A search takes its turn before it asks for the collection's lock, so a queue of
searches never holds back a write. If a write is under way on its collection, the
search gives up its turn so other collections can use it, then returns to the same
place in line.

**Why it exists:** it protects everyone else on the host when a large collection is
busy. It does not make large searches much faster when Clio embeds queries locally,
because embedding and scanning compete for the same cores. Without the limit, surplus
scans take CPU from the embedding model while it holds the embedding lock, so every
search waits there, whichever collection it is for. At 1,000,000 vectors and 64
callers, the median wait for that lock fell from 2178 to 8 ms on Linux and from 426
to 6 ms on Windows.

The table shows the shipped code with real local embedding. Callers search a
1,000,000-vector collection as fast as they can, while 4 other callers search a
1,000-vector collection, each pausing about 0.25 s between searches. Where a writer
is shown, it takes the large collection's lock once a second. Each cell is the median
of 3 runs of 20 seconds, as off → on, with the limit at 6.

| Platform | Callers | Writer | Large searches /s | Small search p50 | Small search p99 | Writer's median wait |
|---|---|---|---|---|---|---|
| Linux | 16 | no | 18.5 → 17.4 | 91 → 12 ms | 232 → 42 ms | |
| Linux | 16 | yes | 18.7 → 19.1 | 55 → 12 ms | 247 → 53 ms | 430 → 206 ms |
| Linux | 64 | no | 19.1 → 17.3 | 2300 → 12 ms | 2487 → 42 ms | |
| Linux | 64 | yes | 18.6 → 19.2 | 1801 → 11 ms | 2038 → 53 ms | 1104 → 233 ms |
| Windows | 16 | no | 18.8 → 18.7 | 30 → 6 ms | 177 → 19 ms | |
| Windows | 16 | yes | 19.5 → 23.9 | 19 → 6 ms | 161 → 30 ms | 523 → 164 ms |
| Windows | 64 | no | 19.9 → 18.2 | 638 → 6 ms | 1529 → 32 ms | |
| Windows | 64 | yes | 19.7 → 24.4 | 173 → 6 ms | 1431 → 28 ms | 1836 → 182 ms |

What the limit costs:

- **Large searches slow slightly when nothing is writing:** up to 9% in the table,
  and 13% in an earlier run of the same test.
- **A mid-sized collection now shares the line with the large one.** With a
  1,000,000-vector collection saving every 5 seconds and 16 callers on each
  collection, a 100,000-vector neighbour's median nearly halved but its tail grew,
  because it waits behind slower scans. It also completed fewer searches.

  | Platform | 100,000-vector neighbour /s | Its p50 | Its p99 | Searches of the saving collection /s |
  |---|---|---|---|---|
  | Linux | 135 → 93 | 113 → 64 ms | 241 → 784 ms | 6.9 → 14.8 |
  | Windows | 152 → 109 | 93 → 52 ms | 215 → 710 ms | 7.6 → 17.1 |

**Scans alone.** This table leaves out embedding, so it is an upper bound for what a
hosted embedding provider or Ollama could see; neither was measured. It shows
searches per second, with p99 in brackets, using the limit at 6 in a benchmark
wrapper that queues the same way, over 2 or 3 runs per cell. The exception is
Windows at 100,000 vectors with 8 callers and no limit, which has one clean run.

| Vectors | Callers | Windows, no limit | Windows, limit | Linux, no limit | Linux, limit |
|---|---|---|---|---|---|
| 100,000 | 8 | 354 (35 ms) | 331 (39 ms) | 336 (41 ms) | 308 (45 ms) |
| 100,000 | 16 | 233 (109 ms) | 330 (68 ms) | 211 (133 ms) | 289 (83 ms) |
| 100,000 | 32 | 220 (221 ms) | 328 (144 ms) | 209 (250 ms) | 329 (162 ms) |
| 100,000 | 64 | 236 (495 ms) | 330 (339 ms) | 213 (384 ms) | 306 (296 ms) |
| 1,000,000 | 8 | 30.6 (460 ms) | 32.5 (401 ms) | 22.4 (455 ms) | 24.2 (551 ms) |
| 1,000,000 | 16 | 21.1 (1045 ms) | 30.2 (1158 ms) | 19.4 (1195 ms) | 21.7 (935 ms) |
| 1,000,000 | 32 | 21.1 (1806 ms) | 32.6 (1274 ms) | 19.2 (2143 ms) | 20.6 (1773 ms) |
| 1,000,000 | 64 | 20.4 (3527 ms) | 32.3 (2221 ms) | 19.8 (4155 ms) | 20.8 (3449 ms) |

Validating the shipped code at 16 and 64 callers gave similar results, for example
20.5 → 30.4 /s on Windows and 19.8 → 22.0 /s on Linux at 1,000,000 vectors and 64
callers. On scans alone, a limit of 8 beat 6 by up to 19% on Windows and 9% on Linux.
A limit of 4 was slower than 6, except at 1,000,000 vectors on Linux, where they were
about equal. The default stays at 6 on this host, because only 6 was tested with real
embedding, where scans compete with the model for the same cores.

With real embedding and no other collection in use, measured with the wrapper,
throughput barely moved: at 1,000,000 vectors and 64 callers, Linux went
19.2 → 18.8 /s and Windows 19.7 → 18.1 /s. The p99 improved from 3881 to 3632 ms on
Linux and from 4141 to 3816 ms on Windows.

**Why it is process-wide.** With two 1,000,000-vector collections and 64 callers, a
limit per collection left 12 cores scanning and totals no better than no limit
(Windows 20.7 /s, against 20.8 /s). One limit across both reached 25.8 /s on 6 cores.
On Linux the totals were 20.1 /s with one limit, 19.4 /s per collection and 19.7 /s
with none.

**Why small collections skip the line.** Queueing a 1,000-vector search behind
1,000,000-vector scans took its median from under 1 ms to between 0.4 and 3 seconds,
on scans alone. Their own scans also gain little or lose from a limit, as this table
of searches per second with no limit → limit 6 shows. 50,000 is about where it stops
costing throughput.

| Vectors | Windows, 16 callers | Windows, 64 callers | Linux, 16 callers | Linux, 64 callers |
|---|---|---|---|---|
| 10,000 | 4399 → 3175 | 4369 → 3241 | 3194 → 2397 | 3294 → 2361 |
| 30,000 | 1143 → 1095 | 1159 → 1073 | 924 → 967 | 1068 → 937 |
| 50,000 | 551 → 651 | 559 → 643 | 468 → 567 | 599 → 569 |

**Method and limits.** All of this comes from the one host described above, a
thermally limited laptop CPU, so treat the shape as more reliable than the figures.
Runs took turns in shuffled order. Any run where other work on the host used more
than 2.5 cores was dropped and rerun. A filtered search of a large collection also
takes a slot. The default cannot see a container CPU quota such as `docker --cpus`,
so set `SCAN_MAX_CONCURRENT` by hand there, to about half the quota.

### Why Linux gains less than Windows

The 1.7× and 3.6× gains at 1,000,000 vectors in the first table differ by a factor of
2.1. Most of that is explained, by two things. The evidence for the second is
consistent with its cause but does not prove it, and this is one host.

- **The "before" figure, about 1.35× of the gap** (11.5 against 8.5 /s). The old code
  left OpenMP uncapped, which slowed Windows and sped up Linux: a rerun gave 9 and
  13 /s at 8 callers taking turns. With OpenMP capped, the same serial test gives
  about 11 /s on both.
- **The "after" figure, about 1.6×** (31 against 19.5 /s). This is not raw memory
  bandwidth: six callers
  with separate copies of the index reach 20.1 /s on Windows and 18.7 /s on Linux, only
  7% apart. Sharing one index adds a large gain from the shared cache, which Windows
  keeps steadily (28–32 /s at 6 callers) and Linux only sometimes (20–27 /s).

  The likely reason is that the Windows FAISS build runs without AVX2 and the Linux
  build runs with it. Turning AVX2 off at runtime on Linux raised 1,000,000 vectors
  at 8 callers from 21 to 29 /s, and the clock across the host from 2.27 to 2.61 GHz.
  When memory is the bottleneck, AVX2 appears to keep its clock penalty and lose its
  compute advantage.

A remaining gap of about 1.2× is unexplained: Windows reached 34–37 /s at 8 callers
and Linux without AVX2 about 29 /s. Some of that may be the 7% above. Huge pages,
staggered starts, pinning threads to physical cores and differences between process
launches were tested and did not account for it.

Clio does not turn AVX2 off on Linux: for one caller that costs 18% at 1,000,000
vectors and 40% at 3,000 vectors.

### Monitoring

`METRICS_ENABLED=true` serves Prometheus metrics at `GET /metrics`. It sits
behind the app's normal authentication; `METRICS_TOKEN` adds a bearer token that
opens `/metrics` and nothing else, so a scraper does not need a real credential:

```yaml
scrape_configs:
  - job_name: clio
    authorization: { credentials: <METRICS_TOKEN> }
    static_configs: [{ targets: ["clio.example.org:8473"] }]
```

For load balancers and orchestrators, `/livez` and `/readyz` need no credential
and never open a collection; see [ENTERPRISE.md](ENTERPRISE.md#health-probes).
`LOG_FORMAT=json` writes one JSON object per log line for a log shipper;
`LOG_LEVEL` (default `INFO`) sets the least severe line the app writes. Every
line logged while a request is handled carries its id (`request_id` in JSON,
` rid=...` at the end of a text line), the same id the caller got back as
`X-Request-ID`.

Numeric settings are checked at start: a value outside the range that works
(a zero `WORKER_THREADS`, a `CHUNK_OVERLAP` as large as `CHUNK_SIZE`) stops the
server with a line naming each setting and its range, instead of failing at
first use. The ranges are `SETTING_RANGES` in `config.py`; a save in Settings is
checked against the same table.

About sixty settings can also be changed in the app (Settings, Admin). A value
saved there is kept in the app database and applied over the environment at
every start, which is how a container recreated without its env file keeps its
choices. When it differs from what the environment sets, the start log says so
for each one ("CHUNK_SIZE is 900 in the environment, but 1200, saved in
Settings, is in force"), and Settings → System → *Set by environment* lists
every setting the environment set, marking the ones Settings overrides
(admins only; credentials show only as set). A saved number outside its range
is ignored at start, with a warning naming it.

Metrics carry no identities, queries or document names, and routes are labelled
by template (`/api/collections/{collection_id}/stats`), never by the raw path.
The ones that tell you a deployment is reaching its limit:

| Metric | What to watch for |
|---|---|
| `clio_worker_threads_busy`, `clio_worker_threads_queued` | Busy near `clio_worker_threads`, or anything queued: every kind of call is waiting. Usually the first limit you reach |
| `clio_http_request_duration_seconds` | Rising latency per route. For a streamed chat answer this is the time to the first byte |
| `clio_rerank_shed_total` | Rising: searches are answering in retrieval order because reranking cannot keep up |
| `clio_index_memory_bytes`, `clio_index_reloads_total` | Vector memory against the host's RAM. Reloads climbing quickly mean `INDEX_IDLE_UNLOAD_SECONDS` is too short for how the collections are used |
| `clio_index_jobs_queued` | Indexing is falling behind what people submit |
| `clio_db_pool_in_use`, `clio_db_pool_waits_total`, `clio_db_pool_timeouts_total` | Postgres only. Timeouts are 503s people saw: raise `POSTGRES_POOL_MAX` |
| `clio_rate_limit_rejected_total` | People hitting their limits, by class |
| `clio_api_app_requests_total` | Traffic from each [registered app](APP_API.md), by app name and status class. The one label that names a caller: an app is a system an admin registered, not a person |
| `clio_data_dir_free_bytes`, `clio_data_dir_min_free_bytes` | Free space where the data directory lives. Below the second (`MIN_FREE_DISK_MB`, 500 by default) ingest is refused with 507 and `/readyz` says `disk` |
| `clio_auth_failures_total`, `clio_auth_lockouts_total` | Refused credentials, and addresses cut off for too many of them. Lockouts behind a proxy usually mean `FORWARDED_ALLOW_IPS` is unset |
| `clio_jobs_failed_total` | Background jobs that failed, by kind: `index`, `report`, `library` |
| `clio_provider_errors_total` | Model calls that raised, by provider: an endpoint that is down or refusing |

Numbers belong to one process and reset when it restarts, which is what
Prometheus counters expect.

## Running on a GPU

Three models run inside Clio: the embedding model (every source indexed,
every search), the reranker (every search) and Whisper (recordings). On an
NVIDIA GPU they run several times faster. Measured on a laptop GTX 1060
(Max-Q) against its own six-core i7, with the default models:

| | CPU | GPU |
|---|---|---|
| Embedding 2,048 passages | 38 a second | 322 a second (8.5×) |
| Reranking 30 results | 296 ms | 50 ms (6×) |
| Transcribing 68 s of speech (Whisper base, load included) | 24 s | 12 s |

A data-centre GPU gains more. The chat model is not one of the three:
Ollama, vLLM or whatever serves it uses its own GPU.

**Docker.** The standard `amd64` images (`:latest`, `:slim`, `:bge`, `:bge-slim`,
plus the `:gpu` / `:bge-gpu` alias tags) all include CUDA 12 GPU support out of
the box (`GPU=auto` by default, with automatic CPU fallback whenever no GPU is
attached). Pass `--build-arg GPU=0` if you want a smaller CPU-only build.

To let the container use your host NVIDIA GPU, pass `--gpus all`:

```bash
docker run -d --name clio --gpus all -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 -v clio-data:/app/data ghcr.io/jordanboyce/clio:latest
```

With compose, layer `docker-compose.gpu.yml` over `docker-compose.yml` to reserve
the host GPU(s) for the standard image:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

The host needs the NVIDIA driver, 525 or newer, and the NVIDIA Container
Toolkit; Docker Desktop on Windows has it with the WSL 2 backend.
`docker run --rm --gpus all ubuntu nvidia-smi` shows whether a container can
see the GPU. Apptainer: `apptainer pull clio.sif docker://ghcr.io/jordanboyce/clio:latest`,
then add `--nv` to `apptainer run`. Built-in local LLMs (`Settings -> Local Models`,
powered by `llama.cpp`) also detect the GPU and pick models and quantizations
that fit your VRAM automatically.

The image is CUDA 12, not 13, on purpose: CUDA 13 needs a 2025 driver (580+)
and drops GPUs older than 2018, and a cluster's driver is rarely that new.
PyTorch in it is the `cu128` build, with kernels for Turing (2018) to
Blackwell; for a V100 or a Pascal card (GTX 10xx, P100) build with
`--build-arg TORCH_CUDA=cu126`. On a card a PyTorch build has no kernels for,
only sentence-transformers models stay on the CPU; onnxruntime and Whisper
still use the GPU.

**Native install.** Replace the CPU build of onnxruntime with the GPU build;
[requirements-gpu.txt](../requirements-gpu.txt) has the commands, including
onnxruntime-directml for any DirectX 12 GPU on Windows (NVIDIA, AMD or Intel;
it picks the discrete GPU over an integrated one, and Whisper stays on the
CPU).

**Choosing.** `COMPUTE_DEVICE` decides for all three models: `auto` (the
default) uses a GPU when the installed runtime can drive one, `cpu` never does,
`cuda` and `directml` name one. Nothing about the vectors changes, so switching
never re-indexes. `WHISPER_DEVICE` and `WHISPER_COMPUTE_TYPE` default to `auto`:
the GPU with the best precision it supports (float16 from Volta on, int8 on
older cards), and int8 on the CPU as before. `CUDA_VISIBLE_DEVICES=1` puts Clio
on the second GPU, as for any CUDA program.

**Checking.** A GPU problem never stops Clio: a model that cannot load on the
GPU loads on the CPU, and a recording whose transcription fails on the GPU is
done again on the CPU. So check what happened:

- the readiness report (About, Check this deployment; or
  `GET /api/system/readiness`, or `python scripts/preflight.py`) has a GPU
  check. It warns when a GPU is present but the install cannot use it (the
  default image on a GPU host), when a model asked for the GPU and landed on
  the CPU (a missing CUDA library), and when the `:gpu` image was started
  without `--gpus`;
- `/health` gives the embedding model's `device`, and the MCP `health_check`
  tool a `compute` block;
- `docker exec clio python scripts/gpu_check.py` loads each model, times it
  and prints where it runs; `--require-gpu` exits 1 unless all of them are on
  a GPU.

Whisper on the GPU starts the GPU and loads its model in the helper process
before the helper's address-space cap (`TRANSCRIBE_MEMORY_LIMIT_MB`) is set:
on native Linux a CUDA context reserves far more address space than it uses,
and would not start under the cap. The cap then still bounds what a recording
can take.

## Embedding model on first start

The built-in embedding model runs in-process through **fastembed** (ONNX on
onnxruntime, part of the core install) and, when `requirements-torch.txt`
is installed, through **sentence-transformers** for models fastembed has no
export of; `LOCAL_EMBEDDING_BACKEND` (`auto` | `fastembed` |
`sentence-transformers`) picks, and both produce the same vectors, so
switching never forces a re-index. The Docker image bakes the default model
for both backends. A bare-metal install downloads it on first start: the
warm-up runs in the background and `GET /api/embedding/status` (and the
first-run screen) shows `downloading` with a byte count, then `ready`. To
pre-seed a host that cannot reach huggingface.co, run on a connected
machine `python -c "from fastembed import TextEmbedding;
TextEmbedding('sentence-transformers/all-MiniLM-L6-v2',
cache_dir='data/models/fastembed')"` and copy `data/models/fastembed/`
across; the fastembed cache lives under the data directory so it survives
container recreation with the volume.

### When the model and the index disagree

Changing the embedding model after documents are indexed leaves the collection
with vectors of one size and a model that makes another. Search over what is
already indexed keeps working, but nothing new can be added, and a job that
tries now says why instead of finishing "with errors" and no sources:

- the job fails up front (no links are fetched, no files extracted) with the
  message *"The loaded model 'X' produces N-dimensional vectors but this
  collection's index expects M"* and `error_code: embedding_mismatch`;
- the web UI shows a warning above the sources list and under the failed job
  with a **Re-index collection** button (owners only; it asks to confirm);
- from a shell, `clio_cli.py reindex -c NAME`; over HTTP,
  `GET /api/collections/{id}/embedding-health` reports the state and
  `POST /api/collections/{id}/reindex` fixes it. Switching the model back to
  the one that built the index also clears it.

Every failed file is logged as `Failed to index <name> (job N, collection
'<id>', <ExceptionClass>): <message>`, so one grep on the job number shows the
whole story.

## Data directory and backups

Everything lives in one data directory (`./data` by default, `/app/data` in
Docker, `DATA_DIR` to move it): uploaded documents, FAISS indexes, the SQLite
metadata and config databases. Back up that directory and you can restore the
whole deployment. (With `DB_BACKEND=postgres` the app metadata database lives in
Postgres, so `pg_dump` it too.)

`scripts/backup.py` does this with checks built in. It snapshots every SQLite
database with SQLite's online backup API (consistent even while the server
writes), leaves out the re-downloadable model caches, writes a SHA-256
manifest into the archive, and refuses to restore anything that fails
verification:

```bash
docker run --rm -v clio_clio-data:/app/data -v "$PWD:/out" clio:local     python scripts/backup.py backup --data /app/data --out /out/clio-$(date +%F).tar.gz

python scripts/backup.py verify clio-2026-10-27.tar.gz     # hashes + integrity_check
python scripts/backup.py restore clio-2026-10-27.tar.gz --data ./data-restored
```

The server can keep running. Each vector index is read once into a staging
copy before the databases beside it are snapshotted; the server replaces an
index file whole, so the copy is always complete, and at worst it lags its
database by the last few writes. A restored collection then embeds those
passages again the first time it opens (this needs the embedding model) and
drops vectors whose passages were deleted. The archive is written `0600`
because it holds your documents; encrypt it before it leaves the host. Run a
restore drill (restore to a scratch directory, start a second instance on it,
search) before you need it, and after each upgrade.

The manifest records the Clio version that made the backup and the schema
version of each database. `restore` refuses a backup whose databases are newer
than the running copy of Clio reads, and names both versions. `--no-key`
leaves `secret.key` out of the archive (see Stored credentials below): keep
the key apart from the backup when the archive leaves the machine.

### Upgrades

Each database carries a schema version: every collection's `metadata.db`, and
`app.db` from this release on. On start:

- A database written by a **newer** Clio stops the server with a line naming
  the database and both versions; nothing is changed. Start the newer version
  again, or restore a backup taken with this one. (Before this release an older
  image re-stamped such a database and carried on.)
- An **older** database is copied into `DATA_DIR/backups/pre-upgrade/` with
  SQLite's online backup, then migrated. The copies are not removed
  automatically; delete them once the upgraded server has run for a while.
  With `DB_BACKEND=postgresql` only the collection databases are versioned, so
  `pg_dump` before an upgrade.

The shipped `docker-compose.yml` bind-mounts `./data`; on Windows hosts, or
wherever SQLite misbehaves on a bind mount, use a named volume and take the
backup from a container as above, or `docker cp clio:/app/data ./copy`.

### Stored credentials

Team API keys (Settings → AI Providers) and the API keys saved under Settings
are encrypted before they reach the database, whichever backend holds it.
Credentials stored by an earlier version are encrypted at the next start.
Nothing needs setting up, but where the key lives decides what this protects:

| | Key | Protects against |
|---|---|---|
| **Default** | Generated at `DATA_DIR/secret.key` on first use | A database that leaves on its own: a Postgres dump or replica, a copied `app.db`. **Not** a stolen data directory or a `scripts/backup.py` archive, which hold the key too (unless the backup was made with `--no-key`); that is what lets a restore work with nothing else to carry |
| **Your own** | `SECRET_ENCRYPTION_KEY` (16+ characters; use `openssl rand -base64 32`), from your secret manager or the service's environment | Everything above, including the data directory and its backups. Restoring then also needs this key |

Changing or losing the key does not stop the app. Stored credentials read as not
configured, a warning is logged, and an administrator enters them again.

Settings now keeps credentials out of `.env` when it saves. A key that an earlier
version already copied there stays until you remove it: check `.env` after
upgrading. Keys you set through the environment yourself (`AI_API_KEY`,
`EMBEDDING_API_KEY`, ...) are yours to protect, as with any service.

## Hardened container

The image runs the server as an unprivileged user (`clio`, uid 10001). The
entrypoint starts as root only to install private CA certificates and fix
ownership of the data directory, then drops every capability and privilege
before starting the app.

For an enterprise host, add the hardening overlay:

```bash
docker compose -f docker-compose.yml -f docker-compose.hardened.yml up -d
# or, from a prebuilt image:
docker compose -f docker-compose.onprem.yml -f docker-compose.hardened.yml up -d
```

It runs as uid 10001 from the first instruction, drops all capabilities,
sets `no-new-privileges`, mounts the root filesystem read-only (only the data
volume and a tmpfs are writable), and caps the process count. Started this
way the entrypoint cannot install CA certificates from `/certs/ca`; if your
model endpoint uses a private CA, bake it into a derived image:

```dockerfile
FROM clio:local
USER root
COPY ca/*.crt /usr/local/share/ca-certificates/
RUN update-ca-certificates  && cat /usr/local/share/ca-certificates/*.crt >> "$(python -c 'import certifi;print(certifi.where())')"
USER 10001
```

Check it took effect: `docker exec clio id` prints `uid=10001(clio)`.

## Giving agents access

Agents need two things: a token and the skill.

1. **Mint a token per agent or per person** (Settings -> MCP -> Personal access
   tokens): read-only unless the agent must write, limited to the collections
   it needs, with an expiry. Revoke from the same screen. Put it in the agent
   runtime's secret store as `CLIO_TOKEN`, not in a prompt or repository.
2. **Install the skill.** `skills/clio/` is an Agent Skills folder
   (`SKILL.md` plus a dependency-free CLI). Copy it into the agent's skills
   directory (for Claude Code, `.claude/skills/clio/` or `~/.claude/skills/clio/`).
   It tells the agent how to search, verify passages, cite, treat document text
   as data rather than instructions, and index files. Agents that speak MCP
   connect to `$CLIO_URL/mcp` with the same token; the skill still applies.
3. **Audit.** Set `MCP_AUDIT_TOOL_CALLS=true` to record agent reads.

For batch indexing without a browser, the CLI does the whole path:
`CLIO_URL=https://clio.example.internal CLIO_TOKEN=... python skills/clio/scripts/clio_cli.py upload ./handbook --collection Policies`.

In the app, the chart icon on the Sources panel (or on a collection's row) opens
the collection overview: totals, file types, largest files and an **Export files**
download. `/stats` and `/export` do the same from the chat box. Anyone who can
read the collection can use them; documents held for review are left out and
counted separately.

For agents and scripts, to answer "how many documents, how big, which files" exactly, use
`get_collection_stats` and `list_documents` (MCP and in-app chat), or from a
shell `clio_cli.py stats -c Policies` and `clio_cli.py files -c Policies --csv
all-files.csv`. The same data is at `GET /documents/stats` and
`GET /documents/export?format=csv|jsonl|txt` (filters `q`, `file_type`, `sort`);
the export streams page by page, so a collection of tens of thousands of files
costs flat memory, and each export is written to the audit trail.

### Retrieval coverage

Borrowed from how Context7 scores indexed libraries: each collection can be
asked "how findable is my content?" before anyone relies on it. **Settings ->
Indexing -> Retrieval coverage** (or `clio_cli.py coverage -c Policies`) shows
the latest report; the collection's owner runs it.

- **What a run does.** It samples up to 100 passages (cap 300; a fixed seed, so
  two runs on an unchanged collection ask the same questions; spread evenly
  across documents so a large file does not dominate), turns each into a
  search a person might type, and sends it through the same search that the
  app, API and MCP use (automatic mode, with the re-ranker if it is on). It
  records whether the passage and its document came back in the top 5 and top
  10. No model is involved by default: a query is the passage's heading, or
  its few most distinctive words and names, never the passage pasted back.
  A passage with no searchable words (a table of numbers) is reported as
  unprobed, not as a miss.
- **What the report shows.** Sources found in the top 5, passages in the top 10,
  MRR, the hardest-to-find documents with the searches that missed, passages
  that never came back, the probe method, the embedding model and the corpus
  version at run time, and how long it took. **It measures retrieval
  findability, not answer correctness**: a high score means the right source
  is returned for questions drawn from its own text, not that an answer built
  from it is right. Real users ask differently from their own documents.
- **Your own questions** (owners; Settings, or `POST .../coverage/questions`)
  pair a question with the file that should answer it. They are scored
  separately and are the most trustworthy signal: they come from what people
  actually ask. Each add and remove is in the audit trail.
- **Optional model-written questions.** `COVERAGE_LLM_QUESTIONS=true` asks the
  default chat provider to phrase the questions, which sends the sampled
  passages to that provider. It is off by default; with `OFFLINE_MODE=true`
  only a local provider is used, and any model failure falls back to the
  heuristic probes with a note in the report.
- **Staleness and cost.** A report is marked stale when documents are added,
  replaced, removed or quarantined, or the embedding model changes; the
  numbers are kept so you can see the trend, but treat them as old. A run is a
  background thread (a few seconds to about two minutes, hard-capped at 3
  minutes, partial results reported as such), one per collection (a second
  request gets a 409) and two per deployment. Quarantined documents are never
  read. The latest report is stored in the collection's own `metadata.db`, so
  it travels with backups and collection exports.
- **For agents.** MCP `list_collections` adds `newest_upload` and, once a report
  exists, `quality: {coverage_hit_at_5, report_age, stale}` (plus
  `owner_question_hit_at_5` when owners wrote questions) so an agent can prefer
  the collection that is fresh and findable. Treat a stale or low score as a
  reason to double-check, not as a verdict.

### Custom file types

JSON-like files with an extension only one product uses (`.acme`, `.cfgx`, ...)
can be indexed by registering the extension. A *profile* says how to read it:
where the records are, which fields matter and what to call them. A profile is
plain data, never code, and built-in types (`.json`, `.pdf`, source files, ...)
cannot be redefined.

The parser accepts strict JSON, JSON with `//` and `/* */` comments and trailing
commas, and JSON Lines / concatenated values. Files up to 100 MB. Profiles live in
`<data dir>/custom_file_types.json`, so a normal backup carries them, and changes
apply without a restart. Changing or removing a profile does not touch files
already indexed. To apply a changed profile to them, re-index just that
extension (below); the rest of the collection is left exactly as it is.

**Web UI** (admin only): Settings → Custom file types. The panel is hidden for
non-admins, and also hides itself if the server answers 403.
- List all registered types with extension, label, kind, source (manual/heuristic/AI), and who updated it.
- Add/edit: pick a sample file → Suggest profile (toggle AI on/off; the toggle is off, with the reason, when no chat model is configured) → live preview → Save. The saved source is `ai` or `heuristic` while the profile is still what was suggested, and `manual` once you edit it. A message says when the AI pass fell back to rules and why. A 400 from the server (for example a record path that is not in the sample) is shown in the dialog.
- After a save that changes how files are read (not a new label or description), the panel says "N indexed files use .acme", per collection, how many were indexed with an older profile, and offers **Re-index N files** for each collection you own. For a collection owned by someone else it says its owner must do it. The **Files** button on a row opens the same list later.
- Delete: counts the indexed files first, per collection. They stay searchable. They cannot be re-indexed afterwards (see below), so no re-index is offered; register the extension again to re-index them.
- Registered types are drawn with their `kind` (data, docs, code) in the source list and stats, not as "other", and are accepted by uploads, the native file picker and folder scans.

All changes are admin-only (`ADMIN_EMAILS`) and audited. Reading the list is open.

```bash
# 1. Ask for a proposal from a sample file (nothing is saved)
curl -H "Authorization: Bearer $CLIO_TOKEN" -F extension=.acme -F "file=@sample.acme" \
     "$CLIO_URL/api/custom-file-types/suggest"
# add -F use_ai=false to keep the sample off any model

# 2. Check what a (possibly edited) profile would index
curl -H "Authorization: Bearer $CLIO_TOKEN" -H 'Content-Type: application/json' \
     -d '{"extension":".acme","sample":"...","profile":{"record_path":"pumps","title_field":"name","exclude":["id"]}}' \
     "$CLIO_URL/api/custom-file-types/preview"

# 3. Save it; uploads, folder sync and re-index now accept .acme.
#    The response says whether the save changes how files are read and, per
#    collection you can see, how many indexed files use .acme.
curl -X PUT -H "Authorization: Bearer $CLIO_TOKEN" -H 'Content-Type: application/json' \
     -d '{"label":"Acme export","record_path":"pumps","title_field":"name","exclude":["id"]}' \
     "$CLIO_URL/api/custom-file-types/.acme"

# 4. How many indexed files use it, per collection (admin; works after a delete too)
curl -H "Authorization: Bearer $CLIO_TOKEN" "$CLIO_URL/api/custom-file-types/.acme/usage"

# 5. Re-index only .acme files in one collection (collection owner)
curl -X POST -H "Authorization: Bearer $CLIO_TOKEN" -H 'Content-Type: application/json' \
     -d '{"extensions":[".acme"]}' "$CLIO_URL/api/collections/COLLECTION_ID/reindex-extensions"
```

`PUT` replaces the whole profile: send every field you want to keep. The answer
is `{profile, reading_changed, affected_documents, usage}`; `usage` lists each
collection with its `documents`, `out_of_date` and whether you can re-index it.
"Out of date" means indexed before the profile last changed how files are read
(`format`, `record_path`, `title_field`, `include`, `exclude`, `labels`,
`records_per_section`, `max_value_chars`, `enabled`); it uses the index time
already stored on each document, so nothing is added to existing indexes.

**Scoped re-index.** `POST /api/collections/{id}/reindex-extensions` takes
`{"extensions": [".acme"]}` (case and the leading dot are optional), is owner
only and audited, and runs as the usual background job (one re-index at a time:
409 while another runs). Only documents with those extensions are re-read; every
other document keeps its chunks, ids and vectors. The job uses the collection's
live index, so uploads, deletes and search keep working and nothing is lost on
save. Each file is read and embedded before its old entry is swapped out, so a
file that no longer parses keeps its previous entry and the job ends as failed
with the file names; a missing source file fails the job before anything
changes. Review decisions (quarantine, approval, sensitivity, injection
review) carry over. The request is refused with **400** for an empty list, a
malformed extension, spreadsheets (those need a full re-index of the
collection), and any extension the server does not currently read, including a
deleted or switched-off custom type: re-indexing would extract again and drop
the files. Indexed files of a deleted type stay searchable as they are.

Profile fields: `label`, `description`, `format` (`auto`, `json`, `jsonl`, `text`),
`kind` (`data`, `docs`, `code`; how the file is grouped in stats), `record_path`
(dotted path to the list or object of records), `title_field`, `include` /
`exclude` (dotted field names, `*` wildcard, list positions ignored), `labels`
(field name to display name), `records_per_section` (default 10),
`max_value_chars`, `enabled`.

**The model's part.** `suggest` first builds a rule-based proposal (finds the
records, picks a title, drops UUIDs, hashes and encoded blobs). With `use_ai` it
also sends a bounded excerpt (lists shortened to three items, long strings cut)
to the deployment's default chat provider and asks for a label, field selection
and clearer field names. The answer is treated as untrusted: only seven keys are
read, each is checked against the sample, and any failure falls back to the
rule-based proposal. It never enables a type, changes `kind`, or saves anything.
In air-gapped mode only a local provider can be used. Extracted text is scanned
for prompt injection and content-policy hits like any other source.

**CLI** (`skills/clio/scripts/clio_cli.py`):
- `clio_cli.py types` — list registered types
- `clio_cli.py type-suggest .acme sample.acme [--use-ai]` — propose a profile
- `clio_cli.py type-save .acme '{"record_path":"pumps","title_field":"name"}'` — save a profile (the answer includes the per-collection usage)
- `clio_cli.py reindex -c Plant --ext .acme` — re-index only those files in a collection (repeat `--ext` for several)

### Link indexing

"Add link" fetches pages from the server, so it identifies itself with a
User-Agent that carries the project URL (Wikimedia refuses agents without a
contact URL). Set `LINK_USER_AGENT` to name your own organisation instead. A
site that blocks crawlers (HTTP 403) cannot be indexed from a link; the error
says so and suggests uploading the saved page.

## Upgrading

```bash
git pull
docker compose up -d --build      # `up -d` alone does not rebuild
```

If `up` fails with `The container name "/clio" is already in use`, a container
from an older install (or another checkout) holds the name. Remove it with
`docker rm -f clio` and re-run; its data is not deleted with it. An install
from before the project was called Clio may hold the name `asymptote` instead
(`docker ps -a` shows it); remove that one the same way. `./data` and named
volumes are kept either way.

The data directory is untouched by an upgrade, and schema changes are
applied at start.

From 2026-11-18 a loopback install with no password answers only to
`localhost`, `127.0.0.1` and `[::1]`. If yours is reached through a proxy or
tunnel under another name and pages now answer 421, list that name in
`ALLOWED_HOSTS` (the log names the refused host). `MCP_ALLOWED_HOSTS` still
works and is read as `ALLOWED_HOSTS`, which now applies to every page, not
only `/mcp`: if you set it, list every name people use, an IP address
included. An `AUTH_PASSWORD` shorter than 12 characters is now a startup
warning, and a refusal under `CLIO_PROFILE=secure`. Take a backup first if the data matters. Downgrading to an
older version is not supported once a newer one has migrated the data.

## Checklist before you hand out the URL

Only needed if anyone other than you can reach the app.

- [ ] If you use a reverse proxy: direct access to the app's port fails from
      another machine — only the proxy answers
- [ ] People are let in by something: `AUTH_PASSWORD`, your identity
      provider, or a network only they can reach
- [ ] TLS in front of anything beyond a trusted LAN (`https://`, not
      `http://`), with `FORWARDED_ALLOW_IPS` limited to the proxy
- [ ] `CORS_ALLOW_ORIGINS` empty, or an explicit origin list — never `*` on a
      deployment others can reach
- [ ] `ALLOWED_HOSTS` names the host people reach it under, and
      `AUTH_PASSWORD` is at least 12 characters (`scripts/preflight.py`
      reports both)
- [ ] Everyone who can reach it is cleared to see **every document** in every
      collection (or you run with an identity provider and
      `PRIVATE_COLLECTIONS=true`, and the team tier holds nothing sensitive)
- [ ] If you want an administrator separate from ordinary users, `ADMIN_EMAILS`
      names them (this needs an identity provider; on an open appliance the
      Admin tab is open to everyone). They review flagged content, and
      `CONTENT_POLICY_ACTION` / `AUP_REQUIRED` should match what you told
      people the rules are (see [Content governance](#content-governance))
- [ ] The data directory is backed up with `scripts/backup.py`, and a restore
      drill has been run on a scratch directory
- [ ] Each agent has its own expiring, collection-limited token, and the
      container runs with `docker-compose.hardened.yml`
- [ ] If provider keys are stored in the app, `SECRET_ENCRYPTION_KEY` comes from
      your secret manager (see [Stored credentials](#stored-credentials)), and
      `.env` holds no key an earlier version copied there
- [ ] If you run monitoring, `METRICS_ENABLED=true` and a `METRICS_TOKEN` for the
      scraper (see [Monitoring](#monitoring))

### Behind a firewall that blocks huggingface.co

Setting up a whole server behind a corporate firewall? See
[ENTERPRISE.md](ENTERPRISE.md), which has what to ask your network team for.

Neither the image build nor the first start depends on the download succeeding.
`docker compose build` prints a warning and continues when the bake cannot reach
the hub; at runtime the app opens, lists existing sources and serves settings,
while search and indexing return HTTP 503 with the reason until a model is
available. From the readiness bar (or Settings → Indexing → Embedding) choose
one of: retry the download once the proxy allows it, pre-seed the cache from a
connected machine (docs/AIRGAP.md), point `EMBEDDING_PROVIDER` at an Ollama you
run, or at a hosted API you trust.
