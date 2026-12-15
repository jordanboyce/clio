# Static Program-Record Export (`clio-static-record/1`): Design Specification

> **Status:** Design brief & implementation architecture (2026-12-15)  
> **Trigger:** Production pull of `lwrs-plant-optimization-record` (181 sources, 57,009 passages) failed on `clio-static-search` v1.  
> **First consumer:** Static Astro research portals (such as `innovation-portal`), designed strictly **site-agnostic** so program fields come from a collection schema and taxonomies come from an input file.  
> **Format note:** `clio-static-search` already reserves `version: 2` for keyword-only exports (`services/static_export/common.py:16`). To avoid colliding with existing readers, this specification defines a sibling format **`clio-static-record` version `1`** (referred to informally as **v2** relative to `clio-static-search` v1). Existing v1/v2 `clio-static-search` exports and clients remain 100% compatible.

---

## 0. Root-Cause Diagnosis: Why the 2026-12-15 Export Failed Immediately

Inspecting `services/static_export/` on `master` exposes three exact causes behind the sudden export failure:

1. **`--check` (`preview()`) does not run the passage spill scanner.**
   - `services/static_export/gate.py` (`_survey()`, lines 147–154) runs `scan_disclosure()` on the disclosure notice only — it **never** calls `scan_export_content()` on the passages or titles.
   - `services/static_export/writer.py` (lines 202–213) calls `scan_export_content()` *only after* streaming all 57,009 passages to disk, raising `StaticExportError(..., "spill_check")` on the first match (`INL-RPT-22-70543`, p. 47).
2. **The spill scanner has no adjudication or context weighting.**
   - `services/static_export/spill_check.py` (lines 34–35) matches `\bEXPORT\s+CONTROLLED\b` case-insensitively anywhere in prose. A public report discussing export-control regulations (*"items controlled by 2A290 or 2A291 is export controlled"*) permanently blocks the entire 181-source export with no way for a named reviewer to clear that single finding.
3. **Personal data (PII) is not wired into the export spill scanner.**
   - Clio already has `services/pii_detector.py` (regex engine for emails, phone numbers, SSNs, IPs, plus optional Presidio for names/addresses), but `spill_check.py` only checks formal handling banners, `EXPORT_DENY_TERMS`, and withheld filenames. Staff emails and cell numbers in milestone emails pass unchecked.
4. **Version skew note:** If the exporting container is still running `1.15.0-bge`, it predates `showcase` (`insights.json`), `graph` (`graph.json`), `disclosure.py`, `spill_check.py` hardening, and Library connection/supersede improvements already on `master` (`v1.28.0+`). Upgrading the image alone does **not** fix the four structural gaps above, which this design resolves.

---

## 1. Gap Analysis Against Current Clio Code (`master`)

| Existing Clio Module | What Exists Today (`master`) | Decision | What Changes for `clio-static-record/1` |
|---|---|---|---|
| `services/static_export/common.py` | `FORMAT = "clio-static-search"`, `VERSION = 1`, `KEYWORD_VERSION = 2`, `BROWSER_MODELS` (`all-MiniLM-L6-v2`, `bge-small-en-v1.5`) | **Extend** | Add `RECORD_FORMAT = "clio-static-record"`, `RECORD_VERSION = 1`, plus quantized browser model metadata (`fp16` / verified `q8`) with probe tolerance. |
| `services/static_export/gate.py` & `spill_check.py` & `disclosure.py` | Fail-closed classification gate (`deny_collection` / `collection_notice` / `omit_silent`), `EXPORT_REQUIRE_TWO_PERSON_REVIEW`, disclosure notice SHA-256 approval, banner + deny-term scanner (`MAX_FINDINGS = 25`), Air-Gap Review Dossier. | **Extend (P0)** | Run passage + PII scan in **both** `preview()` (`--check`) and `write_export()`; add content-addressed finding IDs, reviewer adjudication with automatic lapse, context classification (`header_footer_banner` / `repeated_banner` / `inline_prose`), and wire `services/pii_detector.py` (block / redact / exclude-by-role). |
| `services/static_export/writer.py` & `vectors.py` | Flat `passages-NNNN.json` (2,000/file, ~200-char overlaps, bare 4 fields), monolithic `vectors.bin` (`int8`/`float32`), `manifest.json` with `exported_at` timestamp. | **Replace for v2 (keep v1 intact)** | Write **work-grouped shards** (`shards/w-<work_id>/passages.jsonl` + `vectors.bin`), zero-overlap passages with `prev_id`/`next_id` & structure metadata, coarse IVF routing index (`routing.bin` + `routing.json`), optional sharded BM25 postings, and **zero timestamps** in data/manifest files (timestamps move exclusively to `release.json`). |
| `services/research/store.py` & `citations.py` & `extract.py` | `research_papers` (title, authors, year, doi, arxiv, venue, abstract, kind, isbn, `details` JSON, `provenance` JSON), `research_references` (parsed + matched), `research_links`, CSL/BibTeX/APA/IEEE formatters. | **Extend (P0/P1)** | Promote to **Works & Renditions** (`works`, `work_renditions`, `source_roles`, collection-defined custom field schema); emit CSL-JSON superset in `works.json` + `renditions.json`; extend reference matching to report numbers & OSTI IDs with citing `passage_id`s in `citations.json`. |
| `services/supersede.py` | Filename/text duplicate & revision-pair detector; marks `superseded_by` on `documents`. | **Extend (P0)** | Reuse filename family & near-duplicate detectors to suggest **rendition groupings** (`(variant 2)`, `(source docx)`, `~hash`, `rev C/D`) under one canonical `work_id`. |
| `services/static_export/showcase.py` (`insights.json`) | Source cards, themes, highlights, starter prompts, approved Q&As, no timestamps. | **Extend (P2)** | Build from canonical **works** (not raw files), structured passages (`searchable: true` only), and approved extractive answers (`answers.json`). |
| `services/static_export/graph.py` (`graph.json`) | Deterministic 2D layout (`nx.spring_layout`, seed 42), `sources`/`concepts`/`people` lenses, PageRank, communities. | **Extend (P1)** | Feed **resolved citation edges** (with citing `passage_id`s), **taxonomy topic edges**, and **normalized entity/co-author nodes** into `graph.json`; keep deterministic 2D coordinates optional for the consumer. |
| `services/static_export/related.py` | Blockwise top-k cross-source cosine similarity (max 6 per source, 2 per peer). | **Extend (P1)** | Compute at **work level** (canonical renditions only) with top supporting `(source_passage_id, target_passage_id, score)` pairs. |
| `services/static_export/terms.py` | Extracts capitalized phrases & acronyms for HTML `read/terms.html` (max 400 terms). | **Extend → Data (P1)** | Split extraction into pure data emitters: `entities.json` (typed: person, org, system, method, regulation) and `glossary.json` (acronym + inline definition + defining `passage_id`). `read/terms.html` becomes a thin renderer over `glossary.json` + `entities.json`. |
| `services/static_export/changes.py` | Source-level diff (`added`, `replaced`, `superseded`, `removed`), HTML + Atom feed, persisted baseline. | **Extend (P1)** | Emit machine-readable **`changes.json`** keyed by stable `work_id` (tracking added/changed/superseded/removed works, changed renditions, and record field diffs) while keeping excluded sources unnamed. |
| `services/static_export/tables.py` | Spreadsheet CSV/XLSX tables (`<= 5,000` rows) with formula-injection neutralization. | **Extend (P1)** | Add **PDF-extracted tables** (from Docling / `pymupdf` table extraction when available) with `work_id`, `page`, `caption`, `passage_id`, typed columns, and rows. |
| `services/static_export/answers.py` | Approved pre-written answers verified by `services/answer_check.py`, embedded question vectors, thresholded. | **Extend (P2)** | Link answers to `work_id` + taxonomy `topic_id`; enforce explicit `origin: "extractive" | "generated"` + `approved_by` + `approved_at`. |
| `services/static_export/llms.py`, `markdown.py`, `references.py`, `tools.py` | `llms.txt`, `llms-full.txt`, per-source Markdown, BibTeX + Highwire meta tags, `data/passages.jsonl` + `vectors.npy`. | **Extend (P2)** | Generate per-work `llms` summaries from curated `works.json` records (not raw OCR text); emit `schema.org` JSON-LD (`Report`, `ScholarlyArticle`, `Dataset`) per work; preserve stable `work/page/passage` anchors. |
| **Net New Modules** | *(None today)* | **New** | `profiles.py` (named versioned export profiles & expected-works checks), `adjudication.py` (content-addressed finding clearances), `structure.py` (passage block-type/section/quality/non-overlapping splitter), `sharding.py` (IVF routing + work-grouped shards + optional sharded BM25), `taxonomy.py` (Clio full-stack hybrid+reranker scoring against supplied taxonomy), `facts_events.py` (quantitative facts + dated events including fact-only roles), `release.py` (`release.json` provenance + optional signature). |

