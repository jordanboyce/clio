# Clio with NRC Regulatory Tools & SAPHIRE

> **Who this is for:** PRA analysts, nuclear licensing engineers, NRC/INL
> reviewers, and utility IT/security teams evaluating how Clio pairs with
> **SAPHIRE** (8 and 9), **SPAR** models, **ADAMS** licensing libraries,
> **NUREG** references, and plant Technical Specifications inside a
> disconnected or restricted network.

---

## 1. The Gap Clio Fills Beside SAPHIRE

**SAPHIRE** is built to construct and quantify Probabilistic Risk Assessment
(PRA) logic: Fault Trees, Event Trees, Basic Events, Common-Cause Failure
(CCF) groups, Human Reliability Analysis (HRA / SPAR-H), minimal cut sets,
and risk importance measures (Fussell-Vesely, RAW, RRW, Birnbaum).

What SAPHIRE—and quantitative PRA tools generally—do not solve is **living
documentary traceability**:

- Every failure probability, mission time, success criterion, and modeling
  assumption in SAPHIRE must be defensible under **ASME/ANS PRA Standard**
  peer reviews, **NQA-1** quality records, and NRC **Requests for Additional
  Information (RAIs)**.
- That basis lives across thousands of PDF pages: **NUREG/CR-6928**
  (industry-average component reliability), **NUREG/CR-6883** (SPAR-H HRA),
  **UFSAR** chapters, **Technical Specifications** (LCOs and Surveillance
  Requirements), plant calculation notes, and **ADAMS** licensing submittals.
- Traditionally, traceability is maintained manually in static Word/Excel
  notebooks. When a NUREG parameter table or Tech Spec surveillance interval
  is revised, no system automatically tells the PRA team which SAPHIRE basic
  events just became stale.

**Clio does not replace SAPHIRE or re-quantify your models.** Instead, Clio
runs beside SAPHIRE—completely offline on your own workstation or enclave—as
a **compliance-grade evidence engine** that connects quantitative PRA entities
directly to exact PDF passages, bounding-box coordinates, SHA-256 document
hashes, revision lineage, and human-verified sign-offs.

> **Clean-room architecture:** Clio keeps a strict separation between **Clio
> Core** (domain-agnostic retrieval, citation spans, revision lineage,
> classification boundaries, and hash-chained audit records) and pluggable
> domain adapters (`adapters/pra_saphire/` and `adapters/regulatory_nrc/`).
> No proprietary plant or agency data is hardcoded in Clio.

---

## 2. How Clio Pairs with NRC & PRA Tools

| Tool / Source | How It Connects to Clio | What You Get |
|---|---|---|
| **SAPHIRE 8** (MAR-D exports) | Drop `.zip` or individual `.FTL`, `.BEI`, `.BED`, `.BEA`, `.BEG`, `.BEH`, `.ETL`, `.END`, `.CSD`, `.FTC`, `.SQC`, `.ESC` files into a collection (`ENABLE_PRA=true`). | Full fault/event tree indexing, CCF groups, HRA events, importance snapshots, and canonical linkable PRA entities in the Engineering Workbench. |
| **SAPHIRE 9** (SQLite project files) | Open `.sqlite`, `.sqlite3`, `.db`, or `.saphire` project files strictly read-only (`mode=ro`, `PRAGMA query_only = ON`), with optional `CLIO_SAPHIRE9_SCHEMA_MAP` override. | **Upgrade-safe lineage:** canonical IDs (`pra:{project_id}:{entity_type}:{native_id}`) stay identical across a SAPHIRE 8 MAR-D → SAPHIRE 9 SQLite migration, so existing `ENGINEER_VERIFIED` links and audit sign-offs survive the upgrade intact. |
| **SPAR / INL PRA Models** | Import MAR-D, Open-PSA MEF (`.xml`, `.opsa`, `.mef`), or **OpenPRA JSON** (`openpra-exchange.v1`) alongside plant-specific UFSAR and NUREG references. | Cross-reference SPAR basic events, sequences, and risk-significant cut sets directly against licensing commitments and NRC guidance. |
| **NUREG/CR-6928, RADS, SPAR-H (NUREG/CR-6883)** | Ingest reference PDFs into the same collection. Clio extracts page coordinates (`pdfplumber` word bounding boxes), section paths, and regulatory/equipment tags. | Exact page-level visual highlighting of parameter tables (e.g., motor-driven pump fail-to-start mean, Beta/Lognormal parameters, PSF multipliers) right beside the SAPHIRE basic event. |
| **ADAMS Submittals, UFSAR, Tech Specs & Calc Notes** | Ingest controlled revisions (`Rev 12`, `Rev 14`) with SHA-256 hashes, `supersedes_doc_id` lineage, and 4-tier classification markings (`PUBLIC`, `PROPRIETARY`, `EXPORT_CONTROLLED_810`, `SAFEGUARDS`). | Active-revision-by-default retrieval, section-aligned cross-revision diffing with numeric deltas (`31 days → 60 days`), and automated stale-basis drift alerts. |
| **CAFTA, RiskSpectrum, XFTA, SCRAM** | Export to Open-PSA MEF (`.xml`) or MAR-D (e.g., `caf2sap`) and ingest into Clio. | Identical Engineering Workbench traceability, MCP tool access, and verification bundle export. |
| **SAPHIRE Desktop UI & Engineering Agents** | Register the lightweight `clio://` URI protocol (`scripts/saphire_bridge/`) or connect internal agents over MCP (`/mcp`) with scoped, classification-bounded tokens. | Click a deep link (`clio://pra/DEMO-PWR/event/AFW-MDP-A-FS`) to focus an open Clio Workbench tab via WebSocket (`WS /api/workbench/ws`), or let agents query verified evidence programmatically. |

