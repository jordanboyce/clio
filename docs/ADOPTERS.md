# Start here: installing and piloting Clio

If you just saw Clio in a talk or heard about it from a peer, this is the
shortest path from zero to a working, verified install — and from a laptop
trial to a real team pilot.

Clio is **MIT-licensed software**, not a cloud service. It runs as one
container, one port (`8473`), and one data volume (`clio-data`). There are no
accounts to create and no telemetry.

---

## 1. Try it on your machine (2 minutes)

### Option A: One Docker command (fastest)

No repository clone, documents, model, or API key needed:

```bash
docker run -d --name clio --restart unless-stopped \
  -p 127.0.0.1:8473:8473 -e BIND_ADDRESS=127.0.0.1 \
  -v clio-data:/app/data ghcr.io/jordanboyce/clio:slim
```

Open **http://localhost:8473** and click **Explore with sample documents**.

- Need OCR for scanned PDFs or audio/video transcription? Swap `:slim` for `:latest`.
- Have an NVIDIA GPU? Add `--gpus all` (CUDA 12 auto-detection is built in).

### Option B: Guided, inspectable installer (recommended for teams & hardened setups)

Generates a small `./clio` folder with a hardened `docker-compose.yml` and a
private `.env` file (`chmod 600`), pulls the prebuilt GHCR image (no build
step), waits for `/readyz`, and runs `scripts/preflight.py` inside the
container to show you every place data can go.

**Linux / macOS:**

```bash
curl -fsSL https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.sh -o install-clio.sh
less install-clio.sh                  # inspect first
bash install-clio.sh --dry-run        # preview generated docker-compose.yml & .env
bash install-clio.sh                  # solo on 127.0.0.1:8473
```

**Windows (PowerShell):**

```powershell
Invoke-WebRequest -UseBasicParsing `
  https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.ps1 `
  -OutFile install-clio.ps1
.\install-clio.ps1 -DryRun            # preview generated docker-compose.yml & .env
.\install-clio.ps1                    # solo on 127.0.0.1:8473
```

Choose your posture with one flag:

| Posture | Command (Linux/macOS) | Command (Windows PowerShell) | What you get |
|---|---|---|---|
| **Solo workstation** | `bash install-clio.sh` | `.\install-clio.ps1` | Loopback `127.0.0.1:8473`, no password, `cap_drop: ALL`, `no-new-privileges` |
| **Full + NVIDIA GPU** | `bash install-clio.sh --image latest --gpu` | `.\install-clio.ps1 -Image latest -Gpu` | Adds OCR + Whisper transcription + CUDA 12 GPU passthrough |
| **Shared team / LAN** | `bash install-clio.sh --mode team` | `.\install-clio.ps1 -Mode team` | Generates a 32-char `AUTH_PASSWORD`, saves in private `.env`, prints once |
| **Hardened / Enclave** | `bash install-clio.sh --mode secure` | `.\install-clio.ps1 -Mode secure` | `CLIO_PROFILE=secure`, `OFFLINE_MODE=1`, read-only rootfs, non-root `10001:10001` |
| **Upgrade later** | `bash install-clio.sh --upgrade` | `.\install-clio.ps1 -Upgrade` | Pulls the latest image and recreates the container; `clio-data` stays intact |

---

## 2. Verify what it does (5 minutes)

Once **Sample: equipment policy** is loaded:

1. **Search with no model (`Find`)**: Search `field team return deadline`.
   Notice the Source-Highlight Map, matched terms, and the `replaced` label on
   the older desk note. Nothing left your machine.
2. **Ask with citations (`Ask`)**: Connect a local model (**Settings → AI
   providers → Local Models** or Ollama) or an API key, then ask:
   - *"Under EQ-17, when must equipment be returned?"* — click `[Source 1]`
     to inspect the highlighted passage beside the page.
   - *"Who approved the amendment?"* — the records do not say, so Clio says so
     rather than inventing a name.
3. **Inspect how sources connect (`Library → Map`)**: See the amber replacement
   edge connecting the superseded desk note to its field-team amendment.
