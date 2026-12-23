# Clio for Nuclear Utilities, Advanced Reactor Startups & NRC/SAPHIRE Workflows

> **Who this is for:** Operating nuclear utilities, advanced reactor / SMR
> startups, licensing and safety-analysis engineers, PRA analysts, QA/NQA-1
> reviewers, and IT security teams who need a **local, zero-egress,
> citation-locked evidence engine** that runs on a single workstation or inside
> an air-gapped enclave.

---

## 1. Why Nuclear Utilities & Startups Use Clio

Nuclear engineering organizations—whether operating a multi-unit commercial
fleet or licensing a first-of-a-kind SMR/microreactor under **10 CFR Part 50,
Part 52, or Part 53**—run on documentary evidence:

- Every licensing commitment, modification screening, calculation assumption,
  vendor dedication package, and NRC **Request for Additional Information
  (RAI)** response must trace to an exact, active document revision.
- Critical technical facts live scattered across **UFSAR/PSAR/FSAR chapters**,
  **Technical Specifications (LCOs & SRs)**, **Design Basis Documents
  (DBDs)**, **Topical Reports**, **calculation notes**, **Condition Reports
  (CAP)**, **Licensee Event Reports (LERs)**, **NUREGs**, **Regulatory Guides**,
  **ADAMS submittals**, and **PRA models**.
- Standard AI chat tools fail in regulated engineering because they paraphrase
  without proof, mix superseded revisions with active ones, cannot enforce
  `10 CFR 810` / proprietary boundaries, and send sensitive plant or design
  data to external clouds.

**Clio is an open-source (MIT), air-gapped Engineering & Regulatory Evidence
Engine** built to solve that exact problem across the whole engineering
organization—not just PRA:

- **Find (No LLM required):** Identifier- and revision-aware hybrid search
  (FTS5 v4 + local vectors + cross-encoder reranking) that boosts exact
  regulatory citations (`10 CFR 50.59(c)(2)`, `UFSAR 6.3.2.1`, `SR 3.8.1.2`,
  `NUREG/CR-6928`) and plant/equipment tags (`MOV-101A`, `EDG-1B`), defaults to
  active revisions, and respects 4-tier classification ceilings.
- **Ask (Citation-locked synthesis):** Grounded answers via local models
  (Ollama, built-in `llama.cpp`, or on-prem vLLM) where every `[Source N]`
  binds to a deterministic `citation_id`, document SHA-256 hash, and PDF page
  bounding box. Deterministic code (not a second LLM) checks figures, units,
  identifiers, quotes, bounds, and polarity—tagging any unbacked sentence
  inline as `[Unverified Synthesis]`.
- **Revision Lineage & Quantitative Diffing:** Tracks document families,
  revisions (`Rev 12` → `Rev 14`), and SHA-256 hashes, computes section-aligned
  diffs with quantitative deltas (`31 days → 60 days`, `7.94E-04 /d →
  1.09E-03 /d`), and flags downstream links the moment an upstream source is
  superseded.
- **Immutable Audit Bundles:** Exports any Q&A session, screening draft, or
  verified entity basis as a SHA-256-sealed **`clio.evidence-packet.v2`**
  package in signed JSON, Markdown, or pure-Python offline PDF.

> **Clean-room architecture:** Clio keeps a strict boundary between **Clio
> Core** (domain-agnostic retrieval, citation spans, revision lineage,
> classification ceilings, and hash-chained audit records) and pluggable domain
> adapters (`adapters/regulatory_nrc/` and `adapters/pra_saphire/`). Zero
> proprietary plant, vendor, or agency data is hardcoded in Clio.

---

## 2. High-Value Use Cases for Operating Utilities