---

## 3. Core Engineering Workflows

### Workflow A — Basic-Event-to-PDF Traceability & Engineer Sign-Off
1. Add your reference PDFs (e.g., `NUREG-CR-6928_Rev2.pdf`, `TechSpec_3.8.1_Rev14.pdf`) and your SAPHIRE project archive (`DEMO-PWR.zip` or `DEMO-PWR.saphire`) to the same collection.
2. Open the **Engineering Workbench** from the PRA Viewer (or directly via `/workbench/pra/<project>/event/<basic_event_id>`).
3. Filter the left entity tree by **All**, **Stale**, **Unlinked**, or **Verified**.
4. For any unlinked basic event, click **Find basis**. Clio runs hybrid lexical + semantic + reranked search with FTS5 identifier boosting on component tags (`MOV-101A`, `EDG-1B`), failure modes, and regulatory citations (`10 CFR 50.59(c)(2)`, `UFSAR Section 6.3.2.1`) to propose candidate passages from active revisions.
5. Inspect the exact highlighted region on the rendered PDF page on the right, enter a concise engineering rationale, and click **Verify**. Clio writes an immutable, SHA-256 hash-chained record into `audit_verifications` (protected by SQLite append-only triggers).

![Clio Engineering Workbench showing verified MOV-101A-FO traceability, open Export menu, hash-chained verification history, and highlighted NUREG/CR-6928 Rev 2 PDF page](screenshots/11-workbench-verified-export.png)

---

### Workflow B — Automatic Stale-Basis Drift Detection & Cross-Revision Diffing
When a governing reference updates—for example, `NUREG-CR-6928_Rev1.pdf` is superseded by `NUREG-CR-6928_Rev2.pdf`, or `TechSpec_3.8.1_Rev12.pdf` is superseded by `Rev 14`:

1. Clio's supersession hook automatically marks every downstream SAPHIRE `BasicEvent`, `FaultTree`, or `HumanErrorEvent` whose cited span came from the older revision as **`SUPERSEDED_BY_DOC_UPDATE`** and appends a system drift record to the hash-chained audit ledger.
2. Affected events immediately surface under the **Stale** filter in the Workbench tree.
3. Expanding **Compare revisions** inline runs Clio's deterministic section-aligned diff engine (no LLM), extracting exact quantitative deltas—such as `7.94E-04 /d → 1.09E-03 /d` or `31 days → 60 days`—alongside unified section diff lines.

![Clio Engineering Workbench showing automatic stale revision warning on AFW-MDP-A-FS with expanded inline Compare revisions numeric delta 7.94E-04 /d to 1.09E-03 /d and Rev 1 PDF highlight](screenshots/10-workbench-stale-diff.png)

---

### Workflow C — How **Find** and **Ask** Assist Licensing & 10 CFR 50.59 / 50.69 Reviews
**Find** and **Ask** work across the exact same indexed corpus, PRA entities, and revision lineage as the Workbench:

- **Find (No LLM Required):** Multi-column FTS5 v4 boosts exact regulatory citations (`10 CFR 50.59(c)(2)`, `NUREG/CR-6928`, `SR 3.8.1.2`) and equipment tags (`MOV-101A`, `EDG-1B`) alongside dense vector retrieval and local cross-encoder reranking. Active document revisions are returned by default; superseded revisions are clearly labeled.
- **Ask (Citation-Locked Synthesis):** When paired with a local model (Ollama, llama.cpp, or internal vLLM), every `[Source N]` citation binds to a deterministic `citation_id`, document SHA-256 hash, and PDF coordinate span. After generation, Clio's deterministic code checker (`services/answer_check.py`, no second LLM) verifies figures, units, identifiers, quotes, numeric bounds, and negation polarity—quietly tagging any uncited claim that asserts unbacked specifics inline as `[Unverified Synthesis]`.
- **10 CFR 50.59 / 50.69 Change-Impact Screening:** Call `POST /api/workbench/change-impact` (or the `evaluate_change_impact` MCP tool) with a proposed modification description and target system tags (e.g., `["AFW", "MOV-101A"]`). Clio cross-references Technical Specifications, UFSAR commitments, and linked PRA basic events to produce a structured, citation-backed draft against the eight `10 CFR 50.59(c)(2)` screening criteria for engineer review.

