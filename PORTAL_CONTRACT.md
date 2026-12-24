# Clio `.clio-pack` v2 & Research Showcase Portal Contract

> **Format:** `clio-pack/2` (`schema_version: "2.0"`)  
> **Upstream Producer:** `clio` (`services/clio_pack.py`, `scripts/export_pack.py`, `adapters/research_portfolio/`)  
> **Downstream Consumer:** Research Showcase Portal (e.g., DOE LWRS Plant Optimization Intelligence Platform) & Read-Only Pathway MCP Server

This document is the authoritative integration contract between **Clio** (upstream authoring, verification, hybrid-RAG, and ceiling-gated bundle compiler) and the separate **Research Showcase Portal** repository. A Portal deployment mounts a verified `.clio-pack` **read-only** with **zero re-indexing on deploy**, hot-swaps new releases atomically, and powers four signature, non-generic AI experiences.

---

## 1. `.clio-pack` v2 Archive Layout

A `.clio-pack` file is a deterministic ZIP archive (unpackable onto read-only disk or object-synced into a versioned release directory):

```text
<slug>-<ceiling>-v<semver>.clio-pack
├── manifest.json                               # Version, ceiling, embedding fingerprint, counts, diff_from_previous
├── security_attestation.json                   # Leakage Pre-Flight report + SHA-256 file inventory + HMAC-SHA256 signature
├── bundle.db                                   # Pre-indexed read-only SQLite (journal_mode=DELETE, VACUUM + ANALYZE)
├── assets/
│   └── sha256/<ab>/<sha256>.<ext>              # Content-addressed permitted source documents (PDFs)
├── previews/
│   └── sha256/<doc_sha256>/page_<n>.png        # Pre-rendered PDF page previews for permitted PDFs
└── figures/
    └── sha256/<ab>/<sha256>.<ext>              # Content-addressed extracted tables/figures for permitted docs
```

### Access Ceiling Lattice (Hard Compiler Gate)

Every `.clio-pack` is compiled with an explicit `--ceiling` from Clio's 5-tier lattice:

| Rank | Access Tier | Intended Audience |
|---:|---|---|
| 0 | `PUBLIC_RELEASED` | External public Research Showcase Portal |
| 1 | `LAB_INTERNAL` | National-lab internal portal (includes working drafts & internal notes) |
| 2 | `UTILITY_PARTNER_PROPRIETARY` | Utility Consortium / partner portal |
| 3 | `OUO_CUI` | Controlled agency / Official Use Only enclave |
| 4 | `EXPORT_CONTROLLED` | 10 CFR 810 / ITAR / EAR restricted air-gapped enclave |

**Public Portal Guarantee (`ceiling = "PUBLIC_RELEASED"`):**
- Zero documents, chunks, vectors, FTS5 rows, citation spans, assets, or filenames above `PUBLIC_RELEASED` exist anywhere in `bundle.db`, `manifest.json`, or the archive.
- `research_milestones.internal_notes` is always `""` and `internal_document_ids_json` is always `"[]"`.
- Public milestones backed by internal working reports carry `has_internal_backing = 1`, `consortium_available = 1`, an approved `public_summary`, and permitted `public_evidence_links_json`.

---

## 2. `bundle.db` SQLite Schema Specification

`bundle.db` is finalized with `PRAGMA journal_mode = DELETE`, `ANALYZE`, and `VACUUM`, allowing the Portal to open it cleanly in immutable read-only mode (`file:/path/to/bundle.db?mode=ro&immutable=1`) with zero `-wal`/`-shm` sidecars.