| Workflow | What You Index in Clio | How Clio Helps Day to Day |
|---|---|---|
| **10 CFR 50.59 / 50.54 / 72.48 Change Screenings & LARs** | UFSAR, Technical Specifications & Bases, Design Basis Documents (DBDs), Engineering Change Packages (ECPs), licensing commitments. | Cross-reference proposed plant or procedure modifications against Tech Specs, UFSAR commitments, and affected PRA events (`evaluate_change_impact`), producing a citation-backed draft against the eight `50.59(c)(2)` criteria with zero uncited claims. |
| **Corrective Action Program (CAP) & Operating Experience (OpE)** | Historical Condition Reports (CRs), Licensee Event Reports (LERs), Root Cause Evaluations (RCEs), NRC Information Notices & Generic Letters. | Search across decades of CRs/LERs by exact component tag (`MOV-101A`, `EDG-1B`) or failure mode to spot recurring degradation and verify prior corrective actions in seconds. |
| **Tech Spec & Procedure Revision Impact** | Controlled procedure sets, Tech Spec revisions (`Rev 12` vs `Rev 14`), surveillance test procedures. | Run deterministic section-aligned diffs (`compare_document_revisions`) to surface exact surveillance interval or setpoint deltas (`31 days → 60 days`) and immediately see every downstream record citing the old revision. |
| **NQA-1 Quality Assurance, Audits & Commercial Grade Dedication (CGD)** | Vendor qualification reports, procurement specs, ASME Section III/XI code references, NUPIC audit records, calc packages. | Export tamper-evident, SHA-256-sealed JSON/Markdown/PDF verification bundles containing exact source hashes, quoted excerpts, and append-only reviewer sign-off history. |
| **PRA Living-Model Traceability (Optional Pillar)** | SAPHIRE 8 (MAR-D), SAPHIRE 9 (`.saph` SQLite), Open-PSA MEF, OpenPRA JSON, NUREG/CR-6928, SPAR-H, plant PRA calc notes. | Link Basic Events, Fault Trees, CCF groups, and HRA events directly to exact PDF tables, detect stale assumptions automatically when references update, and export ASME/ANS PRA Standard peer-review basis packages. |

---

## 3. High-Value Use Cases for Advanced Reactor & SMR Startups

Small, fast-moving reactor teams face the same NRC rigor as large utilities
with a fraction of the headcount and rapidly evolving design revisions:

- **PSAR / FSAR / Topical Report Authoring & Consistency:** Index evolving
  design specifications, safety analysis chapters, and engineering calc notes
  (RELAP5, MELCOR, SCALE, MCNP, structural/thermal calcs) in one local
  collection. Whenever an upstream design parameter or calc note moves from
  `Rev 1` to `Rev 2`, Clio catches stale downstream citations and shows the
  exact numeric delta instead of letting outdated numbers slip into a submittal.
- **Fast, Defensible NRC RAI Responses:** Index your submitted application,
  Topical Reports, supporting calculations, and prior NRC Safety Evaluation
  Reports (SERs). Use **Find** and **Ask** to draft RAI responses where every
  figure and regulatory citation is code-checked against the exact active
  source passage before review.
- **ADAMS & Regulatory Precedent Research:** Index public NUREGs, Regulatory
  Guides, Standard Review Plan (NUREG-0800) sections, SECY papers, and public
  ADAMS dockets locally so licensing engineers can compare precedent across
  Part 50, Part 52, and Part 53 without leaking proprietary questions to
  external SaaS tools.
- **Export-Control & Proprietary Isolation Built In:** Tag collections and
  documents at ingest with 4-tier classification markings (`PUBLIC`,
  `PROPRIETARY`, `EXPORT_CONTROLLED_810`, `SAFEGUARDS`). Scoped MCP tokens
  enforce classification ceilings at SQL pre-filter time so internal coding or
  engineering agents never cross access boundaries.
- **Zero-Procurement Workstation or Enclave Deployment:** No cloud subscription,
  no telemetry, no vendor lock-in. Pull a single preloaded GPU container
  (`ghcr.io/jordanboyce/clio:bge-gpu`) and run completely air-gapped on day one.