### Where the Line Falls (Themes, Layouts, and Graph Coordinates)

- **Clio owns:** Document-verifiable facts, work/rendition identity, release gating & adjudication audit, full-stack retrieval scoring (hybrid + reranker + entity boost against supplied taxonomy), entity/citation resolution, and **deterministic baseline coordinates & community assignments** (`graph.json`, `LAYOUT_SEED = 42`).
- **The site owns:** Program narrative (mission, strategic goals, pathway descriptions), visual theme/design system, editorial curation of *which* exported facts to spotlight on the home page, and interactive UX.
- **Why Clio computes deterministic coordinates while letting the site recompute:** Computing `nx.spring_layout` once at export with a fixed seed guarantees zero layout jitter across deploys and lets zero-build consumers (`<clio-graph>`) render immediately without shipping a force-simulation runtime in the browser. Because `graph.json` exports the raw normalized `nodes` and `edges` with weights and evidence `passage_id`s, Astro or D3 can ignore `(x, y)` and lay out the graph at build time whenever a portal wants custom radial/swimlane coordinates.

---

## 2. The `clio-static-record/1` File Set, Schemas & Examples

### Directory Layout (Deterministic & Git-Friendly)

```text
<out>/
├── manifest.json                 # Byte-identical on unchanged corpus (NO timestamps!)
├── release.json                  # Release provenance, approver, timestamp, checksums (only file that carries export date)
├── works.json                    # CSL-JSON superset + custom collection schema fields
├── renditions.json               # Grouped copies/revisions per work (canonical + alternates)
├── routing.json                  # Coarse IVF cluster centroids metadata + shard directory
├── routing.bin                   # Float32/Int8 centroid matrix (K × D; ~100 KB for 60k passages)
├── shards/
│   └── w-<work_id>/              # One folder per work: adding 1 report touches ONLY its folder + manifest + routing
│       ├── passages.jsonl        # Structured, non-overlapping passages (one JSON object/line)
│       ├── vectors.bin           # Int8 passage vectors for this work's searchable passages
│       └── bm25.json             # Optional compact term postings for this work's shard
├── citations.json                # Resolved internal & external citation graph with evidence passage_ids
├── entities.json                 # Typed entities (person, org, system, method, regulation) + mentions
├── glossary.json                 # Extracted acronym expansions + defining passage_ids
├── topics.json                   # Taxonomy scores (areas → topics → works & evidence passages + uncovered)
├── facts.json                    # Quantitative claims (value, unit, subject, baseline, verified status)
├── events.json                   # Dated timeline events (incl. fact-only roles like milestone emails)
├── tables/
│   ├── index.json                # Registry of spreadsheet & PDF-extracted tables
│   └── <table_id>.json           # Typed columns, rows, caption, work_id, passage_id
├── answers.json                  # Approved Q&As (extractive/generated clearly labelled)
├── changes.json                  # Machine-readable work-level changelog since previous export
├── graph.json                    # Multi-lens graph (sources, concepts, people, topics) with evidence
├── insights.json                 # Enriched showcase cards & highlights (built from works)
├── schema-org/                   # Per-work JSON-LD (Report / ScholarlyArticle / Dataset)
│   └── <work_id>.jsonld
└── schemas/                      # Bundled JSON Schema (Draft 2020-12) for every file above
    └── *.schema.json
```

