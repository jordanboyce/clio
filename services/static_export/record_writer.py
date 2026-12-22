"""Orchestrator for ``clio-static-record/1`` program-record exports.

Writes a deterministic, work-sharded, schema-validated public research record:
  manifest.json        (zero timestamps; byte-identical on unchanged corpus)
  release.json         (only file carrying export timestamp + provenance)
  works.json           (CSL-JSON superset + custom collection fields)
  renditions.json      (grouped copies/revisions per work)
  routing.json/.bin    (coarse IVF routing centroids + cluster->work map)
  bm25-vocab.json      (compact global IDF + top work postings)
  shards/w-<work_id>/  (passages.jsonl, vectors.bin, bm25.json)
  citations.json       (resolved internal/external citation graph + evidence)
  entities.json        (normalized people, orgs, systems, methods, regulations)
  glossary.json        (acronym expansions + defining passage_id)
  topics.json          (optional supplied taxonomy scored by Clio's stack)
  facts.json           (quantitative claims with passage_ids)
  events.json          (dated events, including fact-only roles with zero text leak)
  tables/              (spreadsheet + PDF-extracted tables)
  graph.json           (multi-lens knowledge graph with deterministic layout)
  insights.json        (enriched showcase cards built from canonical works)
  answers.json         (approved Q&As when present)
  changes.json         (work-level diff against previous export)
  schema-org/*.jsonld  (per-work schema.org JSON-LD)
  llms.txt             (curated per-work index built from records)
  schemas/*.schema.json

Zero network at export time. Nothing weakens the public gate.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from services.collection_bundle import _clio_version
from services.static_export import (
    adjudication,
    answers as static_answers,
    disclosure as disclosure_mod,
    graph as static_graph,
    profiles,
    record_intelligence,
    record_schemas,
    sharding,
    showcase as static_showcase,
    spill_check,
    structure,
)
from services.static_export.addresses import address_settings, clean_public_url, document_link
from services.static_export.common import (
    MANIFEST_FILE,
    PROBE_TOLERANCES,
    RECORD_FORMAT,
    RECORD_VERSION,
    StaticExportError,
)
from services.static_export.vectors import _probe, _read_vectors


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, payload: Any, written: List[Path], *, indent: Optional[int] = 2) -> Dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    if indent is None:
        raw = (json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    else:
        raw = (json.dumps(payload, indent=indent, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    path.write_bytes(raw)
    written.append(path)
    return {"bytes": len(raw), "sha256": _sha256_bytes(raw)}


def _load_research_papers(conn: sqlite3.Connection, doc_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    if not doc_ids:
        return {}
    try:
        marks = ",".join("?" * len(doc_ids))
        rows = conn.execute(f"SELECT * FROM research_papers WHERE document_id IN ({marks})", list(doc_ids)).fetchall()
        return {r["document_id"]: dict(r) for r in rows}
    except sqlite3.OperationalError:
        return {}


def _load_research_refs(conn: sqlite3.Connection, doc_ids: Sequence[str]) -> List[Dict[str, Any]]:
    if not doc_ids:
        return []
    try:
        marks = ",".join("?" * len(doc_ids))
        rows = conn.execute(
            f"SELECT * FROM research_references WHERE document_id IN ({marks}) ORDER BY document_id, ordinal, id",
            list(doc_ids),
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []


def _load_first_pages(conn: sqlite3.Connection, doc_ids: Sequence[str]) -> Dict[str, str]:
    if not doc_ids:
        return {}
    marks = ",".join("?" * len(doc_ids))
    rows = conn.execute(
        f"SELECT document_id, text FROM chunks WHERE document_id IN ({marks}) AND page_number <= 2 "
        f"ORDER BY document_id, page_number, chunk_index, chunk_id",
        list(doc_ids),
    ).fetchall()
    out: Dict[str, List[str]] = {}
    for r in rows:
        did = r["document_id"]
        buf = out.setdefault(did, [])
        if sum(len(x) for x in buf) < 4000:
            buf.append(str(r["text"] or ""))
    return {did: "\n".join(parts) for did, parts in out.items()}


def _load_doc_custom_metadata(conn: sqlite3.Connection, doc_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """Batch-read canonical custom metadata for servable documents in deterministic order."""
    from services.custom_metadata import rows_to_metadata_dict

    wanted = list(dict.fromkeys(d for d in doc_ids if d))
    if not wanted:
        return {}
    grouped: Dict[str, List[Tuple[str, str, int]]] = {}
    try:
        for start in range(0, len(wanted), 500):
            batch = wanted[start:start + 500]
            marks = ",".join("?" * len(batch))
            rows = conn.execute(
                f"SELECT document_id, key, value, is_list FROM document_metadata "
                f"WHERE document_id IN ({marks}) ORDER BY document_id, key, value_norm, value",
                batch,
            ).fetchall()
            for r in rows:
                grouped.setdefault(r["document_id"], []).append((r["key"], r["value"], r["is_list"]))
    except sqlite3.OperationalError:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for did, rows in grouped.items():
        d = rows_to_metadata_dict(rows)
        out[did] = {k: d[k] for k in sorted(d.keys())}
    return out


def _load_doc_chunks(conn: sqlite3.Connection, doc_ids: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    if not doc_ids:
        return {}
    marks = ",".join("?" * len(doc_ids))
    rows = conn.execute(
        f"SELECT id, chunk_id, document_id, page_number, chunk_index, text FROM chunks "
        f"WHERE document_id IN ({marks}) ORDER BY document_id, page_number, chunk_index, chunk_id",
        list(doc_ids),
    ).fetchall()
    by_doc: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_doc.setdefault(r["document_id"], []).append(dict(r))
    return by_doc


def _extract_spreadsheet_tables(conn: sqlite3.Connection, canonical_docs: Dict[str, str]) -> List[Dict[str, Any]]:
    """Export spreadsheet tables belonging to canonical publishable works."""
    from services.csv_safety import safe_cell

    if not canonical_docs:
        return []
    out: List[Dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT table_name, document_id, sheet_name, columns_json FROM csv_schemas ORDER BY table_name"
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    for r in rows:
        did = r["document_id"]
        if did not in canonical_docs:
            continue
        wid = canonical_docs[did]
        tname = r["table_name"]
        try:
            cols_meta = json.loads(r["columns_json"]) if r["columns_json"] else []
            data_rows = conn.execute(f'SELECT * FROM "{tname}" LIMIT 5001').fetchall()
        except (sqlite3.OperationalError, ValueError):
            continue
        if len(data_rows) > 5000:
            continue
        col_names = [c["name"] if isinstance(c, dict) else str(c) for c in cols_meta]
        if not col_names and data_rows:
            col_names = list(data_rows[0].keys())
        clean_rows = [
            [safe_cell(str(dr[c])) if dr[c] is not None else "" for c in col_names]
            for dr in data_rows
        ]
        out.append({
            "schema": "clio-static-table/1",
            "table_id": f"tbl-sheet-{tname}",
            "origin": "spreadsheet",
            "work_id": wid,
            "page": 1,
            "caption": r["sheet_name"] or tname,
            "passage_id": None,
            "columns": [{"name": c, "type": "text"} for c in col_names],
            "rows": clean_rows,
        })
    return out


def _evaluate_record_plan(
    collection_id: str,
    *,
    profile_name: Optional[str] = None,
    profile_override: Optional[Dict[str, Any]] = None,
    pii_policy_override: Optional[str] = None,
    files_base_url: Any = ...,
) -> Dict[str, Any]:
    """Single shared planner for BOTH ``preview_record`` (--check) and ``write_record_export``."""
    from services import static_export

    survey = static_export._survey(collection_id)
    conn: sqlite3.Connection = survey["conn"]
    try:
        if profile_override is not None:
            prof = profiles._validate_profile(
                dict(profile_override),
                str(profile_override.get("name") or profile_name or "default"),
            )
        else:
            prof = dict(profiles.load_profile(collection_id, profile_name))
        if pii_policy_override:
            if pii_policy_override not in profiles.PII_POLICIES:
                raise StaticExportError(f"pii_policy must be one of {', '.join(profiles.PII_POLICIES)}.", "option")
            prof["pii_policy"] = pii_policy_override
            prof["sha256"] = profiles.profile_sha256(prof)

        documents = survey["documents"]
        doc_ids = [d["document_id"] for d in documents]
        base = (
            clean_public_url(files_base_url)
            if files_base_url is not ...
            else (prof.get("files_base_url") or address_settings(collection_id)["files_base_url"])
        )
        repositories = static_export._repositories(collection_id)
        links: Dict[str, Optional[str]] = {}
        for d in documents:
            lnk = document_link(d, base, repositories)
            links[d["document_id"]] = lnk.get("url") if isinstance(lnk, dict) else lnk
        papers = _load_research_papers(conn, doc_ids)
        first_pages = _load_first_pages(conn, doc_ids)
        doc_custom_metadata = _load_doc_custom_metadata(conn, doc_ids)

        all_works, all_renditions, doc_to_work = profiles.resolve_works_and_renditions(
            collection_id,
            documents,
            conn=conn,
            first_pages=first_pages,
            papers=papers,
            links=links,
            custom_metadata=doc_custom_metadata,
            profile=prof,
        )

        role_policy = prof.get("role_policy") or profiles.DEFAULT_ROLE_POLICY
        published_works: List[Dict[str, Any]] = []
        fact_only_works: List[Dict[str, Any]] = []
        excluded_role_count = 0

        for w in all_works:
            pol = role_policy.get(w["role"], "exclude")
            if pol == "publish_full":
                published_works.append(w)
            elif pol == "facts_only":
                fact_only_works.append(w)
            else:
                excluded_role_count += 1

        pub_work_ids = {w["id"] for w in published_works}
        fact_work_ids = {w["id"] for w in fact_only_works}
        published_renditions = [r for r in all_renditions if r["work_id"] in pub_work_ids]

        # Canonical document_id per published work (source of passages & vectors).
        canonical_doc_by_work: Dict[str, str] = {}
        canonical_rend_by_work: Dict[str, str] = {}
        for r in published_renditions:
            if r["is_canonical"]:
                canonical_doc_by_work[r["work_id"]] = r["document_id"]
                canonical_rend_by_work[r["work_id"]] = r["id"]

        # Load chunks for canonical published renditions and fact-only works.
        can_doc_ids = list(canonical_doc_by_work.values())
        chunks_by_doc = _load_doc_chunks(conn, can_doc_ids)

        # Fact-only documents (e.g. milestone emails): loaded in memory ONLY for date extraction,
        # NEVER written to passages, vectors, works.json, or renditions.json.
        fact_doc_ids = [
            r["document_id"]
            for r in all_renditions
            if r["work_id"] in fact_work_ids
        ]
        fact_chunks_by_doc = _load_doc_chunks(conn, fact_doc_ids)
        doc_by_id = {d["document_id"]: d for d in documents}
        fact_only_sources: List[Dict[str, Any]] = []
        for fdid in fact_doc_ids:
            fdoc = doc_by_id.get(fdid) or {}
            ftext = "\n".join(str(c.get("text") or "") for c in fact_chunks_by_doc.get(fdid, []))
            wid = doc_to_work.get(fdid, "")
            fwork = next((w for w in fact_only_works if w["id"] == wid), None)
            # Auto-link to published works referenced by id, report number, or custom milestone_id.
            ftext_upper = ftext.upper()
            matched_pub_wids: List[str] = []
            for pw in published_works:
                cands = [pw["id"], pw.get("number") or ""]
                ms_val = (pw.get("custom") or {}).get("milestone_id")
                if ms_val:
                    cands.append(str(ms_val))
                if any(c and c.upper() in ftext_upper for c in cands):
                    matched_pub_wids.append(pw["id"])
            fact_only_sources.append({
                "document_id": fdid,
                "filename": fdoc.get("filename") or fdid,
                "role": (fwork or {}).get("role") or "email",
                "text": ftext,
                "sha256": fdoc.get("file_hash") or _sha256_bytes(ftext.encode("utf-8")),
                "linked_work_ids": sorted(set(matched_pub_wids)),
            })

        # Map vector rows for semantic models.
        semantic = survey["browser"] is not None
        rows_by_id: Dict[int, int] = {}
        matrix: Optional[np.ndarray] = None
        dimension = 0
        if semantic and can_doc_ids:
            rows_by_id, matrix = _read_vectors(survey["indexes_dir"] / "faiss.index")
            dimension = int(matrix.shape[1])

        work_chunks: Dict[str, List[Dict[str, Any]]] = {}
        for wid in sorted(canonical_doc_by_work.keys()):
            cdid = canonical_doc_by_work[wid]
            enriched: List[Dict[str, Any]] = []
            for ch in chunks_by_doc.get(cdid, []):
                enriched.append({
                    **ch,
                    "vector_row_idx": rows_by_id.get(ch["id"]) if semantic else None,
                })
            work_chunks[wid] = enriched

        redact_pii = prof["pii_policy"] == "redact"
        passages_by_work, pii_redacted_count = structure.build_structured_passages(
            work_chunks, canonical_rend_by_work, redact_pii=redact_pii
        )

        # Spill + PII scan over published passages & work titles (fail-closed unless adjudicated).
        flat_passages = [p for wid in sorted(passages_by_work.keys()) for p in passages_by_work[wid]]
        withheld_names = [d.get("filename") or "" for d in (survey.get("controlled_documents") or [])]
        approved_notice = survey["disclosure"] if survey.get("disclosure_ready") else None
        raw_findings = spill_check.scan_export_content(
            flat_passages,
            [
                {
                    "document_id": canonical_doc_by_work.get(w["id"], w["id"]),
                    "filename": w["id"],
                    "title": w.get("title") or "",
                }
                for w in published_works
            ],
            disclosure=approved_notice,
            withheld_filenames=withheld_names,
            check_pii=(prof["pii_policy"] == "block"),
        )
        active_findings, cleared_findings = adjudication.filter_cleared(collection_id, raw_findings)

        blockers = list(survey["blockers"])
        if active_findings and not any(b["code"] == "spill_check" for b in blockers):
            first = active_findings[0]
            blockers.append({
                "code": "spill_check",
                "message": (
                    f"Export blocked by spill scanner ({len(active_findings)} uncleared finding"
                    f"{'' if len(active_findings) == 1 else 's'}): {first['message']} "
                    f"[{first['finding_id']}, context: {first.get('context_hint', 'unknown')}]"
                ),
            })

        completeness = profiles.check_profile_completeness(all_works, prof)
        field_coverage = profiles.compute_field_coverage(published_works, prof.get("custom_schema") or {})
        warnings: List[Dict[str, Any]] = []
        if completeness["missing_expected_works"]:
            warnings.append({
                "code": "missing_expected_works",
                "works": completeness["missing_expected_works"],
                "message": f"{len(completeness['missing_expected_works'])} expected work(s) missing from collection.",
            })
        if completeness["missing_required_fields"]:
            warnings.append({
                "code": "missing_required_fields",
                "items": completeness["missing_required_fields"],
                "message": f"{len(completeness['missing_required_fields'])} work(s) missing required profile fields.",
            })
        if completeness["invalid_custom_values"]:
            warnings.append({
                "code": "invalid_custom_values",
                "items": completeness["invalid_custom_values"],
                "message": (
                    f"{len(completeness['invalid_custom_values'])} custom metadata value(s) "
                    f"do not match the profile custom_schema."
                ),
            })
        if completeness["missing_custom_fields"]:
            warnings.append({
                "code": "incomplete_custom_fields",
                "fields": completeness["missing_custom_fields"],
                "message": (
                    f"{len(completeness['missing_custom_fields'])} custom_schema field(s) "
                    f"have missing values on one or more published sources."
                ),
            })
        if prof.get("browser_dtype") == "q8":
            warnings.append({
                "code": "browser_dtype_q8",
                "message": "browser_dtype=q8 trades ranking fidelity (~0.990 probe tolerance) for smaller model download.",
            })

        return {
            "survey": survey,
            "profile": prof,
            "blockers": blockers,
            "warnings": warnings,
            "completeness": completeness,
            "field_coverage": field_coverage,
            "published_works": published_works,
            "published_renditions": published_renditions,
            "fact_only_works_count": len(fact_only_works),
            "excluded_role_count": excluded_role_count,
            "canonical_doc_by_work": canonical_doc_by_work,
            "passages_by_work": passages_by_work,
            "flat_passages": flat_passages,
            "fact_only_sources": fact_only_sources,
            "active_findings": active_findings,
            "cleared_findings": cleared_findings,
            "pii_redacted_count": pii_redacted_count,
            "semantic": semantic,
            "matrix": matrix,
            "dimension": dimension,
            "approved_notice": approved_notice,
            "research_refs": _load_research_refs(conn, can_doc_ids),
            "spreadsheet_tables": _extract_spreadsheet_tables(
                conn, {did: wid for wid, did in canonical_doc_by_work.items()}
            ),
        }
    except Exception:
        conn.close()
        raise


def preview_record(
    collection_id: str,
    *,
    profile_name: Optional[str] = None,
    profile_override: Optional[Dict[str, Any]] = None,
    pii_policy_override: Optional[str] = None,
    files_base_url: Any = ...,
) -> Dict[str, Any]:
    """Full --check preview for ``clio-static-record/1`` with 100% gate parity."""
    plan = _evaluate_record_plan(
        collection_id,
        profile_name=profile_name,
        profile_override=profile_override,
        pii_policy_override=pii_policy_override,
        files_base_url=files_base_url,
    )
    try:
        survey = plan["survey"]
        prof = plan["profile"]
        searchable = sum(1 for p in plan["flat_passages"] if p["searchable"])
        return {
            "format": RECORD_FORMAT,
            "version": RECORD_VERSION,
            "collection_id": collection_id,
            "name": survey["collection"].get("name"),
            "profile": {"name": prof["name"], "version": prof["version"], "sha256": prof["sha256"]},
            "ready": not plan["blockers"],
            "blockers": plan["blockers"],
            "warnings": plan["warnings"],
            "counts": {
                "works": len(plan["published_works"]),
                "renditions": len(plan["published_renditions"]),
                "passages": len(plan["flat_passages"]),
                "searchable_passages": searchable,
                "fact_only_sources": plan["fact_only_works_count"],
                "excluded_by_role": plan["excluded_role_count"],
                "held_excluded": survey["held"],
                "controlled_excluded": survey["controlled_excluded"],
            },
            "spill_findings": plan["active_findings"],
            "cleared_findings": plan["cleared_findings"],
            "cleared_findings_count": len(plan["cleared_findings"]),
            "pii_redacted_passages_count": plan["pii_redacted_count"],
            "missing_required_fields": plan["completeness"]["missing_required_fields"],
            "missing_expected_works": plan["completeness"]["missing_expected_works"],
            "invalid_custom_values": plan["completeness"]["invalid_custom_values"],
            "missing_custom_fields": plan["completeness"]["missing_custom_fields"],
            "field_coverage": plan["field_coverage"],
        }
    finally:
        plan["survey"]["conn"].close()


def write_record_export(
    collection_id: str,
    out_dir: Path,
    *,
    confirm_public: bool = False,
    profile_name: Optional[str] = None,
    profile_override: Optional[Dict[str, Any]] = None,
    pii_policy_override: Optional[str] = None,
    taxonomy: Optional[Dict[str, Any]] = None,
    query_embedder: Any = None,
    reranker: Any = None,
    files_base_url: Any = ...,
    previous_dir: Optional[Path] = None,
    approved_by: Optional[List[str]] = None,
    released_at: Optional[str] = None,
    dossier_path: Optional[Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Write a complete, deterministic ``clio-static-record/1`` export to ``out_dir``."""
    from services.indexer_manager import indexer_manager

    cached = indexer_manager._indexers.get(collection_id)
    if cached is not None:
        try:
            cached.vector_store.save()
        except Exception:  # noqa: BLE001
            pass

    plan = _evaluate_record_plan(
        collection_id,
        profile_name=profile_name,
        profile_override=profile_override,
        pii_policy_override=pii_policy_override,
        files_base_url=files_base_url,
    )
    survey = plan["survey"]
    conn: sqlite3.Connection = survey["conn"]
    written: List[Path] = []
    try:
        if plan["blockers"]:
            first = plan["blockers"][0]
            raise StaticExportError(first["message"], first["code"])
        if not confirm_public:
            raise StaticExportError(
                "Confirm that everything in this collection is cleared for public release.", "confirm"
            )

        out_dir.mkdir(parents=True, exist_ok=True)
        prof = plan["profile"]
        works = plan["published_works"]
        renditions = plan["published_renditions"]
        passages_by_work = plan["passages_by_work"]
        flat_passages = plan["flat_passages"]
        site_url = prof.get("site_url") or address_settings(collection_id).get("site_url")

        # 1. Shards + IVF routing + BM25 vocab
        shard_info = sharding.write_work_shards_and_routing(
            out_dir,
            passages_by_work,
            matrix=plan["matrix"],
            dimension=plan["dimension"],
            semantic=plan["semantic"],
            written=written,
        )

        files_index: Dict[str, Dict[str, Any]] = {
            "routing": shard_info["routing"],
            "bm25_vocab": shard_info["bm25_vocab"],
        }
        if shard_info["routing_vectors"]:
            files_index["routing_vectors"] = shard_info["routing_vectors"]

        # 2. works.json & renditions.json
        works_payload = {
            "schema": "clio-static-works/1",
            "custom_schema": prof.get("custom_schema") or {},
            "works": works,
        }
        files_index["works"] = {"file": "works.json", **_write_json(out_dir / "works.json", works_payload, written)}

        renditions_payload = {
            "schema": "clio-static-renditions/1",
            "policy": prof["rendition_policy"],
            "renditions": renditions,
        }
        files_index["renditions"] = {
            "file": "renditions.json",
            **_write_json(out_dir / "renditions.json", renditions_payload, written),
        }

        # 3. P1 Intelligence: citations, entities, glossary, topics, facts, events, tables, changes
        citations_payload = record_intelligence.build_citations(
            works, flat_passages, research_refs=plan["research_refs"]
        )
        files_index["citations"] = {
            "file": "citations.json",
            **_write_json(out_dir / "citations.json", citations_payload, written),
        }

        entities_payload, glossary_payload = record_intelligence.build_entities_and_glossary(works, flat_passages)
        files_index["entities"] = {
            "file": "entities.json",
            **_write_json(out_dir / "entities.json", entities_payload, written),
        }
        files_index["glossary"] = {
            "file": "glossary.json",
            **_write_json(out_dir / "glossary.json", glossary_payload, written),
        }

        if taxonomy:
            passage_vectors: Optional[Dict[str, np.ndarray]] = None
            if plan["semantic"] and plan["matrix"] is not None:
                mat = plan["matrix"]
                passage_vectors = {
                    p["id"]: mat[int(p["source_vector_row"])]
                    for p in flat_passages
                    if p.get("source_vector_row") is not None
                }
            topics_payload = record_intelligence.score_taxonomy(
                taxonomy,
                works,
                flat_passages,
                passage_vectors=passage_vectors,
                query_embedder=query_embedder,
                reranker=reranker,
            )
            files_index["topics"] = {
                "file": "topics.json",
                **_write_json(out_dir / "topics.json", topics_payload, written),
            }

        facts_payload, events_payload, dossier_fact_notes = record_intelligence.extract_facts_and_events(
            works, flat_passages, fact_only_sources=plan["fact_only_sources"]
        )
        files_index["facts"] = {"file": "facts.json", **_write_json(out_dir / "facts.json", facts_payload, written)}
        files_index["events"] = {"file": "events.json", **_write_json(out_dir / "events.json", events_payload, written)}

        # Tables: spreadsheets + PDF-extracted tables
        all_tables = list(plan["spreadsheet_tables"]) + record_intelligence.extract_pdf_tables(flat_passages)
        all_tables.sort(key=lambda t: (t["work_id"], t.get("page") or 0, t["table_id"]))
        table_entries: List[Dict[str, Any]] = []
        if all_tables:
            tables_dir = out_dir / "tables"
            tables_dir.mkdir(parents=True, exist_ok=True)
            for tbl in all_tables:
                tfile = f"tables/{tbl['table_id']}.json"
                meta = _write_json(out_dir / tfile, tbl, written)
                table_entries.append({
                    "table_id": tbl["table_id"],
                    "work_id": tbl["work_id"],
                    "origin": tbl["origin"],
                    "caption": tbl["caption"],
                    "page": tbl.get("page"),
                    "passage_id": tbl.get("passage_id"),
                    "file": tfile,
                    **meta,
                })
        tables_index = {"schema": "clio-static-tables/1", "tables": table_entries}
        files_index["tables"] = {
            "file": "tables/index.json",
            **_write_json(out_dir / "tables" / "index.json", tables_index, written),
        }

        # Work-level changes.json
        prev_works = prev_rends = prev_rel_sha = None
        if previous_dir and previous_dir.is_dir():
            try:
                prev_works = json.loads((previous_dir / "works.json").read_text(encoding="utf-8")).get("works")
            except (OSError, ValueError):
                pass
            try:
                prev_rends = json.loads((previous_dir / "renditions.json").read_text(encoding="utf-8")).get("renditions")
            except (OSError, ValueError):
                pass
            try:
                prev_rel_bytes = (previous_dir / "release.json").read_bytes()
                prev_rel_sha = _sha256_bytes(prev_rel_bytes)
            except OSError:
                pass
        changes_payload = record_intelligence.build_work_changes(
            works,
            renditions,
            previous_works=prev_works,
            previous_renditions=prev_rends,
            previous_release_sha256=prev_rel_sha,
        )
        files_index["changes"] = {
            "file": "changes.json",
            **_write_json(out_dir / "changes.json", changes_payload, written),
        }

        # 4. P2: schema.org JSON-LD per work + curated llms.txt + JSON Schemas
        schema_org_files: List[Dict[str, Any]] = []
        for w in works:
            ld = record_intelligence.build_schema_org(w, site_url=site_url)
            rel_file = f"schema-org/{w['id']}.jsonld"
            meta = _write_json(out_dir / rel_file, ld, written)
            schema_org_files.append({"work_id": w["id"], "file": rel_file, **meta})

        llms_text = record_intelligence.build_curated_llms(
            {"name": survey["collection"].get("name"), "description": survey["collection"].get("description") or ""},
            works,
            site_url=site_url,
        )
        llms_bytes = llms_text.encode("utf-8")
        (out_dir / "llms.txt").write_bytes(llms_bytes)
        written.append(out_dir / "llms.txt")
        files_index["llms"] = {"file": "llms.txt", "bytes": len(llms_bytes), "sha256": _sha256_bytes(llms_bytes)}

        schema_files = record_schemas.write_schemas(out_dir)
        for sf in schema_files:
            written.append(out_dir / sf["file"])

        # 5. Deterministic manifest.json (ZERO wall-clock timestamps!)
        browser = survey["browser"]
        model = survey["model"]
        browser_dtype = prof.get("browser_dtype") or "fp16"
        if plan["semantic"] and browser:
            embedding_block: Dict[str, Any] = {
                "model": browser["clio_model"],
                "dimension": plan["dimension"],
                "pooling": browser["pooling"],
                "normalization": "l2",
                "metric": "inner_product",
                "query_prefix": "Represent this sentence for searching relevant passages: "
                if browser["clio_model"] == "BAAI/bge-small-en-v1.5"
                else "",
                "search": "meaning",
                "browser": {
                    "model": browser["model"],
                    "dtype": browser_dtype,
                    "probe_tolerance": PROBE_TOLERANCES.get(browser_dtype, 0.999),
                },
                "probe": _probe(browser["clio_model"], plan["dimension"]),
            }
        else:
            embedding_block = {
                "model": model.get("model"),
                "dimension": 0,
                "search": "keywords",
                "browser": None,
                "probe": None,
                "reason": survey.get("keywords_reason"),
            }

        manifest: Dict[str, Any] = {
            "$schema": "./schemas/manifest.schema.json",
            "format": RECORD_FORMAT,
            "version": RECORD_VERSION,
            "profile": {"name": prof["name"], "version": prof["version"], "sha256": prof["sha256"]},
            "collection": {
                "id": collection_id,
                "name": survey["collection"].get("name") or collection_id,
                "description": survey["collection"].get("description") or "",
            },
            "embedding": embedding_block,
            "counts": {
                "works": len(works),
                "renditions": len(renditions),
                "passages": len(flat_passages),
                "searchable_passages": shard_info["searchable_passages"],
                "shards": len(shard_info["shards"]),
                "tables": len(table_entries),
                "facts": len(facts_payload["facts"]),
                "events": len(events_payload["events"]),
            },
            "field_coverage": plan["field_coverage"],
            "files": files_index,
            "shards": shard_info["shards"],
            "schema_org": schema_org_files,
            "schemas": schema_files,
        }
        if plan["approved_notice"]:
            manifest["disclosure"] = disclosure_mod.public_entry(
                plan["approved_notice"], fallback_markings=survey.get("controlled_markings") or ()
            )

        manifest_meta = _write_json(out_dir / MANIFEST_FILE, manifest, written)

        # 6. release.json (ONLY file carrying export timestamp + provenance)
        release_payload = {
            "$schema": "./schemas/release.schema.json",
            "schema": "clio-static-release/1",
            "released_at": released_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "approved_by": list(approved_by or ["operator"]),
            "review_mode": disclosure_mod.review_mode(),
            "clio_version": _clio_version(),
            "profile": {"name": prof["name"], "version": prof["version"], "sha256": prof["sha256"]},
            "includes": sorted(files_index.keys()),
            "gate_summary": {
                "cleared_findings_count": len(plan["cleared_findings"]),
                "pii_redacted_passages_count": plan["pii_redacted_count"],
                "pii_policy": prof["pii_policy"],
            },
            "manifest_sha256": manifest_meta["sha256"],
            "signature": None,
        }
        _write_json(out_dir / "release.json", release_payload, written)

        # Optional internal review dossier (strictly outside out_dir)
        if dossier_path is not None:
            dossier_md = disclosure_mod.build_review_dossier(collection_id)
            if dossier_fact_notes:
                dossier_md += "\n## 5. Fact-Only Source Traceability (Internal Eyes Only)\n\n"
                for note in dossier_fact_notes:
                    dossier_md += (
                        f"- Event `{note.get('event_id')}` ({note.get('date')}): "
                        f"extracted from `{note.get('source_filename')}` (`{note.get('source_document_id')}`, "
                        f"sha256 `{str(note.get('source_sha256') or '')[:12]}`)\n"
                    )
            dossier_path.parent.mkdir(parents=True, exist_ok=True)
            dossier_path.write_text(dossier_md, encoding="utf-8", newline="\n")

        detail = {
            "format": RECORD_FORMAT,
            "version": RECORD_VERSION,
            "profile": prof["name"],
            "profile_sha256": prof["sha256"],
            "works": len(works),
            "renditions": len(renditions),
            "passages": len(flat_passages),
            "searchable_passages": shard_info["searchable_passages"],
            "cleared_findings_count": len(plan["cleared_findings"]),
            "pii_redacted_passages_count": plan["pii_redacted_count"],
            "manifest_sha256": manifest_meta["sha256"],
            "confirmed_public": True,
        }
        return manifest, detail
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