---

## 4. Deep Dive: Pairing Clio with NRC Tools & SAPHIRE (8 & 9)

For teams maintaining quantitative PRA models alongside their licensing basis,
Clio integrates directly with the NRC and industry PRA ecosystem—without
replacing SAPHIRE or re-quantifying your models:

| Tool / Source | How It Connects to Clio | What You Get |
|---|---|---|
| **SAPHIRE 8** (MAR-D exports) | Drop `.zip` or individual `.FTL`, `.BEI`, `.BED`, `.BEA`, `.BEG`, `.BEH`, `.ETL`, `.END`, `.CSD`, `.FTC`, `.SQC`, `.ESC` files into a collection (`ENABLE_PRA=true`). | Full fault/event tree indexing, CCF groups, HRA events, importance snapshots (FV/RAW/RRW/Birnbaum), and canonical linkable PRA entities in the Engineering Workbench. |
| **SAPHIRE 9** (`.saph` SQLite projects) | Open `.saph` (and `.saphire`/`.sqlite`/`.sqlite3`/`.db`) project databases strictly read-only (`mode=ro`, `PRAGMA query_only = ON`), with optional `CLIO_SAPHIRE9_SCHEMA_MAP` override. | **8 → 9 upgrade-safe lineage:** canonical IDs (`pra:{project_id}:{entity_type}:{native_id}`) stay identical across a SAPHIRE 8 MAR-D → SAPHIRE 9 `.saph` upgrade, so existing `ENGINEER_VERIFIED` links and audit sign-offs survive intact. |
| **SPAR / INL PRA Models** | Import MAR-D, Open-PSA MEF (`.xml`, `.opsa`, `.mef`), or **OpenPRA JSON** (`openpra-exchange.v1`) alongside plant UFSAR and NUREG references. | Cross-reference SPAR basic events, sequences, and risk-significant cut sets directly against licensing commitments and NRC guidance. |
| **NUREG/CR-6928, RADS, SPAR-H (NUREG/CR-6883)** | Ingest reference PDFs into the same collection. Clio extracts page coordinates (`pdfplumber` word bounding boxes), section paths, and regulatory/equipment tags. | Exact visual highlighting of parameter tables (e.g., motor-driven pump fail-to-start mean, Beta/Lognormal parameters, PSF multipliers) right beside the PRA event. |
| **CAFTA, RiskSpectrum, XFTA, SCRAM** | Export to Open-PSA MEF (`.xml`) or MAR-D (`caf2sap`) and ingest into Clio. | Identical Engineering Workbench traceability, MCP tool access, and verification bundle export. |
| **SAPHIRE Desktop UI & Engineering Agents** | Register the lightweight `clio://` URI protocol (`scripts/saphire_bridge/`) or connect internal agents over MCP (`/mcp`). | Click a deep link (`clio://pra/DEMO-PWR/event/AFW-MDP-A-FS`) to focus an open Clio Workbench tab via WebSocket (`WS /api/workbench/ws`), or query verified evidence over MCP. |

### Live Engineering Workbench Views

**Verified Basis, Hash-Chained Sign-Off & Bundle Export (`MOV-101A-FO`):**
Link any PRA event to its active source PDF, inspect the highlighted coordinate
region on the original page, sign off into the append-only SHA-256 ledger, and
export signed JSON, Markdown, or offline Verification PDFs.

![Clio Engineering Workbench showing verified MOV-101A-FO traceability, open Export menu, hash-chained verification history, and highlighted NUREG/CR-6928 Rev 2 PDF page](screenshots/11-workbench-verified-export.png)

**Automatic Stale-Basis Drift Detection & Inline Cross-Revision Diff (`AFW-MDP-A-FS`):**
When `NUREG-CR-6928_Rev1.pdf` is superseded by `Rev 2`, Clio automatically
flags affected PRA entities as **Stale** and expands the deterministic
`7.94E-04 /d → 1.09E-03 /d` numeric delta and section diff inline.

