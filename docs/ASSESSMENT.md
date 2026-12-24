# Assessment and authorization kit

For the information system security officer who has to decide whether this
may run. Everything below is checkable against the source and the running
system; nothing here is a certification.

**Positioning, honestly.** Clio is software, not a cloud service. It is not
FedRAMP authorized and does not need to be: nothing of ours hosts anything of
yours. The product is a single container image you run inside an
already-authorized environment — an agency enclave, a contractor's CUI
environment, a disconnected network — and it inherits that environment's
controls: your network, your TLS, your identity provider, your logs. This
page exists to make that authorization quick: the surface is small on
purpose, and every behavior an assessor asks about has a setting or a file
behind it.

**The shape.** One process. One listening port (8473 by default; `HOST`,
`BIND_ADDRESS`). One writable volume (`DATA_DIR`), which holds everything:
the documents, the per-collection indexes, the application database
(SQLite; optional PostgreSQL) and automatic pre-migration snapshots of both
databases under `DATA_DIR/backups`. No queue, no sidecar, no database
server, no object store. Single instance by design: the vector indexes and
the job registry are process-local, which is exactly what keeps the
authorization surface this small. Resilience, where wanted, is two
independent instances on separate data volumes rather than a cluster.

## Where the bytes go

Inbound: documents a user adds (upload, folder or git-repository sync,
pasted text, fetched links), requests from the browser, the API, and agent
clients over MCP (sign-in-gated or personal-token-gated).

At rest: all of it under `DATA_DIR` on the one volume. Documents keep their
bytes; indexes and extracted passages live in per-collection SQLite files;
nothing is written anywhere else.

Outbound — every path, and the control that gates it:

| Egress | What leaves | Control |
|---|---|---|
| A hosted chat/report model | The passages a request asks about | Optional; `OFFLINE_MODE=1` disables entirely; `AI_ALLOWED_BASE_URLS` pins endpoints (`none` under the secure profile); a browser-held key sends passages browser-to-provider, not through the server |
| A hosted embedding provider | Source text, only when first indexed | Optional; `OFFLINE_MODE=1` disables; a source or collection marked local only is **never** sent (`CONTROLLED_DATA_HOSTS` decides what counts as inside) |
| Web fetching (links, catalogue lookups) | A URL or a bibliographic id | `LINK_INDEXING_ENABLED`, `RESEARCH_LOOKUP_ENABLED`; off under the secure profile and `OFFLINE_MODE` |
| Git fetch (repository sync) | Read from the remote the user pointed at | User-initiated only |
| Email (share links) | A token, by Resend | Only with `RESEND_API_KEY` |
| Change notices (webhook) | A collection's changed file names and commits | Only with `ALERT_WEBHOOK_URL`, set by an administrator; never for a collection holding local-only data unless the URL is internal (a private address, or a host listed in `CONTROLLED_DATA_HOSTS`) |
| Model/file downloads | Weights, at setup | `HF_HUB_OFFLINE=1` in the offline bundle; the bundle bakes the models in |

With `OFFLINE_MODE=1` nothing on that table leaves the network except a
change webhook an administrator has set (point it at an internal host), the server
refuses to start when unsafely exposed (reachable beyond loopback with no
authentication), and `python scripts/preflight.py --probe --strict` prints
the same facts from inside the deployment. Verify it yourself:

```bash
docker exec clio python scripts/preflight.py          # where data can go
docker exec clio id                                    # uid=10001(clio)
```

## Control families (NIST 800-53, implementation detail)

Illustrative mappings for the RMF package — the deployment supplies the
network, host, and boundary controls around them.