---

### Workflow D — Audit-Ready Verification Bundles (Peer Review & NRC RAIs)
From the Workbench header (**Export**) or via `GET /api/workbench/pra/{project_id}/entities/{native_id}/bundle?format=json|md|pdf`, engineers export a self-contained **`clio.evidence-packet.v2`** package in three formats:

- **Verification PDF (`.pdf`):** Pure-Python offline PDF 1.4 generated with zero external binaries or network calls, stamped with the bundle's SHA-256 integrity digest on every page.
- **Markdown (`.md`):** Clean plain-text record ready for calculation packages, peer-review comment trackers, or version control.
- **Signed JSON (`.json`):** Canonical SHA-256-sealed bundle carrying entity parameters, linked citations with document hashes and verbatim excerpts, model/prompt versions, and the hash-chained reviewer sign-off ledger. Any post-export edit fails verification via `python scripts/evidence_packet.py verify bundle.json`.

---

## 4. Programmatic & Agent Integration (MCP + Enclave Classification Ceilings)

External engineering tools and internal AI agents connect to Clio over `/mcp` using scoped, revocable personal access tokens. Inside an air-gapped enclave, administrators can mint `enclave_trusted` tokens bounded by a 4-tier classification ceiling (`PUBLIC` < `PROPRIETARY` < `EXPORT_CONTROLLED_810` < `SAFEGUARDS`) enforced at SQL pre-filter time—so a tool or agent can never retrieve passages above its authorized tier.

| MCP Tool | Purpose |
|---|---|
| `search_evidence` | Hybrid lexical + semantic + reranked search filtered by `doc_types`, `active_revision_only`, and `classification_ceiling`, returning deterministic `citation_id`s and document SHA-256 hashes. |
| `lookup_pra_entity_basis` | Given a SAPHIRE `project_id` and `entity_id`, returns entity parameters, importance metrics, linked documentary basis passages, and stale-revision warnings. |
| `propose_basis_citations` | Runs hybrid candidate discovery for an unlinked SAPHIRE basic event, component tag, or failure mode for engineer review. |
| `compare_document_revisions` | Section-aligned cross-revision diff with quantitative/surveillance-interval deltas across two document IDs or a document family. |
| `evaluate_change_impact` | Cross-references a proposed plant or procedure change against Tech Specs, UFSAR commitments, and linked PRA entities (10 CFR 50.59 / 50.69 draft). |
| `record_verified_trace` | Writes an immutable, hash-chained human verification record (requires a write-enabled token). |

---

## 5. Running Offline on a Restricted Workstation (Preloaded BGE GPU Image)

For work PCs or enclaves that **cannot reach HuggingFace or download embedding models**, use Clio's prebuilt **BGE GPU** image (`ghcr.io/jordanboyce/clio:bge-gpu`). It ships with `BAAI/bge-small-en-v1.5`, the cross-encoder reranker, and CUDA 12 GPU acceleration already baked into `/opt/clio/models/fastembed` and `/opt/hf-cache`.

```bash
# 1. Pull (or docker load from transfer media) the preloaded BGE GPU image
docker pull ghcr.io/jordanboyce/clio:bge-gpu

# 2. Start in strict zero-egress air-gap mode with PRA enabled
docker compose -f docker-compose.airgap.yml -f docker-compose.gpu.yml up -d
```

What `docker-compose.airgap.yml` enforces automatically:
- **`CLIO_AIRGAP_MODE=true`** — activates Clio's fail-closed outbound socket egress guard (`services/airgap.py`), locking `OFFLINE_MODE=1`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, and telemetry opt-outs, and exposing live posture checks at `GET /api/workbench/airgap/status`.
- **Internal-only enclave network (`internal: true`)** — optional local `ollama` sidecar runs with zero external network route.
- **Supply-chain provenance** — verify GHCR image signatures and SPDX SBOMs with `bash scripts/verify_image.sh`, or generate an offline CycloneDX 1.5 SBOM + transfer manifest with `scripts/build_airgap_bundle.sh`.

For desktop deep-linking from SAPHIRE 8/9 (`clio://pra/<project>/event/<basic_event_id>`), see [scripts/saphire_bridge/README.md](../scripts/saphire_bridge/README.md). For general PRA file format coverage and air-gap operations, see [PRA.md](PRA.md) and [AIRGAP.md](AIRGAP.md).
