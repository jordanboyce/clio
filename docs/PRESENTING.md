# Presenting Clio to Peers & at Conferences

A practical playbook for presenting Clio in a hallway conversation, an
engineering lunch-and-learn, a customer pilot meeting, or a conference talk —
and turning interested listeners into actual industry users.

---

## Presentation kit at a glance

| Asset | File | When to use it |
|---|---|---|
| **Interactive Slide Deck** | [deck.html](deck.html) | Conference talks & peer briefings. Works 100% offline (zero external network loads). Press `S` for speaker notes, `G` for slide grid, `T` for Dark/Light projector mode, or click **PDF** to export a 16:9 slide PDF. |
| **2-Page Leave-Behind** | [handout.html](handout.html) | Print duplex (1 sheet front & back) for booths/meetings, or export to PDF to email an engineering lead, Quality Manager, or ISSO/CISO afterward. |
| **Adopter Quick-Start** | [ADOPTERS.md](ADOPTERS.md) | The link to drop in chat or on your closing slide: 2-minute Docker try-out, guided `install.sh` / `install.ps1`, `preflight.py`, and 30-day pilot plan. |
| **ISSO / Security Kit** | [ASSESSMENT.md](ASSESSMENT.md) | Hand directly to InfoSec when someone asks *"How do we get this approved?"* |
| **Answer Check Challenge** | [CHALLENGE.md](CHALLENGE.md) | Great closer for skeptical engineers: *"Try to beat our <400-line deterministic verifier on your laptop tonight."* |
| **Vertical Pilot Kits** | [QUALITY_PILOT.md](QUALITY_PILOT.md) · [AGENCY_PILOT.md](AGENCY_PILOT.md) · [research.html](research.html) | Domain-specific 10-minute demos and scored evaluation sets. |

---

## 30-second elevator pitch

> "Clio is a self-hosted, MIT-licensed knowledge base that answers questions
> from your own documents with inline citations — and then checks its own
> answers using plain deterministic code, not another LLM. It runs as one
> container from a laptop to an air-gapped enclave, keeps superseded revisions
> from outranking current ones, computes spreadsheets with read-only SQL, and
> exposes the exact same governed knowledge to Claude Code, Cursor, or any MCP
> client through scoped, revocable tokens."

---

## 5-minute live demo script (high conversion)

**Setup before you walk on stage:**
1. Run Clio locally on `http://localhost:8473` with a local model (built-in
   `llama.cpp` or Ollama) so the demo does **not** depend on conference Wi-Fi.
2. Load **Explore with sample documents** (`Sample: equipment policy` — 4
   fictional records: `EQ-17` policy, July 2026 field-team amendment, older
   desk note marked `replaced`, and `equipment-register.csv`).
3. Pre-connect Claude Code (`claude mcp add --transport http clio http://localhost:8473/mcp`)
   with a **read-only** personal token (keep the token value off-screen).

| Min | Screen | Do & Say | What lands with the audience |
|---|---|---|---|
| **0:00–1:00** | **Find** | Search `field team return deadline` with **AI answer OFF**. | Point out the **Source-Highlight Map**, matched terms, and the amber `replaced` badge on the older desk note. *"Notice no LLM was called. Nothing left this laptop."* |
| **1:00–2:15** | **Ask** | Ask: *"Does the rule differ for field teams after July 1, 2026?"* Click `[Source 1]` to open **Review evidence**. | Show the highlighted passage right beside the page thumbnail and **Open original**. Explain that plain code (<400 lines, zero LLM) checked every figure, date, ID, quote, and polarity flip before showing the answer. |
| **2:15–3:00** | **Ask** | Ask: *"Who approved the amendment?"* | The records intentionally omit the approver. Clio states the gap plainly instead of hallucinating a name. *"Clio would rather say 'not in the records' than be silently wrong."* |
| **3:00–3:45** | **Library → Map** | Open **Library → Map**. Point to the amber replacement edge from the desk note to the amendment. | *"Rules — never an LLM — map how sources connect and supersede each other. When a governing policy changes, downstream links and saved answers get flagged."* |
| **3:45–5:00** | **Connect → Try it** + terminal | Run `/mcp__clio__try_clio` in Claude Code while keeping **Connect → Try it** visible beside it. | Audience watches live MCP tool calls (`deep_search`, `query_table`) arrive as the agent audits the CSV checkout register row-by-row with read-only SQL and cites the exact rule per checkout. |

---

## 15-minute conference talk pacing (`docs/deck.html`)

Open `docs/deck.html` in any browser and press **`S`** to see concise speaker
notes on every slide:

| Time | Slides | Beat |
|---|---|---|
| **0:00–2:00** | Slides 1–2 | Hook: why regulated & engineering teams don't trust textbook RAG. |
| **2:00–4:15** | Slides 3–4 | Architecture (one appliance, two front doors) + Ask evidence review. |
| **4:15–7:15** | Slides 5–6 | Six departures (Recall@10 `0.31 → 0.98`, exact IDs `272/287`) + Deterministic Answer Check & Challenge. |
| **7:15–10:00** | Slides 7–9 | Find without a model, Revision Safety / Library Map, Tables as read-only SQL (+ Finance/PRA). |
| **10:00–12:15** | Slides 10–11 | MCP agent door (scoped tokens, no delete tool) + 6 industry tracks (tailor to the room). |
| **12:15–14:15** | Slides 12–13 | Security that proves itself (`CLIO_PROFILE=secure`, `preflight.py`) + live 2-min demo or deployment shapes. |
| **14:15–15:00** | Slide 14 | Call to action: 2-minute Docker / `install.sh` + 30-day pilot invite. |