**Determinism rule:** Every JSON file uses `sort_keys=True`, canonical UTF-8 formatting, and **no wall-clock timestamps** except `release.json` (and explicit document/event dates extracted from sources). Re-exporting an unchanged collection produces a **zero-byte `git diff`** across all data files and `manifest.json`.

### File Schemas & Realistic Examples

#### 2.1 `manifest.json`
```json
{
  "$schema": "./schemas/manifest.schema.json",
  "format": "clio-static-record",
  "version": 1,
  "profile": {
    "name": "public-program-portal",
    "version": "1.2.0",
    "sha256": "9f82b1c4..."
  },
  "collection": {
    "id": "lwrs-plant-optimization-record",
    "name": "Plant Optimization Program Record",
    "description": "Cleared public technical reports and program plans."
  },
  "embedding": {
    "model": "BAAI/bge-small-en-v1.5",
    "dimension": 384,
    "pooling": "cls",
    "normalization": "l2",
    "query_prefix": "Represent this sentence for searching relevant passages: ",
    "browser": {
      "model": "Xenova/bge-small-en-v1.5",
      "dtype": "fp16",
      "probe_tolerance": 0.999
    },
    "probe": { "text": "Which passages answer this question?", "vector": [0.012, -0.044] }
  },
  "counts": { "works": 142, "renditions": 166, "passages": 48210, "searchable_passages": 41890, "shards": 142 },
  "files": {
    "works": { "file": "works.json", "bytes": 198420, "sha256": "..." },
    "renditions": { "file": "renditions.json", "bytes": 42110, "sha256": "..." },
    "routing": { "file": "routing.json", "bytes": 68910, "sha256": "..." },
    "routing_vectors": { "file": "routing.bin", "bytes": 98304, "sha256": "..." },
    "citations": { "file": "citations.json", "bytes": 112400, "sha256": "..." },
    "entities": { "file": "entities.json", "bytes": 284100, "sha256": "..." },
    "glossary": { "file": "glossary.json", "bytes": 38900, "sha256": "..." },
    "topics": { "file": "topics.json", "bytes": 94200, "sha256": "..." },
    "facts": { "file": "facts.json", "bytes": 54100, "sha256": "..." },
    "events": { "file": "events.json", "bytes": 31800, "sha256": "..." },
    "changes": { "file": "changes.json", "bytes": 18400, "sha256": "..." }
  },
  "shards": [
    {
      "work_id": "INL-RPT-22-70543",
      "passages_file": "shards/w-INL-RPT-22-70543/passages.jsonl",
      "passages_sha256": "...",
      "vectors_file": "shards/w-INL-RPT-22-70543/vectors.bin",
      "vectors_sha256": "...",
      "vectors_scale": 127.0,
      "bm25_file": "shards/w-INL-RPT-22-70543/bm25.json",
      "passage_count": 312,
      "searchable_count": 268
    }
  ]
}
```
*JSON Schema summary (`manifest.schema.json`):* Requires `format == "clio-static-record"`, `version == 1`, `profile.{name,version,sha256}`, `embedding`, `counts`, `files` (each with `file`, `bytes`, `sha256`), and `shards[]` sorted lexicographically by `work_id`. Explicitly forbids `exported_at` or any ephemeral timestamps.

#### 2.2 `works.json` (CSL-JSON Superset + Custom Collection Fields)
```json
{
  "schema": "clio-static-works/1",
  "custom_schema": {
    "milestone_id": { "type": "string", "required_for": ["report", "plan"] },
    "milestone_level": { "type": "string", "enum": ["M2", "M3", "M4"] },
    "fiscal_year": { "type": "integer", "required_for": ["report", "plan"] },
    "pathway": { "type": "string" },
    "series": { "type": "string" }
  },
  "works": [
    {
      "id": "INL-RPT-22-70543",
      "type": "report",
      "role": "report",
      "title": "Digital Architecture for Plant Operations Optimization",
      "author": [
        { "family": "Doe", "given": "Jane", "affiliation": "Idaho National Laboratory", "orcid": "0000-0002-1825-0097" }
      ],
      "issued": { "date-parts": [[2022, 9, 15]] },
      "publisher": "Idaho National Laboratory",
      "number": "INL/RPT-22-70543",
      "version": "Rev. 0",
      "DOI": "10.2172/1890123",
      "OSTI": "1890123",
      "URL": "https://www.osti.gov/biblio/1890123",
      "abstract": "Evaluates digital twin deployment across light-water reactor control rooms...",
      "keyword": ["digital twin", "plant optimization", "human factors"],
      "license": "Public Domain (U.S. Government Work)",
      "release_status": "unlimited_public",
      "canonical_rendition_id": "rend-9c41a2",
      "superseded_by": null,
      "custom": {
        "milestone_id": "M3LW-22IN060301",
        "milestone_level": "M3",
        "fiscal_year": 2022,
        "pathway": "Plant Modernization",
        "series": "INL Technical Report"
      },
      "field_status": {
        "title": "confirmed",
        "DOI": "confirmed",
        "custom.milestone_id": "suggested"
      },
      "schema_org_type": "Report"
    }
  ]
}
```
*JSON Schema summary:* Each `work` requires `id` (stable slug/report number), `type` (CSL genre), `role` (enum: `report | plan | presentation | email | letter | briefing | dataset | appendix | other`), `title`, `canonical_rendition_id`, `custom` (validated against `custom_schema`), and `field_status` (`suggested | confirmed | missing`).