| Family | What Clio provides | Behind it |
|---|---|---|
| IA — identification & authentication | OAuth sign-in through your identity provider (behind a reverse proxy); scoped, expiring personal tokens for agent clients | `IDENTITY_PROVIDER`, `PRIVATE_COLLECTIONS`, `MCP_TOKEN_MAX_DAYS`; `AUTH_PASSWORD` for the small shared shape |
| AC — access control | Three tiers per collection (owner / contribute / read); collection-scoped share links with expiry; group grants from your directory; admin gate | `require_collection_access`, `ADMIN_EMAILS` / `ADMIN_GROUPS` |
| AU — audit & accountability | Append-only audit trail (who changed what, label and marking changes, exports, agent reads when enabled); one JSON object per log line for your SIEM | `services/audit.py`, `LOG_FORMAT=json`, `MCP_AUDIT_TOOL_CALLS` |
| SC — system & communications | TLS by your proxy (`HSTS`, `CONTENT_SECURITY_POLICY` configurable); content marking decides what may flow out: a local-only marking closes a collection to outside models, agents, apps and website exports | `CONTROLLED_DATA_HOSTS`, `DATA_CLASSIFICATIONS` (CUI is a first-class marking); held sources and what they derived are excluded from every export |
| SI — system integrity | Every added source scanned for instructions aimed at a model and for personal data; prompt-injection warnings kept on the source; dependency audit in CI | `TRUST_NO_ONE`, content-policy scanning |
| CM / container hardening | Unprivileged user, all capabilities dropped, read-only root filesystem, no-new-privileges, process cap | `docker-compose.hardened.yml` overlay |
| MP — media protection | Controlled transfer: a `.clio.zip` carries its markings, excludes held sources, and records who exported what in the audit trail | `services/collection_bundle.py` |

CUI note: Clio marks and enforces CUI as data (a marking on a source or
collection that closes it to outside services). It does not claim NIST
800-171 compliance for your environment — that assessment is yours, and
the settings above are what you point at when you do it.

## Three patterns to authorize

1. **A single analyst's workstation.** `docker run` bound to loopback. No
   sign-in, no network reachability. Nothing to integrate.
2. **An enclave server (the usual shape).** Docker with the
   `docker-compose.hardened.yml` overlay behind your TLS reverse proxy and
   identity provider; `CLIO_PROFILE=secure`; JSON logs to your SIEM; data
   volume on your backup schedule. Model calls, if any, to an endpoint you
   operate (ONPREM.md).
3. **Disconnected.** The offline bundle (`package_image --build-arg
   OFFLINE_BUNDLE=1`), carried across the gap, models baked in, verified on
   arrival with `preflight.py` (AIRGAP.md).

Deliberately not offered: high availability, multi-replica deployments, or a
hosted multi-tenant service. Those are the three things an assessor does
not have to read about.

## Supply chain

- MIT-licensed, full source on GitHub; no binary blobs.
- Aligned with **OpenSSF Scorecard**, **OSPS Baseline v2026**, **OpenSSF
  Security Insights v2.2.0** (`.github/security-insights.yml`), and **SLSA
  Build Level 3** — full control matrix and auditor commands in
  [docs/OPENSSF.md](OPENSSF.md).
- Container images build from **immutable digest-pinned base images**
  (`@sha256:...`) with pinned lockfiles (`constraints*.txt`), pinned GitHub
  Actions (40-char SHAs), CodeQL SAST, ClusterFuzzLite fuzzing, and scheduled
  `pip-audit` / `npm audit` / VEX-aware Trivy scans (`.openvex.json`).
- Every published GHCR image is **keyless-signed with Sigstore Cosign** and
  carries an attached **OCI SPDX SBOM**, **CycloneDX SBOM attestation**, and
  **SLSA Build Level 3 provenance** (`provenance: mode=max` +
  `actions/attest-build-provenance`). Verify the signature, SLSA/SBOM
  attestations, extract both SBOMs, and get the immutable digest to pin in one
  command:

```bash
bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:latest --out ./supply-chain --scan
```

- Every tagged release (`v*`) also publishes a **signed GitHub Release** with
  immutable image digests, SPDX + CycloneDX SBOM archives, `.openvex.json`,
  and a Cosign-signed SHA-256 checksum bundle.
- For audit-ready Q&A records, Ask exports **SHA-256-sealed Evidence Packets**
  in one click, and `python scripts/evidence_packet.py verify packet.json`
  re-verifies the integrity seal and deterministic answer check offline.

## Vocabulary

`AI_TERMINOLOGY=si` sets the interface to the superintelligence spelling
(United States federal usage since the 2025-11 executive order), per
deployment or per person.

Questions during an assessment: open an issue or use the private
vulnerability reporting in [SECURITY.md](SECURITY.md). Deploying, rather
than assessing: start with [DEPLOYMENT.md](DEPLOYMENT.md).