For a **30-minute workshop or buyer meeting**, run the 15-minute deck, switch
to the 10-minute **Supplier Quality** ([QUALITY_PILOT.md](QUALITY_PILOT.md)) or
**Agency** ([AGENCY_PILOT.md](AGENCY_PILOT.md)) live demo, and leave 5 minutes
to run `docker exec clio python scripts/preflight.py` live on screen.

---

## Pre-flight checklist (surviving conference Wi-Fi)

- **Test offline mode ahead of time:** Disconnect Wi-Fi and verify `docs/deck.html`
  loads cleanly (all fonts and screenshots are local in `docs/`). Verify your
  local Clio container answers using Ollama or built-in `llama.cpp`.
- **Export backup PDFs:** Open `docs/deck.html` → click **PDF** (16:9 widescreen)
  and open `docs/handout.html` → click **Print / Save PDF** (2-page Letter). Keep
  both on a USB stick in case the venue requires uploading slides to a room PC.
- **Check room lighting:** Press **`T`** in `docs/deck.html` to switch between
  Dark Stage Mode (dim auditoriums) and Light Room Mode (brightly lit rooms).
- **Zoom browser UI to 110–125%** when showing live Clio so `[Source N]` chips
  and highlighted passages are readable from the back row.
- **Keep secrets off-screen:** Never generate or display a real API key or live
  MCP token on the projector; pre-configure your demo client beforehand.
- **Have the install command ready to share:** Slide 14 has copy buttons, and
  `docs/handout.html` prints the exact `docker run` and `install.sh` commands.

---

## Tough questions & honest answers (Q&A cheat sheet)

**1. "How is this different from NotebookLM, Open WebUI, or AnythingLLM?"**
- *NotebookLM* is a great UX reference, but your files go to Google's cloud
  and there is no MCP server for your coding/engineering agents.
- *General chat UIs* bolt on textbook chunk-and-embed RAG. Clio is built around
  **verifiable retrieval**: source-headed embeddings (`0.31 → 0.98` recall@10),
  superseded-revision demotion, spreadsheets as read-only SQL, a deterministic
  code answer check, and first-class governed MCP access — all verified by
  `preflight.py` and zero telemetry.

**2. "What does the deterministic answer check miss?"**
- Be upfront — honesty builds instant credibility with engineers. It catches
  unsupported figures (digits, written-out numbers, scale multipliers), bound
  inversions (`at least` vs `within`), dates, identifiers, quotes, and clear
  negation/prohibition inversions. It does **not** judge subtle semantic
  inference or catch a real figure attached to the wrong entity. It flags
  sentences for human review; it never claims to replace a reviewer. Point them
  to `docs/CHALLENGE.md`.

**3. "Why single-replica SQLite + FAISS instead of Kubernetes + pgvector?"**
- Deliberate trade-off. One process, one port, one volume keeps the security
  authorization surface tiny, eliminates ops overhead, and makes air-gap
  delivery and collection bundles trivial. (Postgres is supported as an opt-in
  for the app metadata database.) High availability, where wanted, is two
  independent instances on separate volumes rather than a distributed cluster.

**4. "Our InfoSec / ISSO will never let us upload controlled documents to AI."**
- Good — Clio is software inside your boundary, not a cloud service. Indexing,
  search, and reranking run locally inside the container. Set
  `CLIO_PROFILE=secure` (`OFFLINE_MODE=1`), point chat at an internal vLLM /
  Ollama / built-in `llama.cpp` model (or run Find with no LLM at all), and
  hand your assessor `docs/ASSESSMENT.md` plus the live JSON output of
  `python scripts/preflight.py --probe --json`.

**5. "Can an AI agent accidentally overwrite or delete our controlled records?"**
- No delete tool exists over MCP. Personal tokens are read-only by default,
  scoped to selected collections, and expire. Enabling writes requires an
  explicit flag; replacing a human-uploaded file requires a second flag, checks
  the document version the agent last read, stages outside the corpus, swaps
  atomically, and logs every write (and read, when `MCP_AUDIT_TOOL_CALLS` is
  on) to the append-only audit trail.

**6. "How do we know this isn't abandoned hobby code?"**
- ~3,900 backend tests, ~850 frontend tests, Playwright E2E tests, pinned
  lockfiles (`constraints*.txt`), pinned GitHub Actions, automated `pip-audit`
  and `npm audit` in CI, versioned `/api/v1` OpenAPI contract tests, and
  surface-budget tests capping settings and MCP tools so the codebase stays
  maintainable.

**7. "What's the license and catch?"**
- MIT licensed, full source on GitHub, public GHCR container images, no
  telemetry, no account wall, no crippled "community edition".

---

## Converting an interested peer into a real pilot user

When someone says *"We have this exact problem with our procedures / contracts /
runbooks"* after your talk:

1. **Hand them the 2-page PDF** (`docs/handout.html`) and point them to
   [docs/ADOPTERS.md](ADOPTERS.md).
2. **Offer a concrete 20-minute follow-up** with a clear scope: *"Pick 20–50
   non-sensitive or representative documents and 10 real questions your team
   gets wrong today. We'll deploy Clio on a local VM with `install.sh --mode
   secure`, run `preflight.py`, and score the answers together with
   `scripts/pilot_eval.py`."*
3. **Send InfoSec `docs/ASSESSMENT.md` on Day 1** — don't wait until Week 3 to
   introduce security. The single-process egress table usually shortens review
   from months to days.