```sql
-- Pack metadata & embedding fingerprint
CREATE TABLE pack_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Permitted documents with SHA-256 integrity, revision lineage, and asset pointers
CREATE TABLE documents (
    document_id        TEXT PRIMARY KEY,
    filename           TEXT NOT NULL,
    title              TEXT DEFAULT NULL,
    source_format      TEXT DEFAULT NULL,
    num_pages          INTEGER NOT NULL DEFAULT 0,
    num_chunks         INTEGER NOT NULL DEFAULT 0,
    content_sha256     TEXT NOT NULL,
    access_tier        TEXT NOT NULL,
    doc_family_id      TEXT DEFAULT NULL,
    doc_type           TEXT NOT NULL DEFAULT 'general',
    revision_label     TEXT DEFAULT NULL,
    revision_ordinal   INTEGER NOT NULL DEFAULT 1,
    supersedes_doc_id  TEXT DEFAULT NULL,
    superseded_by      TEXT DEFAULT NULL,
    is_active          INTEGER NOT NULL DEFAULT 1,
    public_url         TEXT DEFAULT NULL,
    asset_sha256       TEXT DEFAULT NULL,
    asset_relpath      TEXT DEFAULT NULL,
    preview_pages_json TEXT NOT NULL DEFAULT '[]',
    upload_timestamp   TEXT DEFAULT NULL
);

CREATE TABLE document_revisions (
    document_id       TEXT PRIMARY KEY,
    doc_family_id     TEXT NOT NULL,
    doc_type          TEXT NOT NULL DEFAULT 'general',
    revision_label    TEXT NOT NULL,
    revision_ordinal  INTEGER NOT NULL DEFAULT 1,
    effective_date    TEXT DEFAULT NULL,
    supersedes_doc_id TEXT DEFAULT NULL,
    content_sha256    TEXT NOT NULL,
    is_active         INTEGER NOT NULL DEFAULT 1,
    access_tier       TEXT NOT NULL,
    metadata_json     TEXT NOT NULL DEFAULT '{}'
);

-- Passages with inline PDF coordinate / citation span pointers
CREATE TABLE chunks (
    id                  INTEGER PRIMARY KEY,
    chunk_id            TEXT UNIQUE NOT NULL,
    document_id         TEXT NOT NULL,
    filename            TEXT NOT NULL,
    page_number         INTEGER NOT NULL,
    chunk_index         INTEGER NOT NULL,
    text                TEXT NOT NULL,
    access_tier         TEXT NOT NULL,
    source_format       TEXT DEFAULT NULL,
    citation_span_id    TEXT DEFAULT NULL,
    section_path        TEXT DEFAULT NULL,
    block_type          TEXT NOT NULL DEFAULT 'paragraph',
    char_start          INTEGER DEFAULT NULL,
    char_end            INTEGER DEFAULT NULL,
    bbox_json           TEXT DEFAULT NULL,
    extracted_tags_json TEXT NOT NULL DEFAULT '[]'
);

-- Pre-tokenized FTS5 lexical index (rowid == chunks.id)
-- Column weights matching Clio Core v4: text=1.0, section_tokens=2.0, identifier_tokens=3.0
CREATE VIRTUAL TABLE chunks_fts
USING fts5(text, section_tokens, identifier_tokens, tokenize='unicode61');

-- Portable L2-normalized little-endian IEEE 754 float32 embeddings (zero FAISS dependency)
CREATE TABLE chunk_vectors (
    chunk_id    TEXT PRIMARY KEY,
    chunk_rowid INTEGER UNIQUE NOT NULL,
    dim         INTEGER NOT NULL,
    dtype       TEXT NOT NULL DEFAULT 'float32',
    norm        REAL NOT NULL DEFAULT 1.0,
    vector      BLOB NOT NULL
);

-- Exact PDF page / char-offset / bounding-box citation spans
CREATE TABLE citation_spans (
    citation_id         TEXT PRIMARY KEY,
    document_id         TEXT NOT NULL,
    chunk_id            TEXT NOT NULL,
    doc_sha256          TEXT NOT NULL,
    page_number         INTEGER NOT NULL,
    section_path        TEXT DEFAULT NULL,
    block_type          TEXT NOT NULL DEFAULT 'paragraph',
    char_start          INTEGER NOT NULL,
    char_end            INTEGER NOT NULL,
    bbox_json           TEXT DEFAULT NULL,       -- JSON array: [{page, x0, y0, x1, y1, page_w, page_h}]
    extracted_tags_json TEXT NOT NULL DEFAULT '[]',
    excerpt_text        TEXT NOT NULL,
    excerpt_sha256      TEXT NOT NULL
);

CREATE TABLE bundle_assets (
    sha256      TEXT NOT NULL,
    relpath     TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,                   -- 'source_document' | 'page_preview' | 'figure'
    document_id TEXT NOT NULL,
    page_number INTEGER DEFAULT NULL,
    mime_type   TEXT NOT NULL,
    byte_size   INTEGER NOT NULL
);

-- Modular Research Portfolio & Cross-Report Synthesis Graph tables
CREATE TABLE portfolio_taxonomies (
    taxonomy_id TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    version     TEXT NOT NULL,
    is_active   INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE research_milestones (
    milestone_id               TEXT PRIMARY KEY,
    title                      TEXT NOT NULL,
    report_number              TEXT DEFAULT NULL,
    fiscal_year                INTEGER DEFAULT NULL,
    status                     TEXT NOT NULL,    -- 'PLANNED' | 'IN_PROGRESS' | 'PILOTED' | 'PUBLISHED'
    transformation_horizon     TEXT DEFAULT NULL,-- e.g. 'NEAR_TERM' | 'HORIZON_2028' | 'HORIZON_2035'
    research_pillar            TEXT DEFAULT NULL,
    plant_function             TEXT DEFAULT NULL,
    trl_level                  INTEGER DEFAULT NULL,
    utility_partners_json      TEXT NOT NULL DEFAULT '[]',
    pi_authors_json            TEXT NOT NULL DEFAULT '[]',
    access_tier                TEXT NOT NULL,
    internal_notes             TEXT NOT NULL DEFAULT '',
    internal_document_ids_json TEXT NOT NULL DEFAULT '[]',
    public_summary             TEXT NOT NULL DEFAULT '',
    public_summary_approved    INTEGER NOT NULL DEFAULT 0,
    public_summary_approved_by TEXT DEFAULT NULL,
    public_summary_approved_at TEXT DEFAULT NULL,
    public_evidence_links_json TEXT NOT NULL DEFAULT '[]',
    has_internal_backing       INTEGER NOT NULL DEFAULT 0,
    consortium_available       INTEGER NOT NULL DEFAULT 0,
    metadata_json              TEXT NOT NULL DEFAULT '{}',
    created_at                 TEXT NOT NULL,
    updated_at                 TEXT NOT NULL
);

CREATE TABLE milestone_deliverables (
    deliverable_id   TEXT PRIMARY KEY,
    milestone_id     TEXT NOT NULL,
    document_id      TEXT DEFAULT NULL,
    report_number    TEXT DEFAULT NULL,
    title            TEXT NOT NULL,
    deliverable_type TEXT NOT NULL,
    fiscal_year      INTEGER DEFAULT NULL,
    status           TEXT NOT NULL,
    access_tier      TEXT NOT NULL,
    public_url       TEXT DEFAULT NULL
);

CREATE TABLE milestone_value_metrics (
    metric_id           TEXT PRIMARY KEY,
    milestone_id        TEXT NOT NULL,
    metric_category     TEXT NOT NULL,
    label               TEXT NOT NULL,
    value_numeric       REAL DEFAULT NULL,
    unit                TEXT DEFAULT NULL,
    value_display       TEXT NOT NULL,
    baseline_context    TEXT NOT NULL DEFAULT '',
    citation_span_id    TEXT NOT NULL,
    document_id         TEXT NOT NULL,
    access_tier         TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    verified_by         TEXT DEFAULT NULL,
    verified_at         TEXT DEFAULT NULL
);

CREATE TABLE milestone_persona_briefs (
    brief_id            TEXT PRIMARY KEY,
    milestone_id        TEXT NOT NULL,
    persona             TEXT NOT NULL,           -- 'UTILITY_EXECUTIVE' | 'PLANT_ENGINEER' | 'REGULATORY_REVIEWER'
    headline            TEXT NOT NULL,
    summary_markdown    TEXT NOT NULL,
    claims_json         TEXT NOT NULL DEFAULT '[]',
    access_tier         TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    verified_by         TEXT DEFAULT NULL,
    verified_at         TEXT DEFAULT NULL,
    model_fingerprint   TEXT DEFAULT NULL,
    UNIQUE (milestone_id, persona)
);

CREATE TABLE milestone_graph_edges (
    edge_id                TEXT PRIMARY KEY,
    source_milestone_id    TEXT NOT NULL,
    target_milestone_id    TEXT NOT NULL,
    edge_type              TEXT NOT NULL,        -- 'FEEDS_INTO' | 'PREREQUISITE_FOR' | 'PILOTS' | 'SUPERSEDES' | 'EXTENDS' | 'ENABLES_HORIZON'
    rationale              TEXT NOT NULL DEFAULT '',
    citation_span_ids_json TEXT NOT NULL DEFAULT '[]',
    access_tier            TEXT NOT NULL,
    verification_status    TEXT NOT NULL,
    verified_by            TEXT DEFAULT NULL,
    verified_at            TEXT DEFAULT NULL
);

CREATE TABLE capability_matrix_entries (
    entry_id               TEXT PRIMARY KEY,
    plant_problem          TEXT NOT NULL,
    plant_function         TEXT DEFAULT NULL,
    research_pillar        TEXT DEFAULT NULL,
    milestone_id           TEXT DEFAULT NULL,
    pilot_sites_json       TEXT NOT NULL DEFAULT '[]',
    maturity_stage         TEXT NOT NULL,        -- 'CONCEPT' | 'PROTOTYPE_DEVELOPMENT' | 'VALIDATED_METHODOLOGY' | 'UTILITY_PILOTED' | 'RESEARCH_GAP'
    trl_level              INTEGER DEFAULT NULL,
    open_gaps_json         TEXT NOT NULL DEFAULT '[]',
    citation_span_ids_json TEXT NOT NULL DEFAULT '[]',
    access_tier            TEXT NOT NULL,
    verification_status    TEXT NOT NULL,
    verified_by            TEXT DEFAULT NULL,
    verified_at            TEXT DEFAULT NULL
);
```