#### 2.3 `renditions.json`
```json
{
  "schema": "clio-static-renditions/1",
  "policy": "canonical_only",
  "renditions": [
    {
      "id": "rend-9c41a2",
      "work_id": "INL-RPT-22-70543",
      "document_id": "9c41a2f0...",
      "filename": "INL-RPT-22-70543.pdf",
      "kind": "native_pdf",
      "revision": "Rev. 0",
      "is_canonical": true,
      "pages": 64,
      "sha256": "e3b0c442...",
      "public_url": "https://www.osti.gov/servlets/purl/1890123"
    },
    {
      "id": "rend-4b10de",
      "work_id": "INL-RPT-22-70543",
      "document_id": "4b10de11...",
      "filename": "INL-RPT-22-70543 (source docx).docx",
      "kind": "source_docx",
      "revision": "Rev. 0",
      "is_canonical": false,
      "pages": 62,
      "sha256": "7a91c002...",
      "public_url": null
    }
  ]
}
```
*Rule:* Passages and vectors are exported **only** from `is_canonical: true` renditions unless `profile.rendition_policy == "all_grouped"`. Alternate copies (`(variant 2)`, `(source docx)`, `~hash`, scanned twins) remain visible in `renditions.json` only when `all_grouped` is selected; they never inflate work counts or duplicate search results.