![Clio Engineering Workbench showing automatic stale revision warning on AFW-MDP-A-FS with expanded inline Compare revisions numeric delta 7.94E-04 /d to 1.09E-03 /d and Rev 1 PDF highlight](screenshots/10-workbench-stale-diff.png)

---

## 5. Programmatic & Agent Integration (MCP + Enclave Classification Ceilings)

External engineering tools, IDE coding assistants, and internal AI workflows
connect over `/mcp` using scoped, revocable personal access tokens. Inside an
enclave, administrators can mint `enclave_trusted` tokens bounded by a 4-tier
classification ceiling (`PUBLIC` < `PROPRIETARY` < `EXPORT_CONTROLLED_810` <
`SAFEGUARDS`) enforced at SQL pre-filter time.

| MCP Tool | Scope | Purpose |
|---|---|---|
| `search_evidence` | Core (all orgs) | Hybrid lexical + semantic + reranked search filtered by `doc_types`, `active_revision_only`, and `classification_ceiling`, returning deterministic `citation_id`s and document SHA-256 hashes. |
| `compare_document_revisions` | Core (all orgs) | Section-aligned cross-revision diff with quantitative/surveillance-interval deltas across two document IDs or a document family. |
| `record_verified_trace` | Core (all orgs) | Writes an immutable, hash-chained human verification record (requires a write-enabled token). |
| `evaluate_change_impact` | Engineering / PRA | Cross-references a proposed plant or procedure change against Tech Specs, UFSAR commitments, and linked PRA entities (10 CFR 50.59 / 50.69 draft). |
| `lookup_pra_entity_basis` | PRA (`ENABLE_PRA`) | Returns entity parameters, importance metrics, linked documentary basis passages, and stale-revision warnings for a SAPHIRE/MEF/OpenPRA entity. |
| `propose_basis_citations` | PRA (`ENABLE_PRA`) | Runs hybrid candidate discovery for an unlinked basic event, component tag, or failure mode for engineer review. |

---

## 6. Running Offline on a Restricted Workstation (Preloaded BGE GPU Image)

For work PCs or enclaves that **cannot reach HuggingFace or download embedding
models**, use Clio's prebuilt **BGE GPU** image
(`ghcr.io/jordanboyce/clio:bge-gpu`). It ships with `BAAI/bge-small-en-v1.5`,
the cross-encoder reranker, and CUDA 12 GPU acceleration baked into
`/opt/clio/models/fastembed` and `/opt/hf-cache`.

```bash
# 1. Pull (or docker load from transfer media) the preloaded BGE GPU image
docker pull ghcr.io/jordanboyce/clio:bge-gpu

# 2. Start in strict zero-egress air-gap mode
docker compose -f docker-compose.airgap.yml -f docker-compose.gpu.yml up -d
```

What `docker-compose.airgap.yml` enforces automatically:
- **`CLIO_AIRGAP_MODE=true`** — activates Clio's fail-closed outbound socket
  egress guard (`services/airgap.py`), locking `OFFLINE_MODE=1`,
  `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, and telemetry opt-outs, with
  live readiness reported at `GET /api/workbench/airgap/status`.
- **Internal-only enclave network (`internal: true`)** — optional local
  `ollama` sidecar runs with zero external network route.
- **Supply-chain provenance** — verify GHCR Cosign signatures and OCI SPDX
  SBOMs with `bash scripts/verify_image.sh`, or build a verifiable offline
  CycloneDX 1.5 SBOM + transfer bundle with `scripts/build_airgap_bundle.sh`.

For desktop deep-linking from SAPHIRE 8/9 (`clio://pra/<project>/event/<basic_event_id>`),
see [scripts/saphire_bridge/README.md](../scripts/saphire_bridge/README.md).
For PRA file format details and air-gap operations, see [PRA.md](PRA.md) and
[AIRGAP.md](AIRGAP.md).