---

## 3. `manifest.json` & `security_attestation.json` Contract

### `manifest.json`
```json
{
  "format": "clio-pack/2",
  "schema_version": "2.0",
  "bundle_version": "2.1.0",
  "exported_at": "2026-12-23T21:00:00+00:00",
  "exported_by": "release-engineer",
  "clio_version": "4.0.0",
  "ceiling": "PUBLIC_RELEASED",
  "collection": { "id": "lwrs-opt", "name": "LWRS Plant Optimization", "description": "..." },
  "embedding": {
    "model": "BAAI/bge-small-en-v1.5",
    "provider": "local",
    "signature": "local::BAAI/bge-small-en-v1.5",
    "dimension": 384,
    "normalization": "l2",
    "metric": "inner_product",
    "vector_dtype": "float32",
    "fts_tokenizer_version": 4,
    "fts_weights": { "text": 1.0, "section_tokens": 2.0, "identifier_tokens": 3.0 }
  },
  "counts": {
    "documents": 42,
    "excluded_documents": 18,
    "chunks": 6120,
    "excluded_chunks": 2410,
    "vectors": 6120,
    "citation_spans": 6120,
    "milestones": 24,
    "excluded_milestones": 7,
    "assets": 185
  },
  "diff_from_previous": {
    "previous_bundle_version": "2.0.0",
    "previous_exported_at": "2026-09-01T15:00:00+00:00",
    "human_summary": "+3 milestone(s) added; 1 report(s) newly superseded; 14 citation(s) invalidated",
    "documents": { "added": [], "removed": [], "newly_superseded": [] },
    "milestones": { "added": [], "removed": [], "updated": [] },
    "invalidated_citations": []
  }
}
```