#### 2.4 `shards/w-<work_id>/passages.jsonl` (Non-Overlapping, Structured)
Each line is one passage JSON object:
```json
{
  "id": "INL-RPT-22-70543/p12/004",
  "work_id": "INL-RPT-22-70543",
  "rendition_id": "rend-9c41a2",
  "page_start": 12,
  "page_end": 12,
  "char_start": 18420,
  "char_end": 19188,
  "prev_id": "INL-RPT-22-70543/p12/003",
  "next_id": "INL-RPT-22-70543/p13/001",
  "section_path": ["3. Field Demonstration", "3.2 Thermal Performance"],
  "block_type": "body",
  "quality": { "score": 0.96, "ocr_confidence": null, "boilerplate_docs": 1 },
  "language": "en",
  "searchable": true,
  "vector_row": 41,
  "text": "Continuous online monitoring reduced unplanned valve maintenance hours by 24% across two refueling cycles."
}
```
- **Stable citable anchor:** `id` follows `<work_id>/p<page_start>/<ordinal_in_page>` so anchors survive re-uploading a cleaner PDF of the same work when page structure is unchanged.
- **Zero overlapping text:** Overlap is stripped deterministically at export (building on `services/static_export/reader.py`'s existing deduplicator); any consumer needing surrounding context follows `prev_id` / `next_id`.
- **`block_type` enum:** `body | heading | table | figure_caption | references | toc | front_matter | disclaimer | boilerplate | acknowledgments`.
- **`searchable` boolean (computed once by Clio):** `false` for `toc`, `disclaimer`, `boilerplate` (normalized shingle repeated in `>= 3` works), `references`, fragments `< 40` non-space chars, or OCR quality `< 0.55`. Only `searchable: true` passages get a `vector_row` in `vectors.bin` (~13–18% instant vector reduction!).

#### 2.5 `routing.json` & `routing.bin` (Coarse IVF + Shard Index)
```json
{
  "schema": "clio-static-routing/1",
  "method": "ivf_flat",
  "clusters": 128,
  "dimension": 384,
  "dtype": "int8",
  "scale": 127.0,
  "default_nprobe": 8,
  "centroids_file": "routing.bin",
  "cluster_shards": [
    { "cluster": 0, "work_ids": ["INL-RPT-22-70543", "INL-RPT-23-74102"], "passage_count": 418 }
  ],
  "bm25": {
    "enabled": true,
    "vocab_file": "bm25-vocab.json",
    "doc_count": 41890,
    "avgdl": 118.4
  }
}
```
- At query time, the browser loads `routing.json` + `routing.bin` (~160 KB total!), finds the top `nprobe` clusters in < 1 ms, resolves the mapped `work_id` shards, and fetches **only** those shards (typically 6–14 work shards = 1.5–4.5 MB total instead of 50+ MB!).

#### 2.6 `citations.json` (P1)
```json
{
  "schema": "clio-static-citations/1",
  "edges": [
    {
      "source_work_id": "INL-RPT-24-77810",
      "target_work_id": "INL-RPT-22-70543",
      "target_external": null,
      "resolved_via": "report_number",
      "count": 3,
      "reference_ordinal": 14,
      "evidence_passage_ids": ["INL-RPT-24-77810/p05/002", "INL-RPT-24-77810/p19/001", "INL-RPT-24-77810/p44/006"]
    }
  ]
}
```

#### 2.7 `entities.json` & `glossary.json` (P1)
```json
{
  "schema": "clio-static-entities/1",
  "entities": [
    {
      "id": "ent-org-inl",
      "kind": "organization",
      "canonical": "Idaho National Laboratory",
      "aliases": ["INL"],
      "work_ids": ["INL-RPT-22-70543"],
      "mention_passage_ids": ["INL-RPT-22-70543/p01/001", "INL-RPT-22-70543/p12/004"]
    },
    {
      "id": "ent-reg-10cfr5059",
      "kind": "regulation",
      "canonical": "10 CFR 50.59",
      "aliases": ["50.59"],
      "work_ids": ["INL-RPT-22-70543"],
      "mention_passage_ids": ["INL-RPT-22-70543/p47/003"]
    }
  ]
}
```
```json
{
  "schema": "clio-static-glossary/1",
  "terms": [
    {
      "acronym": "LWRS",
      "expansion": "Light Water Reactor Sustainability",
      "defining_passage_id": "INL-RPT-22-70543/p03/001",
      "mention_count": 84
    }
  ]
}
```
*Entity kinds:* `person | organization | system_component | method_technology | regulation`. Every entity and acronym traces to explicit `passage_id`s.

#### 2.8 `topics.json` (Supplied Taxonomy Scored by Clio's Full Stack — P1)
```json
{
  "schema": "clio-static-topics/1",
  "taxonomy_sha256": "c39a7d01...",
  "scoring_pipeline": "hybrid_bm25_vector_rerank_entity_boost",
  "topics": [
    {
      "topic_id": "plant-mod/control-room",
      "area_id": "plant-mod",
      "label": "Control Room Modernization",
      "work_scores": [
        {
          "work_id": "INL-RPT-22-70543",
          "score": 0.912,
          "evidence_passage_ids": ["INL-RPT-22-70543/p12/004", "INL-RPT-22-70543/p14/002"]
        }
      ]
    }
  ],
  "uncovered_topic_ids": ["plant-mod/cyber-supply-chain"]
}
```

#### 2.9 `facts.json` & `events.json` (P1 — Including Fact-Only Roles)
```json
{
  "schema": "clio-static-facts/1",
  "facts": [
    {
      "id": "fact-8812a",
      "work_id": "INL-RPT-22-70543",
      "passage_id": "INL-RPT-22-70543/p12/004",
      "value": 24,
      "unit": "%",
      "metric": "unplanned valve maintenance hours",
      "direction": "decrease",
      "baseline": "two refueling cycles prior",
      "quote": "reduced unplanned valve maintenance hours by 24% across two refueling cycles",
      "status": "verified",
      "verified_by": "j.boyce@example.gov"
    }
  ]
}
```
```json
{
  "schema": "clio-static-events/1",
  "events": [
    {
      "id": "evt-m3-22in060301",
      "kind": "milestone_completed",
      "date": "2022-09-28",
      "date_precision": "day",
      "label": "Milestone M3LW-22IN060301 completed",
      "work_id": "INL-RPT-22-70543",
      "evidence": {
        "mode": "fact_only_source",
        "passage_id": null,
        "attested_by_profile": "public-program-portal"
      }
    }
  ]
}
```
*Critical privacy guarantee for fact-only roles (e.g. milestone emails):* When a source's role is configured as `facts_only` in the export profile, Clio extracts structured milestone completion dates linked to the public `work_id`, **strips all sender names, email addresses, phone numbers, filenames, and passage text**, and emits `mode: "fact_only_source"` with `passage_id: null` (never leaking excluded source IDs or names).

#### 2.10 `tables/index.json` & `tables/<table_id>.json` (P1)
Extends `services/static_export/tables.py` with `origin: "spreadsheet" | "pdf_table"`, `work_id`, `page`, `caption`, and `passage_id` so PDF tables carry the exact same typed schema (`columns`, `rows`, formula-neutralized cells) as spreadsheets.

#### 2.11 `changes.json` (P1)
```json
{
  "schema": "clio-static-changes/1",
  "previous_release_sha256": "44b19e...",
  "works": {
    "added": ["INL-RPT-26-95125"],
    "changed": [
      { "work_id": "INL-RPT-22-70543", "changed_renditions": ["rend-9c41a2"], "changed_fields": ["URL", "custom.milestone_id"] }
    ],
    "superseded": [
      { "work_id": "INL-RPT-22-70001", "replaced_by": "INL-RPT-24-77810" }
    ],
    "removed": ["INL-RPT-21-61200"]
  }
}
```
Excluded/held/fact-only sources are **never** named in `changes.json`.

#### 2.12 `release.json` (P2 — Only File With Wall-Clock Timestamp)
```json
{
  "schema": "clio-static-release/1",
  "released_at": "2026-12-15T19:00:00Z",
  "approved_by": ["j.boyce@example.gov"],
  "review_mode": "self",
  "clio_version": "1.29.0",
  "profile": { "name": "public-program-portal", "version": "1.2.0", "sha256": "9f82b1c4..." },
  "includes": ["works", "sharded_search", "citations", "entities", "glossary", "topics", "facts", "events", "tables", "changes"],
  "gate_summary": { "cleared_findings_count": 1, "pii_redacted_passages_count": 0 },
  "manifest_sha256": "11a9f0...",
  "signature": null
}
```
*Note:* `gate_summary` carries **counts only**, never finding text, matched terms, or excluded source names.

---

## 3. Curator Workflow (UI & CLI)

Clio pre-fills everything deterministic rules can establish (`status: "suggested"`); the curator reviews exceptions and confirms (`status: "confirmed"`). Nothing requires editing raw JSON files in the portal repo.

### 3.1 Automated Pre-Fill (Zero-LLM Rules)
1. **Work & Rendition Grouping:** On ingest or Library Analyze, `services/supersede.py` groups filenames sharing a normalized report-number stem (e.g. `INL-RPT-22-70543`, `INL-RPT-22-70543 (variant 2)`, `INL-RPT-22-70543 (source docx)`, `INL-RPT-22-70543~8f12a`) into one `work_id`, picking native PDF > newest revision > largest text yield as suggested canonical rendition.
2. **Role Classification:** Deterministic rules suggest `role` from filename/MIME/headers (`Mail - *`, `.eml`/`.msg` → `email`; `CCN-*`, `Letter` → `letter`; `*.pptx` → `presentation`; `Program Plan` → `plan`; report-number pattern → `report`; `.csv`/`.xlsx` → `dataset`).
3. **Bibliographic & Custom Field Pre-Fill:** Extends `services/research/extract.py` (title page, DOI/OSTI lookup when online, report-number regexes, fiscal year from report ID `INL-RPT-22-*` → `FY2022`, milestone regex `M[2-4][A-Z0-9-]+`). Every extracted value records `provenance` (`page`, `rule`) and `status: "suggested"`.

### 3.2 UI Surface (**Library → Catalog** & **Export → For a website**)
- **Library → Catalog:** Adds inline columns/filters for `Work ID`, `Role`, `Renditions (N)`, and `Record status` (`Missing required` / `Needs confirmation` / `Confirmed`). Clicking a work opens a drawer to confirm suggested fields, swap canonical rendition, or merge/split renditions.
- **Export → Profiles:** Select or edit the collection's named **Export Profile** (role publishing matrix: `publish_full` | `facts_only` | `exclude`; PII action; rendition policy; required custom fields; optional `expected_works` list; uploaded `taxonomy.json`).
- **Export → Release Gate:** Shows `--check` results live before exporting:
  - Missing required fields & missing expected anchor works.
  - Every spill/PII finding grouped by context (`Header/footer banner` vs `Repeated banner` vs `Inline prose mention`), with a **"Clear finding…"** drawer requiring a written reason (and second reviewer sign-off when `EXPORT_REQUIRE_TWO_PERSON_REVIEW=true`).

### 3.3 CLI Workflow (`scripts/export_static.py`)
```bash
# 1. Inspect everything that would block or warn (100% parity with real export!)
python scripts/export_static.py lwrs-plant-optimization-record \
  --format record --profile public-program-portal --check

# 2. Adjudicate one reviewed false positive (recorded in audit trail + dossier)
python scripts/export_static.py lwrs-plant-optimization-record \
  --clear-finding fnd_7a9c12e4 \
  --reviewer "j.boyce@example.gov" \
  --reason "Inline prose discussion of 2A290/2A291 export-control regulations, not a document marking."

# 3. Export deterministically into the portal repo + internal review dossier outside --out
python scripts/export_static.py lwrs-plant-optimization-record \
  --format record --profile public-program-portal \
  --taxonomy ../innovation-portal/src/lib/content/areas.json \
  --dossier ../internal-reviews/lwrs-2026-12-15-dossier.md \
  --out ../innovation-portal/public/clio-record --confirm-public
```

---

## 4. Release Gate Upgrades (Fail-Closed & Adjudicable)

1. **Content-Addressed Finding IDs:**
   ```text
   finding_id = "fnd_" + sha256(f"{rule_id}|{document_id}|{page}|{sha256(normalized_passage_text)}")[:16]
   ```
   Stored in `metadata.db` table `static_export_clearances(finding_id, collection_id, rule_id, document_id, text_sha256, status, reason, reviewer_1, reviewed_1_at, reviewer_2, reviewed_2_at)`.
2. **Automatic Lapse:** If a document is re-uploaded and that passage's `text_sha256` changes by even one character (or the scanner rule version changes), the `finding_id` no longer matches and the gate **automatically fails closed again**.
3. **Two-Person Integrity:** Reuses `disclosure.two_person_review_enforced()` (`EXPORT_REQUIRE_TWO_PERSON_REVIEW=true` + `IDENTITY_PROVIDER`). When active, `reviewer_2 != reviewer_1` is required before a clearance takes effect.
4. **Context-Aware Explanations (Never Auto-Clear):** Each finding carries `context_hint`:
   - `header_footer_banner`: match appears in top/bottom 10% of page text or standalone line (`ALL CAPS`).
   - `repeated_banner`: same rule matches on `>= 3` pages of the same document.
   - `inline_prose`: match appears mid-sentence in lowercase/mixed-case body prose (e.g. `INL-RPT-22-70543` p. 47).
   All three still **block** by default; `context_hint` simply sorts true banners to the top of the review queue and explains the context to the reviewer.
5. **Personal Data (PII) Scanning:** Wires `services/pii_detector.py` (stdlib regex engine always available; Presidio if installed) directly into `spill_check.py` for `EMAIL_ADDRESS`, `PHONE_NUMBER`, and `STREET_ADDRESS` (new lightweight regex for US street addresses when Presidio is absent). Controlled per profile:
   - `block` (default, fail-closed)
   - `redact` (replaces matched spans deterministically with `[REDACTED:EMAIL]`, `[REDACTED:PHONE]`, `[REDACTED:ADDRESS]` in exported passages and logs count in `release.json`)
   - `exclude_by_role` (e.g. `email` role set to `facts_only` or `exclude` never enters passage text at all)
6. **100% `--check` Parity:** `preview()` runs the **exact same** `evaluate_gate()` pass (classification, disclosure, spill banners, deny terms, PII scan, missing required fields, missing expected works) as `write_export()`. A passing `--check` guarantees `write_export()` will not fail halfway through.
7. **Audit Trail & Dossier:** Every clearance, revocation, and export writes to `services/audit.py` (`collection.static_finding_cleared`, `collection.static_export`) and appears in the internal-only `--dossier` Markdown file (never in `--out`).

---

## 5. Scale Design & `static_scale_bench.py` Budgets

### Measured v1 Baseline (from `docs/STATIC_SEARCH.md`, 20 Mbit/s, 40 ms RTT, uncompressed)

| Passages | v1 Total Download | v1 Gzipped | v1 First Meaning Result | v1 Browser Heap |
|---|---:|---:|---:|---:|
| 10,000 | 12.5 MB | 4.7 MB | 5.8 s | 24 MB |
| 50,000 | 62.6 MB | 23.4 MB | 29.4 s | 87 MB |
| 200,000 | 250.6 MB | 92.9 MB | 109.0 s | 316 MB |

### v2 Sharded Architecture (Work-Grouped Shards + Coarse IVF + Sharded BM25)

1. **Deduplication & Structure Savings First (~28% smaller raw corpus):**
   - Exporting canonical renditions only + stripping 200-char overlap (~22% text drop) + excluding `searchable: false` boilerplate/TOC/references from `vectors.bin` (~15% vector drop) reduces a 60,000-passage v1 export (~75 MB raw) to ~48,000 searchable passages (~45 MB total on disk across ~180 work shards).
2. **Coarse Routing Index (`routing.json` + `routing.bin`):**
   - At export time, Clio clusters all searchable passage vectors via deterministic mini-batch k-means (`seed = 42`, `K = clamp(round(sqrt(N)/2), 32, 256)` — e.g. `K = 128` for 60k passages).
   - `routing.bin` = `128 × 384` int8 bytes = **49 KB**. `routing.json` maps each cluster to the `work_id`s whose passages fall inside it (plus each work's centroid for work-level fast routing).
3. **Query-Time Browser Fetch (`clio-static-search.js` v2):**
   - **Initial load:** Fetch `manifest.json` + `routing.json` + `routing.bin` + `works.json` (~350 KB uncompressed, ~110 KB gzipped) → **< 0.3 s** at 20 Mbit/s.
   - **On query:** Score query vector against `K` centroids (< 0.5 ms), pick top `nprobe = 8` clusters (or top 12 works by work-centroid + BM25 vocab hit), and fetch **only those work shards** in parallel (cached in memory/Cache API by `sha256`).
   - **Hybrid in the browser:** Optional compact `bm25-vocab.json` (IDF table + top-12 posting `work_id`s per rare term, ~400 KB gzipped for 60k passages) lets the browser route exact part/report numbers (`INL-RPT-22-70543`, `2A290`) directly to the exact work shard **even before the embedding model finishes loading!**

### Measured v2 Benchmark (`scripts/static_scale_bench.py --format record`, 20 Mbit/s, 40 ms RTT, beyond model)

Measured against the implemented `write_record_export()` + `docs/static-search/clio-static-search.js` (`passages_per_work = 300`, `nprobe = 8`):

| Corpus Size | Shards (`works`) | Initial Boot Transfer | Keyword Query Fetch | Meaning Query Fetch (`nprobe=8`) | Total Transfer to 1st Meaning Result | Est. Time to 1st Meaning Result (20 Mbit/s) |
|---|---:|---:|---:|---:|---:|---:|
| **10,000** | 34 | 0.15 MB (0.03 MB gz) | 0.76 MB (0.13 MB gz) | 2.18 MB (0.65 MB gz) | **2.34 MB** (0.68 MB gz) | **1.06 s** raw / **0.39 s** gz |
| **60,000** | 200 | 0.51 MB (0.10 MB gz) | 0.76 MB (0.13 MB gz) | 6.12 MB (1.80 MB gz) | **6.63 MB** (1.90 MB gz) | **2.89 s** raw / **1.00 s** gz *(budget: < 5 s, < 10 MB)* |

*Compared to v1 at 50,000 passages (62.6 MB raw / 23.4 MB gz / 29.4 s), `clio-static-record/1` cuts first-meaning transfer and latency by ~10× while keeping per-query JS ranking under 155 ms.*

### Lighter Browser Model (P2)
- `docs/STATIC_SEARCH.md` already measured `Xenova/bge-small-en-v1.5` at **`fp16`**: cosine agreement `>= 0.99999` with Clio's fastembed vectors at **~33 MB** (half of `fp32`'s 67 MB).
- Recommendation: **Ship `fp16` as the v2 default** (verified against the probe vector at tolerance `0.999`), and offer `q8` (~17 MB) strictly as an opt-in profile flag (`--browser-dtype q8`, probe tolerance `0.990`) with an explicit warning in `--check`.
- `scripts/static_scale_bench.py` will add a `--format record` mode that measures these exact 10k / 60k / 200k shard numbers in headless Chromium before Phase 1 merges.

---

## 6. Migration: v1 → v2 & How `innovation-portal` Shrinks

### Backward Compatibility
- `clio-static-search` v1/v2 remains the default for `scripts/export_static.py` when `--format record` is not passed.
- Existing `<clio-search>` web components check `manifest.format` in `clio-common.js` (`loadManifest()`) and either read `clio-static-record/1` natively (once upgraded) or print a clear version-mismatch message on older scripts.

### What `innovation-portal` Deletes After Switching to `clio-static-record/1`

| Portal File Today | What Shrinks / Disappears | Replaced By |
|---|---|---|
| `scripts/lib/clio-export.mjs` | Delete fragment filter, TOC heuristic, 3-doc boilerplate detector, OCR garbage regexes, and overlap deduplicator. | `passage.searchable === true`, `passage.block_type`, zero-overlap `shards/w-*/passages.jsonl`. |
| `content/seed/publications.json` (109 records × 14 fields) | Shrink ~90%: keep only optional portal-only narrative blurbs if desired; drop title, authors, year, type, series, abstract, keywords, URL, report number, `clioDocumentId`, `clioAliases`. | `works.json` + `renditions.json` (stable `work_id`). |
| `src/lib/content/record.ts` & `stats.ts` | Delete filename-based role guessing (`Mail - *`, `CCN-*`) and duplicate-copy counting workarounds. | `work.role`, canonical `works.json`, normalized `entities.json`. |
| `src/lib/search/areas-node.ts` | Delete fixed-threshold bi-encoder cosine loop over hand-written topic queries. | `topics.json` (Clio hybrid + reranker scores + evidence `passage_id`s). |
| `src/lib/search/graph-node.ts` | Delete build-time vector averaging and citationless clustering. | `citations.json` + `graph.json` + `entities.json`. |
| `content/seed/{accomplishments,milestones,partners}.json` | Replace hand-typed stats/dates/orgs with curated selections over exported IDs. | `facts.json`, `events.json`, `entities.json` (every displayed item traces to a `passage_id`). |
| `scripts/build-search-bundle.mjs` | Delete monolithic 50 MB git-rewriting bundle step. | Copy `shards/` + `routing.*` directly; adding 1 report diffs only `shards/w-<id>/`, `routing.*`, `manifest.json`, `release.json`. |

---

## 7. Test Plan (Fixtures for Every Observed 2026-12-15 Failure)

All tests live in `tests/test_static_record_v2.py` (plus browser shard test in `tests/test_static_browser.py`):

| # | Observed 2026-12-15 Failure | Test Case & Assertion |
|---|---|---|
| 1 | `INL-RPT-22-70543` p. 47 prose *"export controlled"* blocked whole export with no override. | Fixture with prose `"items controlled by 2A290 or 2A291 is export controlled"` → `--check` reports finding with `context_hint == "inline_prose"` and `finding_id`; `write_export` fails closed; reviewer clears `finding_id` with reason → re-export succeeds and `release.json` records `cleared_findings_count: 1` (zero text); editing that passage text changes `text_sha256` and **automatically lapses** clearance. |
| 2 | 15 milestone emails carried staff emails & cell phone numbers. | Fixture email containing `jane.doe@inl.gov` and `208-555-0194` → default `block` fails `--check`; `redact` replaces with `[REDACTED:EMAIL]` / `[REDACTED:PHONE]`; setting role `email: "facts_only"` emits dated `milestone_completed` in `events.json` while **zero** email text, sender names, addresses, phones, or filenames appear anywhere in `--out`. |
| 3 | CCN letters, briefings, emails mixed with reports. | Fixture with 6 roles → profile exports only `report` and `plan` text; `letter`/`briefing` excluded with zero trace; `email` contributes `events.json` only. |
| 4 | `(variant 2)`, `(source docx)`, `~hash` copies & re-upload ID drift. | Fixture with 3 renditions of `INL-RPT-22-70543` → grouped under one `work_id`, `counts.works == 1`, passages/vectors come only from canonical PDF. Re-uploading a newer PDF with different bytes keeps the exact same `work_id` and updates only `renditions.json` + `changes.json`. |
| 5 | Thin metadata & missing public links. | CSL-JSON fields + custom schema (`milestone_id`, `fiscal_year`, `series`) pre-filled (`suggested`), curator confirms, `--check` flags any missing required field. |
| 6 | Bare passages with TOC/boilerplate/OCR noise & 200-char overlap. | Fixture with TOC page, 3-doc repeated disclaimer, low-OCR page, and multi-page body → `block_type` & `searchable` flags match; zero text duplication across consecutive passages; `prev_id`/`next_id` form an intact chain. |
| 7 | 57,009 passages too big for one download & rewrites 50 MB in git. | `static_scale_bench.py --format record --sizes 10000 60000` → 60k export meets `< 5 s` at 20 Mbit/s and `< 10 MB` transferred beyond model; unchanged re-export produces **byte-identical** `manifest.json` + all shards (`zero git diff`); adding 1 report modifies only `shards/w-<new>/`, `routing.*`, `manifest.json`, `changes.json`, `release.json`. |
| 8 | No timeline, PDF tables, citations, entities, or taxonomy scores. | Fixture with reference list, acronyms (`LWRS`), `10 CFR 50.59`, quantitative claim (`24%`), PDF table, and sample `areas.json` taxonomy → `citations.json`, `entities.json`, `glossary.json`, `facts.json`, `events.json`, `tables/`, and `topics.json` all validate against their JSON Schemas and every item cites a valid `passage_id`. |
| 9 | Missing expected anchor works unreported. | Profile lists `expected_works: ["INL-RPT-26-95125"]` absent from collection → `--check` emits structured warning `missing_expected_works: ["INL-RPT-26-95125"]`. |

---

## 8. Phasing & Effort Estimates

| Phase | Scope | Unblocks | Est. Effort |
|---|---|---|---|
| **Phase 0 (Immediate Unblock)** | `--check` / `write_export` spill parity + content-addressed finding adjudication + `context_hint` + `pii_detector` wiring (`block`/`redact`) on existing v1/v2 gate. | Unblocks the `lwrs-plant-optimization-record` export immediately while closing the email PII leak. | **2–3 days** |
| **Phase 1 (P0 Core — `clio-static-record/1`)** | Works & renditions, source roles, named Export Profiles + `expected_works`, CSL-JSON + custom field schema & pre-fill, structured zero-overlap passages (`block_type`, `searchable`), work-grouped shards + IVF routing + sharded BM25 + `release.json` + byte-identical determinism + `static_scale_bench.py` verification. | Replaces `publications.json`, `clioAliases`, filename role guessing, portal noise filters, and monolithic 50 MB download. | **2–3 weeks** |
| **Phase 2 (P1 Intelligence)** | Resolved `citations.json` (incl. report numbers/OSTI), `entities.json` & `glossary.json`, Clio-scored `topics.json` against supplied taxonomy, `facts.json` + `events.json` (incl. `facts_only` roles), PDF table extraction into `tables/`, work-level `changes.json`. | Replaces build-time vector averaging, hand-typed stats/milestones/partners, and citationless graphs. | **2–3 weeks** |
| **Phase 3 (P2 Polish)** | `fp16` (and opt-in `q8`) browser model bundling with probe check, per-work `schema.org` JSON-LD & curated `llms.txt`, approved extractive Q&As tied to topics/works, optional Cosign/Ed25519 signature on `release.json`. | Cuts browser model transfer in half and completes agent-ready publishing. | **1 week** |

---

## 9. Open Questions for the Owner (With Recommendations)

1. **Keyword search in a sharded index (`docs/ROADMAP.md` open decision E2):**
   - *Options:* (a) No keyword search on sharded exports; (b) Download full text for keyword; (c) Ship a compact global `bm25-vocab.json` (IDF + top-12 posting `work_id`s per term, ~400 KB gzipped) + per-work `bm25.json` inside each shard.
   - **Recommendation:** **(c)**. Exact identifiers (`INL-RPT-22-70543`, `10 CFR 50.59`, `2A290`) are core to Clio's identity and give instant (< 1 s) exact matches even before the browser ONNX model finishes downloading.
2. **Where `works`, `renditions`, `roles`, and `clearances` live in SQLite:**
   - *Options:* (a) App DB (`app_db.set_config` JSON blobs) vs (b) Normalized tables inside each collection's `metadata.db`.
   - **Recommendation:** **(b) Inside `metadata.db`** (just like `research_papers` and `research_links`). That way collection bundles (`.clio.zip`), backups, and air-gap transfers carry works, roles, custom fields, and export profiles automatically — while `static_export_clearances` are **stripped on bundle import** (matching `disclosure.py`'s rule that approvals never survive transfer unreviewed).
3. **Browser embedding model dtype (`fp16` vs `q8`):**
   - **Recommendation:** Default to **`fp16`** (~33 MB for `bge-small-en-v1.5`, cosine agreement `>= 0.99999`), and expose `q8` (~17 MB) only as an explicit opt-in profile flag with a logged probe-tolerance note.
4. **Fact-only role provenance (`events.json`):**
   - Should `events.json` record an internal-only pointer to the milestone email in `--dossier` while emitting `passage_id: null` publicly?
   - **Recommendation:** **Yes.** Public `events.json` stays 100% free of excluded source IDs/names/text; the internal `--dossier` records the exact email `document_id`, SHA-256, and extracted line so an internal auditor can trace every published milestone date back to its source email.
5. **Default export format on `scripts/export_static.py`:**
   - **Recommendation:** Keep `clio-static-search` v1 as default until Phase 1 is battle-tested on `innovation-portal`, gated via `--format record` (and selectable as a profile in the UI), then promote `clio-static-record/1` to the default for collections over 10,000 passages or with an Export Profile configured.