4. **Connect an AI agent (`Connect`)**:
   ```bash
   claude mcp add --transport http clio http://localhost:8473/mcp
   ```
   Run `/mcp__clio__try_clio` in Claude Code. Watch the live tool calls arrive
   under **Connect → Try it** as the agent audits the CSV checkout register row
   by row with read-only SQL and cites the rule behind each checkout.

---

## 3. Verify security before sharing with a team

Clio refuses to guess about security posture. Run these two checks before
giving colleagues access:

1. **Inside the deployment — prove where data can go:**
   ```bash
   docker exec clio python scripts/preflight.py --probe --strict
   ```
   Prints every check (`PASS`/`WARN`/`FAIL`) and a live **egress table**
   (`none`, `internal`, `blocked`, `open`) generated from the active settings.
   Add `--json > readiness-evidence.json` to attach it to a security review.

2. **From another machine — verify TLS, headers, and access control:**
   ```bash
   sh scripts/check_deployment.sh https://clio.your-company.internal
   ```
   Confirms HTTPS/HSTS, security headers (`CSP`, `X-Content-Type-Options`,
   `X-Frame-Options`), `401` on anonymous requests, minimal `/health` output,
   and that port `8473` cannot be reached directly around your reverse proxy.

3. **Security & assessment references:**
   - [ASSESSMENT.md](ASSESSMENT.md) — ISSO/assessor kit with NIST 800-53 control mappings and full egress table
   - [SECURE_PROFILE.md](SECURE_PROFILE.md) — `CLIO_PROFILE=secure` fail-closed defaults
   - [DEPLOYMENT.md](DEPLOYMENT.md) — TLS reverse proxy (Caddy/nginx/Traefik), Tailscale, backups
   - [ENTERPRISE.md](ENTERPRISE.md) — Corporate VM behind a firewall + private CA
   - [IDENTITY.md](IDENTITY.md) — OIDC / Entra ID / Okta / Keycloak / mTLS / Kerberos & private collections
   - [AIRGAP.md](AIRGAP.md) — Offline bundle with baked-in models for disconnected networks

---

## 4. Run a 30-day industry pilot

Do not evaluate a document tool on vibes or similarity scores. Run a bounded
pilot on 20–50 real (or representative) documents with measurable criteria:

| Week | Goal | Concrete deliverable |
|---|---|---|
| **Week 1** | Stand up & verify posture | Deploy on a workstation or VM (`install.sh --mode secure`), attach `preflight.py --json` output, and confirm model & network boundaries with IT/security. |
| **Week 2** | Index one painful corpus | Pick one high-friction set (procedures + ECNs + NCR log, policy + amendments, or codebase + runbooks). Mark superseded revisions; confirm old revisions rank below current ones. |
| **Week 3** | Measure real questions | Write 15–25 realistic questions (including 3–5 unanswerable ones, exact part/policy IDs, conflicting revisions, and spreadsheet totals). Score them with a human reviewer using [`scripts/pilot_eval.py`](../scripts/pilot_eval.py). |
| **Week 4** | Connect one agent workflow | Issue a read-only, collection-scoped MCP token to one developer or analyst workflow and measure time-to-checked-answer against your current process. |

Ready-made pilot templates:
- **Manufacturing / AS9100 quality teams**: [QUALITY_PILOT.md](QUALITY_PILOT.md) (`tests/fixtures/quality_bench/`, 15-question rubric)
- **Government & public-sector teams**: [AGENCY_PILOT.md](AGENCY_PILOT.md) (`docs/demo/agency-evaluation.json`)
- **Research groups & universities**: [research.html](research.html) and [RESEARCH.md](RESEARCH.md)
- **Nuclear / Probabilistic Risk Assessment**: [PRA.md](PRA.md)
- **Financial analysis**: [FINANCE.md](FINANCE.md)

---

## Need help or want to run a pilot together?

- **Found a bug or an answer-check edge case?** Open an issue at [github.com/jordanboyce/clio/issues](https://github.com/jordanboyce/clio/issues) (or test the checker directly with `python scripts/check_answer.py` — see [CHALLENGE.md](CHALLENGE.md)).
- **Security report?** Use GitHub private vulnerability reporting ([SECURITY.md](../SECURITY.md)).
- **Sharing Clio with your team?** Send them the [2-page technical handout](handout.html) or the [slide deck](deck.html).