### Atomic Read-Only Mount & Hot-Swap Protocol (Zero Downtime)

The Portal MUST NEVER mutate a live `bundle.db` or serve an unverified `.clio-pack`:

1. **Stage:** Unpack incoming `<release>.clio-pack` into `/data/packs/releases/<bundle_version>-<sha8>/`.
2. **Verify Attestation (Mandatory Fail-Closed Gate):**
   - Check `security_attestation.json` exists and `payload.ceiling === PORTAL_REQUIRED_CEILING` (e.g., `PUBLIC_RELEASED` on public portals).
   - Recompute canonical JSON SHA-256 of `payload` and verify HMAC-SHA256 against `CLIO_PACK_SIGNING_KEY` (`require_signed=true` in production).
   - Verify every file's byte length and SHA-256 matches `payload.files` and zero extra files exist.
   - Verify `manifest.embedding.signature` matches the Portal's configured query embedder!
3. **Warm Read-Only Handle:** Open `bundle.db` via `?mode=ro&immutable=1`, preload `chunk_vectors` into an in-memory `Float32Array` matrix (`N × dim`), and run a quick smoke query (`SELECT COUNT(*) FROM chunks_fts`).
4. **Atomic Pointer Swap:** Atomically flip `/data/packs/current` symlink (`ln -sfn` via temp symlink + `rename(2)`) and swap the in-memory `PackRuntime` reference in the web server.
5. **Drain & Reap:** Keep previous `PackRuntime` open until in-flight requests drain (e.g., 10s grace period), then close its SQLite handle.

---

## 4. Reference Interfaces & Hybrid Search Helpers

### TypeScript Interfaces & `better-sqlite3` Query Helper

```ts
export type AccessTier =
  | "PUBLIC_RELEASED"
  | "LAB_INTERNAL"
  | "UTILITY_PARTNER_PROPRIETARY"
  | "OUO_CUI"
  | "EXPORT_CONTROLLED";

export type PersonaId = "UTILITY_EXECUTIVE" | "PLANT_ENGINEER" | "REGULATORY_REVIEWER";

export type TrustBadge =
  | "VERIFIED_CLAIM_LOCKED"
  | "GROUNDED_UNVERIFIED"
  | "STALE_SUPERSEDED"
  | "NUMERIC_MISMATCH"
  | "UNVERIFIED_SYNTHESIS";

export type CoverageLevel =
  | "HIGH_EVIDENCE_DENSITY"
  | "MODERATE_EVIDENCE"
  | "LOW_EVIDENCE"
  | "RESEARCH_GAP";

export interface PdfBBox {
  page: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  page_w: number;
  page_h: number;
}

export interface CitationSpan {
  citation_id: string;
  document_id: string;
  chunk_id: string;
  doc_sha256: string;
  page_number: number;
  section_path: string | null;
  block_type: string;
  char_start: number;
  char_end: number;
  bbox: PdfBBox[] | null;
  excerpt_text: string;
  asset_relpath: string | null;
  superseded_by: string | null;
}

export interface ClaimLockedStatement {
  claim_id: string;
  text: string;
  citation_span_ids: string[];
  trust_badge: TrustBadge;
  verification_status: string;
  verified_by?: string | null;
  stale_document_ids?: string[];
}

export interface ResearchMilestoneCard {
  milestone_id: string;
  title: string;
  report_number: string | null;
  fiscal_year: number | null;
  status: "PLANNED" | "IN_PROGRESS" | "PILOTED" | "PUBLISHED";
  transformation_horizon: string | null;
  research_pillar: string | null;
  plant_function: string | null;
  trl_level: number | null;
  utility_partners: string[];
  pi_authors: string[];
  access_tier: AccessTier;
  public_summary: string;
  public_evidence_links: Array<string | { citation_span_id?: string; document_id?: string }>;
  has_internal_backing: boolean;
  consortium_available: boolean;
  value_metrics: ValueMetric[];
  persona_briefs: Record<PersonaId, PersonaBrief | undefined>;
}

export interface ValueMetric {
  metric_id: string;
  milestone_id: string;
  metric_category: string;
  label: string;
  value_numeric: number | null;
  unit: string | null;
  value_display: string;
  baseline_context: string;
  citation_span_id: string;
  document_id: string;
  verification_status: string;
}

export interface PersonaBrief {
  brief_id: string;
  milestone_id: string;
  persona: PersonaId;
  headline: string;
  summary_markdown: string;
  claims: ClaimLockedStatement[];
  verification_status: string;
  verified_by: string | null;
}

export interface CoverageAssessment {
  level: CoverageLevel;
  confidence_score: number;
  label: string;
  is_research_gap: boolean;
  verified_document_count: number;
  top_score: number;
  research_gap: {
    is_gap: true;
    ceiling: AccessTier;
    query: string;
    headline: string;
    opportunity_summary: string;
    uncovered_terms: string[];
    closest_related_documents: Array<{ document_id: string; title: string; best_score: number }>;
  } | null;
}
```

#### TypeScript Zero-Reindex Hybrid Search Helper (`packEngine.ts`)

```ts
import Database from "better-sqlite3";

export class ClioPackEngine {
  private db: Database.Database;
  private chunkIds: string[] = [];
  private vectors: Float32Array = new Float32Array(0);
  private dim = 0;

  constructor(bundleDbPath: string) {
    this.db = new Database(bundleDbPath, { readonly: true, fileMustExist: true });
    this.loadVectors();
  }

  private loadVectors() {
    const rows = this.db
      .prepare("SELECT chunk_id, dim, vector FROM chunk_vectors ORDER BY chunk_rowid")
      .all() as Array<{ chunk_id: string; dim: number; vector: Buffer }>;
    if (!rows.length) return;
    this.dim = rows[0].dim;
    this.chunkIds = new Array(rows.length);
    this.vectors = new Float32Array(rows.length * this.dim);
    for (let i = 0; i < rows.length; i++) {
      this.chunkIds[i] = rows[i].chunk_id;
      const buf = rows[i].vector;
      const f32 = new Float32Array(buf.buffer, buf.byteOffset, this.dim);
      this.vectors.set(f32, i * this.dim);
    }
  }

  ftsSearch(tokens: string[], limit = 30): Map<string, number> {
    if (!tokens.length) return new Map();
    const matchExpr = tokens.slice(0, 24).map((t) => `"${t.replace(/"/g, "")}"`).join(" OR ");
    const rows = this.db
      .prepare(
        `SELECT c.chunk_id, bm25(chunks_fts, 1.0, 2.0, 3.0) AS rank_score
         FROM chunks_fts
         JOIN chunks c ON c.id = chunks_fts.rowid
         WHERE chunks_fts MATCH ?
         ORDER BY rank_score ASC
         LIMIT ?`
      )
      .all(matchExpr, limit) as Array<{ chunk_id: string; rank_score: number }>;

    const out = new Map<string, number>();
    let best = 0;
    for (const r of rows) {
      const s = Math.max(0, -r.rank_score);
      if (s > best) best = s;
      out.set(r.chunk_id, s);
    }
    if (best > 0) for (const [k, v] of out) out.set(k, v / best);
    return out;
  }

  denseSearch(queryVec: Float32Array, limit = 30): Map<string, number> {
    if (!this.dim || queryVec.length !== this.dim) return new Map();
    // L2-normalize query vector
    let norm = 0;
    for (let j = 0; j < this.dim; j++) norm += queryVec[j] * queryVec[j];
    norm = Math.sqrt(norm) || 1;
    const q = new Float32Array(this.dim);
    for (let j = 0; j < this.dim; j++) q[j] = queryVec[j] / norm;

    const scored: Array<[number, string]> = [];
    for (let i = 0; i < this.chunkIds.length; i++) {
      let dot = 0;
      const offset = i * this.dim;
      for (let j = 0; j < this.dim; j++) dot += this.vectors[offset + j] * q[j];
      if (dot > 0) scored.push([dot, this.chunkIds[i]]);
    }
    scored.sort((a, b) => b[0] - a[0]);
    return new Map(scored.slice(0, limit).map(([s, cid]) => [cid, s]));
  }

  hybridSearch(tokens: string[], queryVec: Float32Array | null, topK = 10, semanticWeight = 0.6) {
    const kw = this.ftsSearch(tokens, topK * 3);
    const sem = queryVec ? this.denseSearch(queryVec, topK * 3) : new Map<string, number>();
    const w = sem.size > 0 ? semanticWeight : 0;
    const union = new Set([...kw.keys(), ...sem.keys()]);
    const ranked = [...union]
      .map((cid) => ({
        chunk_id: cid,
        score: w * (sem.get(cid) ?? 0) + (1 - w) * (kw.get(cid) ?? 0),
        semantic_score: sem.get(cid) ?? 0,
        keyword_score: kw.get(cid) ?? 0,
      }))
      .sort((a, b) => b.score - a.score)
      .slice(0, topK);

    if (!ranked.length) return [];
    const placeholders = ranked.map(() => "?").join(",");
    const metaRows = this.db
      .prepare(
        `SELECT c.*, d.title, d.superseded_by, d.asset_relpath, d.content_sha256
         FROM chunks c JOIN documents d ON d.document_id = c.document_id
         WHERE c.chunk_id IN (${placeholders})`
      )
      .all(...ranked.map((r) => r.chunk_id)) as Array<Record<string, unknown>>;
    const byId = new Map(metaRows.map((r) => [String(r.chunk_id), r]));
    return ranked.map((r) => ({ ...byId.get(r.chunk_id), ...r }));
  }

  close() {
    this.db.close();
  }
}
```

### Python Reference Reader (`services/clio_pack_reader.py`)

Python consumers (e.g., FastAPI backends, SAPHIRE plugins, or MCP servers) can mount `.clio-pack` directly with [`ClioPackReader`](file:///home/antigravity/jordanboyce/clio/services/clio_pack_reader.py):

```python
from pathlib import Path
from services.clio_pack_reader import ClioPackReader

with ClioPackReader(
    Path("/data/packs/current"),
    verify_attestation=True,
    signing_key=os.environ["CLIO_PACK_SIGNING_KEY"],
    require_signed=True,
) as pack:
    # Zero-LLM Transformation Navigator
    cards = pack.list_navigator_milestones(
        plant_function="Operations",
        transformation_horizon="HORIZON_2028",
        persona="UTILITY_EXECUTIVE",
    )
    # Hybrid FTS5 + Float32 search + deterministic Research Gap scoring
    hits = pack.hybrid_search("automated operator rounds", query_vector=q_vec, top_k=8)
    # Exact PDF bbox evidence lookup
    span = pack.get_evidence_span(hits["results"][0]["citation_span_id"])
```

---

## 5. Signature AI UX Contracts (4 Non-Generic Experiences)

### Experience 1: Interactive 2028 / 2035 Transformation Navigator (Zero-LLM Instant Mode)

- **Purpose:** Instantaneous (<20 ms) executive & engineering navigation across the R&D pathway with **zero live LLM latency or hallucination risk**.
- **Matrix Dimensions (driven dynamically from `portfolio_taxonomies.config_json`):**
  - Rows: `plant_functions` (`Operations`, `Maintenance`, `Engineering`, `Compliance`)
  - Columns: `transformation_horizons` (`NEAR_TERM` -> `HORIZON_2028` -> `HORIZON_2035`)
  - Facets: `research_pillars`, `status`, `trl_level` slider, `utility_partners`
- **Instant Persona Toggle (`UTILITY_EXECUTIVE` | `PLANT_ENGINEER` | `REGULATORY_REVIEWER`):**
  - Swaps every milestone card's headline, bullet takeaways, and highlighted `milestone_value_metrics` straight from pre-verified `milestone_persona_briefs` rows.
  - Every bullet displays its `trust_badge` (`VERIFIED_CLAIM_LOCKED` with reviewer attribution) and clickable `[cit_...]` chip.
- **SQL Query:**
  ```sql
  SELECT m.*, b.headline, b.summary_markdown, b.claims_json, b.verification_status AS brief_status,
         (SELECT json_group_array(json_object(
            'metric_id', v.metric_id, 'label', v.label, 'value_display', v.value_display,
            'metric_category', v.metric_category, 'citation_span_id', v.citation_span_id
          )) FROM milestone_value_metrics v WHERE v.milestone_id = m.milestone_id) AS metrics_json
  FROM research_milestones m
  LEFT JOIN milestone_persona_briefs b
    ON b.milestone_id = m.milestone_id AND b.persona = :persona
  WHERE (:pillar IS NULL OR m.research_pillar = :pillar)
    AND (:plant_function IS NULL OR m.plant_function = :plant_function)
    AND (:horizon IS NULL OR m.transformation_horizon = :horizon)
  ORDER BY m.fiscal_year DESC, m.trl_level DESC;
  ```
- **Evolution Thread Drawer:** Clicking *"How did we get here?"* traverses `milestone_graph_edges` recursively (both upstream prerequisites and downstream `HORIZON_2028`/`HORIZON_2035` targets) via a SQLite recursive CTE.

---

### Experience 2: "Build My Plant Modernization Playbook" (AI Synthesis Cart)

- **Purpose:** Lets utility leaders assemble a bespoke, citation-locked **Utility Adoption Roadmap & Business Case Brief** grounded strictly in `.clio-pack` evidence.
- **Workflow:**
  1. Visitor selects utility pain points (from `capability_matrix_entries.plant_problem`, e.g., *"Aging I&C obsolescence"*, *"Work-order backlog"*, *"LLM governance for engineering procedures"*) and/or pins individual `ResearchMilestone` cards into their **Playbook Cart**.
  2. Portal resolves:
     - All selected milestones + upstream prerequisites via recursive CTE on `milestone_graph_edges` (`edge_type IN ('PREREQUISITE_FOR', 'FEEDS_INTO', 'ENABLES_HORIZON')`).
     - All verified `milestone_value_metrics` and `milestone_persona_briefs` for the selected persona.
     - All open gaps from `capability_matrix_entries.open_gaps_json` (turning missing coverage into explicit risk/readiness callouts).
  3. **Grounded Synthesis + Strict Claim Gate:**
     - Live LLM synthesizes an executive roadmap structured by phase (`Immediate Quick Wins (TRL 7-9)` -> `2028 Deployment Targets (TRL 5-6)` -> `2035 Strategic Investments (TRL 1-4)`), citing ONLY `citation_span_id`s from the cart's evidence pool.
     - Portal runs deterministic claim-lock verification (`verify_claim_citations(..., strict=True)`) before rendering. Any unverified sentence is either rejected or explicitly badged `UNVERIFIED_SYNTHESIS`.
  4. **Downloadable Verification Bundle:** Exports a self-contained Markdown or PDF dossier containing:
     - Executive Adoption Roadmap & Business Case table (TRL readiness, prerequisites, ROI value metrics).
     - Complete **Evidence Appendix** listing every cited `citation_span_id`, `INL/RPT` report number, page number, `doc_sha256`, and verbatim passage excerpt.
     - Bundle provenance header (`bundle_version`, `ceiling`, `security_attestation.canonical_digest_sha256`).

---

### Experience 3: Split-Pane Grounded Research Copilot + Live Evidence Inspector

- **Purpose:** High-trust natural-language research interrogation with instant visual verification against original DOE/INL reports.
- **Left Pane — Grounded Copilot:**
  - Executes `ClioPackEngine.hybridSearch()` (FTS5 v4 weighted BM25 + Float32 cosine similarity + optional cross-encoder reranker).
  - Always displays the deterministic **Coverage & Confidence Indicator** at the top of the response:
    - `HIGH_EVIDENCE_DENSITY`: Green pill — *"High Evidence Density: 6 verified LWRS reports directly address this topic"*.
    - `MODERATE_EVIDENCE` / `LOW_EVIDENCE`: Amber pill with exact report count.
    - `RESEARCH_GAP`: Distinct **"Open Research Opportunity / Pathway Gap"** callout card (*"Research Gap: No published PUBLIC_RELEASED milestone directly covers this yet—closest related work shown below"*), listing uncovered terms and nearest milestones.
  - Every generated statement carries inline clickable `[cit_xxxxxxxx]` chips.
- **Right Pane — Original-Passage Evidence Viewer:**
  - Clicking any citation chip or value metric loads `GET /api/evidence/:citation_span_id`:
    - **Case A (Public Permitted Source PDF):** Opens `assets/sha256/<ab>/<sha256>.pdf` (or instant `previews/sha256/<doc_sha>/page_<n>.png` while PDF.js streams), jumps straight to `page_number`, and overlays a translucent highlight rectangle using exact `bbox` coordinates (`x0/page_w`, `y0/page_h`, `(x1-x0)/page_w`, `(y1-y0)/page_h`). If `superseded_by` is non-null, renders a prominent amber **"Superseded Revision"** banner linking to the replacement report.
    - **Case B (Public Milestone Card backed by Internal Working Report):** When a visitor clicks an internal-backed milestone (`has_internal_backing = true`, `consortium_available = true`, no public PDF attached), the inspector renders the clean **"Internal Milestone Summary — Full Report Available to Utility Consortium Members"** card displaying ONLY the approved `public_summary`, `public_evidence_links`, PI/pillar/TRL metadata, and consortium request CTA—zero internal filenames, chunk IDs, or notes ever exist in the bundle.

---

### Experience 4: Read-Only Pathway MCP Endpoint

The Portal exposes a lightweight, **strictly read-only** MCP server (`/mcp`, Streamable HTTP / JSON-RPC 2.0) directly backed by the mounted `.clio-pack` so utility innovation teams, enterprise copilots, and national-lab tools (e.g., SAPHIRE) can query authoritative LWRS research programmatically.

#### Tool 1: `pathway.search_milestones`
Hybrid search across milestones, persona briefs, capability matrix, and passages with deterministic coverage/gap scoring.
- **Input Schema:**
  ```json
  {
    "type": "object",
    "properties": {
      "query": { "type": "string", "description": "Natural-language technical or business-case query" },
      "plant_function": { "type": "string", "enum": ["Operations", "Maintenance", "Engineering", "Compliance"] },
      "research_pillar": { "type": "string" },
      "transformation_horizon": { "type": "string", "enum": ["NEAR_TERM", "HORIZON_2028", "HORIZON_2035"] },
      "persona": { "type": "string", "enum": ["UTILITY_EXECUTIVE", "PLANT_ENGINEER", "REGULATORY_REVIEWER"] },
      "min_trl": { "type": "integer", "minimum": 1, "maximum": 9 },
      "top_k": { "type": "integer", "minimum": 1, "maximum": 25, "default": 8 }
    },
    "required": ["query"]
  }
  ```
- **Output:** `{ "bundle_version", "ceiling", "coverage": CoverageAssessment, "milestones": [...], "passages": [{ "chunk_id", "citation_span_id", "document_id", "page_number", "score", "text", "bbox" }] }`

#### Tool 2: `pathway.get_evidence_span`
Returns exact, tamper-evident passage provenance and PDF coordinates for any `citation_span_id`.
- **Input Schema:**
  ```json
  {
    "type": "object",
    "properties": {
      "citation_span_id": { "type": "string", "pattern": "^cit_[a-f0-9]{16}$" }
    },
    "required": ["citation_span_id"]
  }
  ```
- **Output:** `{ "citation_id", "document_id", "report_number", "filename", "doc_sha256", "page_number", "section_path", "char_start", "char_end", "bbox", "excerpt_text", "excerpt_sha256", "superseded_by", "asset_url", "preview_url" }`

#### Tool 3: `pathway.build_adoption_roadmap`
Builds a deterministic, citation-locked Utility Adoption Roadmap & prerequisite graph from selected pain points and/or milestone IDs.
- **Input Schema:**
  ```json
  {
    "type": "object",
    "properties": {
      "pain_points": { "type": "array", "items": { "type": "string" } },
      "milestone_ids": { "type": "array", "items": { "type": "string" } },
      "persona": { "type": "string", "enum": ["UTILITY_EXECUTIVE", "PLANT_ENGINEER", "REGULATORY_REVIEWER"], "default": "UTILITY_EXECUTIVE" },
      "include_prerequisites": { "type": "boolean", "default": true }
    }
  }
  ```
- **Output:** `{ "bundle_version", "ceiling", "phases": [{ "horizon", "milestones", "prerequisites", "verified_metrics", "open_gaps" }], "dependency_edges": [...], "evidence_citations": [CitationSpan], "attestation_digest": "..." }`

---

## 6. Operational Release Checklist (Clio -> Portal)

```bash
# 1. Compile ceiling-gated PUBLIC_RELEASED pack with HMAC signature and diff against previous release
CLIO_PACK_SIGNING_KEY="$SIGNING_KEY" python scripts/export_pack.py "LWRS Plant Optimization" \
  --ceiling PUBLIC_RELEASED \
  --version 2.1.0 \
  --previous ./releases/lwrs-public-v2.0.0.clio-pack \
  --require-verified-briefs \
  --out ./releases/lwrs-public-v2.1.0.clio-pack

# 2. Independently verify security_attestation.json & every file hash before upload
CLIO_PACK_SIGNING_KEY="$SIGNING_KEY" python scripts/export_pack.py \
  --verify ./releases/lwrs-public-v2.1.0.clio-pack \
  --require-signed
```
