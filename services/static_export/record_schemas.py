"""JSON Schema (Draft 2020-12) definitions for ``clio-static-record/1`` exports.

Zero-network, deterministic schema registry and canonical writer. Every schema
file written by ``write_schemas()`` uses sorted keys, UTF-8 encoding, and LF
line endings so unchanged exports produce zero-byte diffs.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_ID_BASE = "https://clio.local/schemas/clio-static-record/1"


def _schema(
    filename: str,
    title: str,
    description: str,
    *,
    required: List[str],
    properties: Dict[str, Any],
    additional_properties: Any = True,
) -> Dict[str, Any]:
    return {
        "$schema": DRAFT_2020_12,
        "$id": f"{SCHEMA_ID_BASE}/{filename}",
        "title": title,
        "description": description,
        "type": "object",
        "required": required,
        "properties": properties,
        "additionalProperties": additional_properties,
    }


_FILE_ENTRY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["file", "bytes", "sha256"],
    "properties": {
        "file": {"type": "string", "minLength": 1},
        "bytes": {"type": "integer", "minimum": 0},
        "sha256": {"type": "string", "minLength": 1},
    },
    "additionalProperties": True,
}

_PROFILE_REF_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["name", "version", "sha256"],
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "version": {"type": "string", "minLength": 1},
        "sha256": {"type": "string", "minLength": 1},
    },
    "additionalProperties": True,
}

MANIFEST_SCHEMA: Dict[str, Any] = _schema(
    "manifest.schema.json",
    "Clio Static Record Manifest",
    "Deterministic manifest for clio-static-record/1 exports. Ephemeral wall-clock timestamps are forbidden.",
    required=["format", "version", "profile", "collection", "embedding", "counts", "files", "shards"],
    properties={
        "$schema": {"type": "string"},
        "format": {"const": "clio-static-record"},
        "version": {"const": 1},
        "profile": _PROFILE_REF_SCHEMA,
        "collection": {
            "type": "object",
            "required": ["id", "name"],
            "properties": {
                "id": {"type": "string", "minLength": 1},
                "name": {"type": "string", "minLength": 1},
                "description": {"type": ["string", "null"]},
            },
            "additionalProperties": True,
        },
        "embedding": {
            "type": ["object", "null"],
            "properties": {
                "model": {"type": ["string", "null"]},
                "dimension": {"type": "integer", "minimum": 0},
                "pooling": {"type": "string"},
                "normalization": {"type": "string"},
                "query_prefix": {"type": ["string", "null"]},
                "browser": {
                    "type": ["object", "null"],
                    "properties": {
                        "model": {"type": "string"},
                        "dtype": {"type": "string", "enum": ["fp32", "fp16", "q8"]},
                        "probe_tolerance": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    },
                    "additionalProperties": True,
                },
                "probe": {
                    "type": ["object", "null"],
                    "properties": {
                        "text": {"type": "string"},
                        "vector": {"type": "array", "items": {"type": "number"}},
                    },
                    "additionalProperties": True,
                },
            },
            "additionalProperties": True,
        },
        "counts": {
            "type": "object",
            "required": ["works", "renditions", "passages", "searchable_passages", "shards"],
            "properties": {
                "works": {"type": "integer", "minimum": 0},
                "renditions": {"type": "integer", "minimum": 0},
                "passages": {"type": "integer", "minimum": 0},
                "searchable_passages": {"type": "integer", "minimum": 0},
                "shards": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": True,
        },
        "field_coverage": {
            "type": "object",
            "required": ["total_works", "fields"],
            "properties": {
                "total_works": {"type": "integer", "minimum": 0},
                "fields": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "object",
                        "required": ["populated", "coverage", "distinct_values"],
                        "properties": {
                            "populated": {"type": "integer", "minimum": 0},
                            "coverage": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                            "distinct_values": {"type": "integer", "minimum": 0},
                            "type": {
                                "type": "string",
                                "enum": [
                                    "string",
                                    "string_list",
                                    "enum",
                                    "ordered_enum",
                                    "date",
                                    "number",
                                ],
                            },
                            "role": {
                                "type": "string",
                                "enum": ["sector", "group", "stage", "tag", "label"],
                            },
                            "ordered_values": {
                                "type": "array",
                                "items": {"type": "string", "minLength": 1},
                            },
                            "labels": {
                                "type": "object",
                                "additionalProperties": {"type": "string"},
                            },
                            "invalid_values": {"type": "integer", "minimum": 0},
                        },
                        "additionalProperties": True,
                    },
                },
            },
            "additionalProperties": True,
        },
        "files": {
            "type": "object",
            "additionalProperties": _FILE_ENTRY_SCHEMA,
        },
        "shards": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "work_id",
                    "passages_file",
                    "passages_sha256",
                    "passage_count",
                    "searchable_count",
                ],
                "properties": {
                    "work_id": {"type": "string", "minLength": 1},
                    "passages_file": {"type": "string", "minLength": 1},
                    "passages_sha256": {"type": "string", "minLength": 1},
                    "vectors_file": {"type": ["string", "null"]},
                    "vectors_sha256": {"type": ["string", "null"]},
                    "vectors_scale": {"type": ["number", "null"]},
                    "bm25_file": {"type": ["string", "null"]},
                    "bm25_sha256": {"type": ["string", "null"]},
                    "passage_count": {"type": "integer", "minimum": 0},
                    "searchable_count": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": True,
            },
        },
        # Explicitly forbid wall-clock timestamps inside manifest.json.
        "exported_at": False,
        "released_at": False,
        "generated_at": False,
        "created_at": False,
        "timestamp": False,
    },
)

WORKS_SCHEMA: Dict[str, Any] = _schema(
    "works.schema.json",
    "Clio Static Record Works",
    "CSL-JSON superset of exported canonical works plus collection-defined custom fields.",
    required=["schema", "works"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-works/1"},
        "custom_schema": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": [
                            "string",
                            "string_list",
                            "enum",
                            "ordered_enum",
                            "date",
                            "number",
                            "integer",
                        ],
                    },
                    "values": {"type": "array", "items": {"type": "string", "minLength": 1}},
                    "enum": {"type": "array"},
                    "labels": {"type": "object", "additionalProperties": {"type": "string"}},
                    "role": {
                        "type": "string",
                        "enum": ["sector", "group", "stage", "tag", "label"],
                    },
                    "required_for": {"type": "array", "items": {"type": "string"}},
                    "description": {"type": "string"},
                },
                "additionalProperties": True,
            },
        },
        "works": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "id",
                    "type",
                    "role",
                    "title",
                    "canonical_rendition_id",
                    "custom",
                    "field_status",
                ],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "type": {"type": "string", "minLength": 1},
                    "role": {
                        "type": "string",
                        "enum": [
                            "report",
                            "plan",
                            "presentation",
                            "email",
                            "letter",
                            "briefing",
                            "dataset",
                            "appendix",
                            "other",
                        ],
                    },
                    "title": {"type": "string"},
                    "author": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "family": {"type": ["string", "null"]},
                                "given": {"type": ["string", "null"]},
                                "literal": {"type": ["string", "null"]},
                                "suffix": {"type": ["string", "null"]},
                                "affiliation": {"type": ["string", "null"]},
                                "orcid": {"type": ["string", "null"]},
                            },
                            "additionalProperties": True,
                        },
                    },
                    "issued": {
                        "type": ["object", "null"],
                        "properties": {
                            "date-parts": {
                                "type": "array",
                                "items": {
                                    "type": "array",
                                    "items": {"type": "integer"},
                                },
                            },
                        },
                        "additionalProperties": True,
                    },
                    "publisher": {"type": ["string", "null"]},
                    "number": {"type": ["string", "null"]},
                    "version": {"type": ["string", "null"]},
                    "DOI": {"type": ["string", "null"]},
                    "OSTI": {"type": ["string", "null"]},
                    "URL": {"type": ["string", "null"]},
                    "abstract": {"type": ["string", "null"]},
                    "keyword": {"type": "array", "items": {"type": "string"}},
                    "license": {"type": ["string", "null"]},
                    "release_status": {"type": ["string", "null"]},
                    "canonical_rendition_id": {"type": ["string", "null"]},
                    "superseded_by": {"type": ["string", "null"]},
                    "custom": {"type": "object"},
                    "field_status": {
                        "type": "object",
                        "additionalProperties": {
                            "type": "string",
                            "enum": ["suggested", "confirmed", "missing"],
                        },
                    },
                    "schema_org_type": {
                        "type": ["string", "null"],
                        "enum": [
                            "Report",
                            "ScholarlyArticle",
                            "Dataset",
                            "CreativeWork",
                            "PresentationDigitalDocument",
                            "Message",
                            None,
                        ],
                    },
                },
                "additionalProperties": True,
            },
        },
    },
)

RENDITIONS_SCHEMA: Dict[str, Any] = _schema(
    "renditions.schema.json",
    "Clio Static Record Renditions",
    "Grouped file renditions (canonical and alternates) per exported work.",
    required=["schema", "policy", "renditions"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-renditions/1"},
        "policy": {"type": "string", "enum": ["canonical_only", "all_grouped"]},
        "renditions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "work_id", "document_id", "filename", "kind", "is_canonical", "sha256"],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "work_id": {"type": "string", "minLength": 1},
                    "document_id": {"type": "string", "minLength": 1},
                    "filename": {"type": "string", "minLength": 1},
                    "kind": {"type": "string", "minLength": 1},
                    "revision": {"type": ["string", "null"]},
                    "is_canonical": {"type": "boolean"},
                    "pages": {"type": ["integer", "null"], "minimum": 0},
                    "sha256": {"type": "string", "minLength": 1},
                    "public_url": {"type": ["string", "null"]},
                },
                "additionalProperties": True,
            },
        },
    },
)

PASSAGE_SCHEMA: Dict[str, Any] = _schema(
    "passage.schema.json",
    "Clio Static Record Passage",
    "One non-overlapping structured passage line inside shards/w-<work_id>/passages.jsonl.",
    required=[
        "id",
        "work_id",
        "rendition_id",
        "page_start",
        "page_end",
        "block_type",
        "searchable",
        "text",
    ],
    properties={
        "id": {"type": "string", "minLength": 1},
        "work_id": {"type": "string", "minLength": 1},
        "rendition_id": {"type": "string", "minLength": 1},
        "page_start": {"type": ["integer", "null"], "minimum": 0},
        "page_end": {"type": ["integer", "null"], "minimum": 0},
        "char_start": {"type": ["integer", "null"], "minimum": 0},
        "char_end": {"type": ["integer", "null"], "minimum": 0},
        "prev_id": {"type": ["string", "null"]},
        "next_id": {"type": ["string", "null"]},
        "section_path": {"type": "array", "items": {"type": "string"}},
        "block_type": {
            "type": "string",
            "enum": [
                "body",
                "heading",
                "table",
                "figure_caption",
                "references",
                "toc",
                "front_matter",
                "disclaimer",
                "boilerplate",
                "acknowledgments",
            ],
        },
        "quality": {
            "type": "object",
            "properties": {
                "score": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "ocr_confidence": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0},
                "boilerplate_docs": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": True,
        },
        "language": {"type": ["string", "null"]},
        "searchable": {"type": "boolean"},
        "vector_row": {"type": ["integer", "null"], "minimum": 0},
        "text": {"type": "string"},
    },
)

ROUTING_SCHEMA: Dict[str, Any] = _schema(
    "routing.schema.json",
    "Clio Static Record Routing Index",
    "Coarse IVF cluster centroid metadata, shard directory, and optional BM25 routing vocabulary.",
    required=["schema", "method", "clusters", "dimension", "dtype", "scale", "default_nprobe", "cluster_shards"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-routing/1"},
        "method": {"type": "string", "enum": ["ivf_flat", "bm25_only", "none"]},
        "clusters": {"type": "integer", "minimum": 0},
        "dimension": {"type": "integer", "minimum": 0},
        "dtype": {"type": ["string", "null"], "enum": ["int8", "float16", "float32", None]},
        "scale": {"type": ["number", "null"]},
        "default_nprobe": {"type": "integer", "minimum": 0},
        "centroids_file": {"type": ["string", "null"]},
        "cluster_shards": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["cluster", "work_ids", "passage_count"],
                "properties": {
                    "cluster": {"type": "integer", "minimum": 0},
                    "work_ids": {"type": "array", "items": {"type": "string"}},
                    "passage_count": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": True,
            },
        },
        "bm25": {
            "type": ["object", "null"],
            "properties": {
                "enabled": {"type": "boolean"},
                "vocab_file": {"type": ["string", "null"]},
                "doc_count": {"type": "integer", "minimum": 0},
                "avgdl": {"type": "number", "minimum": 0.0},
            },
            "additionalProperties": True,
        },
    },
)

CITATIONS_SCHEMA: Dict[str, Any] = _schema(
    "citations.schema.json",
    "Clio Static Record Citations",
    "Resolved internal and external citation graph with citing passage evidence.",
    required=["schema", "edges"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-citations/1"},
        "edges": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "source_work_id",
                    "target_work_id",
                    "target_external",
                    "resolved_via",
                    "count",
                    "evidence_passage_ids",
                ],
                "properties": {
                    "source_work_id": {"type": "string", "minLength": 1},
                    "target_work_id": {"type": ["string", "null"]},
                    "target_external": {
                        "type": ["object", "string", "null"],
                        "properties": {
                            "kind": {"type": "string"},
                            "identifier": {"type": "string"},
                            "doi": {"type": ["string", "null"]},
                            "osti": {"type": ["string", "null"]},
                            "report_number": {"type": ["string", "null"]},
                            "url": {"type": ["string", "null"]},
                            "title": {"type": ["string", "null"]},
                        },
                        "additionalProperties": True,
                    },
                    "resolved_via": {"type": "string", "minLength": 1},
                    "count": {"type": "integer", "minimum": 1},
                    "reference_ordinal": {"type": ["integer", "null"], "minimum": 0},
                    "evidence_passage_ids": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "uniqueItems": True,
                    },
                },
                "additionalProperties": True,
            },
        },
    },
)

ENTITIES_SCHEMA: Dict[str, Any] = _schema(
    "entities.schema.json",
    "Clio Static Record Entities",
    "Normalized typed entities extracted from exported works and passages.",
    required=["schema", "entities"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-entities/1"},
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "kind", "canonical", "aliases", "work_ids", "mention_passage_ids"],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "kind": {
                        "type": "string",
                        "enum": [
                            "person",
                            "organization",
                            "system_component",
                            "method_technology",
                            "regulation",
                        ],
                    },
                    "canonical": {"type": "string", "minLength": 1},
                    "aliases": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                    "work_ids": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                    "mention_passage_ids": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
                },
                "additionalProperties": True,
            },
        },
    },
)

GLOSSARY_SCHEMA: Dict[str, Any] = _schema(
    "glossary.schema.json",
    "Clio Static Record Glossary",
    "Extracted acronym definitions and corpus mention counts from exported passages.",
    required=["schema", "terms"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-glossary/1"},
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["acronym", "expansion", "defining_passage_id", "mention_count"],
                "properties": {
                    "acronym": {"type": "string", "minLength": 2},
                    "expansion": {"type": "string", "minLength": 2},
                    "defining_passage_id": {"type": ["string", "null"]},
                    "mention_count": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": True,
            },
        },
    },
)

TOPICS_SCHEMA: Dict[str, Any] = _schema(
    "topics.schema.json",
    "Clio Static Record Topics",
    "Site-supplied taxonomy scored deterministically over exported works and passages.",
    required=["schema", "taxonomy_sha256", "scoring_pipeline", "topics", "uncovered_topic_ids"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-topics/1"},
        "taxonomy_sha256": {"type": "string", "minLength": 1},
        "scoring_pipeline": {"type": "string", "minLength": 1},
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["topic_id", "area_id", "label", "work_scores"],
                "properties": {
                    "topic_id": {"type": "string", "minLength": 1},
                    "area_id": {"type": ["string", "null"]},
                    "label": {"type": "string"},
                    "work_scores": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["work_id", "score", "evidence_passage_ids"],
                            "properties": {
                                "work_id": {"type": "string", "minLength": 1},
                                "score": {"type": "number"},
                                "evidence_passage_ids": {
                                    "type": "array",
                                    "items": {"type": "string", "minLength": 1},
                                    "uniqueItems": True,
                                },
                            },
                            "additionalProperties": True,
                        },
                    },
                },
                "additionalProperties": True,
            },
        },
        "uncovered_topic_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
    },
)

FACTS_SCHEMA: Dict[str, Any] = _schema(
    "facts.schema.json",
    "Clio Static Record Facts",
    "Quantitative claims extracted from exported searchable passages with verification status.",
    required=["schema", "facts"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-facts/1"},
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "id",
                    "work_id",
                    "passage_id",
                    "value",
                    "unit",
                    "metric",
                    "direction",
                    "baseline",
                    "quote",
                    "status",
                    "verified_by",
                ],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "work_id": {"type": "string", "minLength": 1},
                    "passage_id": {"type": "string", "minLength": 1},
                    "value": {"type": ["number", "string"]},
                    "unit": {"type": ["string", "null"]},
                    "metric": {"type": "string"},
                    "direction": {
                        "type": ["string", "null"],
                        "enum": ["increase", "decrease", "neutral", "range", None],
                    },
                    "baseline": {"type": ["string", "null"]},
                    "quote": {"type": "string"},
                    "status": {"type": "string", "enum": ["extracted", "verified"]},
                    "verified_by": {"type": ["string", "null"]},
                },
                "additionalProperties": True,
            },
        },
    },
)

EVENTS_SCHEMA: Dict[str, Any] = _schema(
    "events.schema.json",
    "Clio Static Record Events",
    "Dated timeline events from works, passages, and privacy-stripped fact-only sources.",
    required=["schema", "events"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-events/1"},
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "kind", "date", "date_precision", "label", "work_id", "evidence"],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "kind": {
                        "type": "string",
                        "enum": [
                            "published",
                            "milestone_completed",
                            "demonstration",
                            "deployment",
                            "review",
                            "other",
                        ],
                    },
                    "date": {
                        "type": "string",
                        "pattern": r"^\d{4}(?:-\d{2}(?:-\d{2})?)?$",
                    },
                    "date_precision": {"type": "string", "enum": ["year", "month", "day"]},
                    "label": {"type": "string", "minLength": 1},
                    "work_id": {"type": ["string", "null"]},
                    "evidence": {
                        "type": "object",
                        "required": ["mode", "passage_id"],
                        "properties": {
                            "mode": {
                                "type": "string",
                                "enum": ["passage", "work_metadata", "fact_only_source"],
                            },
                            "passage_id": {"type": ["string", "null"]},
                            "attested_by_profile": {"type": ["boolean", "string", "null"]},
                        },
                        "additionalProperties": False,
                    },
                },
                "additionalProperties": True,
            },
        },
    },
)

TABLE_SCHEMA: Dict[str, Any] = _schema(
    "table.schema.json",
    "Clio Static Record Table",
    "Structured typed table extracted from a spreadsheet or PDF passage with formula-safe cells.",
    required=["table_id", "origin", "work_id", "columns", "rows"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-table/1"},
        "table_id": {"type": "string", "minLength": 1},
        "origin": {"type": "string", "enum": ["spreadsheet", "pdf_table"]},
        "work_id": {"type": "string", "minLength": 1},
        "page": {"type": ["integer", "null"], "minimum": 0},
        "caption": {"type": ["string", "null"]},
        "passage_id": {"type": ["string", "null"]},
        "sheet": {"type": ["string", "null"]},
        "columns": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["name", "type"],
                "properties": {
                    "name": {"type": "string"},
                    "type": {
                        "type": "string",
                        "enum": ["text", "integer", "number", "boolean", "date"],
                    },
                },
                "additionalProperties": True,
            },
        },
        "rows": {
            "type": "array",
            "items": {
                "type": "array",
                "items": {"type": ["string", "number", "integer", "boolean", "null"]},
            },
        },
    },
)

CHANGES_SCHEMA: Dict[str, Any] = _schema(
    "changes.schema.json",
    "Clio Static Record Changes",
    "Deterministic work-level changelog strictly over exported works.",
    required=["schema", "previous_release_sha256", "works"],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-changes/1"},
        "previous_release_sha256": {"type": ["string", "null"]},
        "works": {
            "type": "object",
            "required": ["added", "changed", "superseded", "removed"],
            "properties": {
                "added": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "uniqueItems": True,
                },
                "changed": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["work_id", "changed_renditions", "changed_fields"],
                        "properties": {
                            "work_id": {"type": "string", "minLength": 1},
                            "changed_renditions": {
                                "type": "array",
                                "items": {"type": "string", "minLength": 1},
                                "uniqueItems": True,
                            },
                            "changed_fields": {
                                "type": "array",
                                "items": {"type": "string", "minLength": 1},
                                "uniqueItems": True,
                            },
                        },
                        "additionalProperties": True,
                    },
                },
                "superseded": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["work_id", "replaced_by"],
                        "properties": {
                            "work_id": {"type": "string", "minLength": 1},
                            "replaced_by": {"type": "string", "minLength": 1},
                        },
                        "additionalProperties": True,
                    },
                },
                "removed": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "uniqueItems": True,
                },
            },
            "additionalProperties": False,
        },
    },
)

RELEASE_SCHEMA: Dict[str, Any] = _schema(
    "release.schema.json",
    "Clio Static Record Release",
    "Release provenance metadata. The only file in clio-static-record/1 carrying a wall-clock timestamp.",
    required=[
        "schema",
        "released_at",
        "approved_by",
        "review_mode",
        "clio_version",
        "profile",
        "includes",
        "gate_summary",
        "manifest_sha256",
        "signature",
    ],
    properties={
        "$schema": {"type": "string"},
        "schema": {"const": "clio-static-release/1"},
        "released_at": {"type": "string", "minLength": 1},
        "approved_by": {"type": "array", "items": {"type": "string"}},
        "review_mode": {"type": "string", "minLength": 1},
        "clio_version": {"type": "string", "minLength": 1},
        "profile": _PROFILE_REF_SCHEMA,
        "includes": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        "gate_summary": {
            "type": "object",
            "required": ["cleared_findings_count", "pii_redacted_passages_count"],
            "properties": {
                "cleared_findings_count": {"type": "integer", "minimum": 0},
                "pii_redacted_passages_count": {"type": "integer", "minimum": 0},
                # Counts only: never leak finding text, terms, or excluded source names.
                "findings": False,
                "matched_terms": False,
                "excluded_sources": False,
            },
            "additionalProperties": True,
        },
        "manifest_sha256": {"type": "string", "minLength": 1},
        "signature": {"type": ["string", "object", "null"]},
    },
)

RECORD_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "manifest.schema.json": MANIFEST_SCHEMA,
    "works.schema.json": WORKS_SCHEMA,
    "renditions.schema.json": RENDITIONS_SCHEMA,
    "passage.schema.json": PASSAGE_SCHEMA,
    "routing.schema.json": ROUTING_SCHEMA,
    "citations.schema.json": CITATIONS_SCHEMA,
    "entities.schema.json": ENTITIES_SCHEMA,
    "glossary.schema.json": GLOSSARY_SCHEMA,
    "topics.schema.json": TOPICS_SCHEMA,
    "facts.schema.json": FACTS_SCHEMA,
    "events.schema.json": EVENTS_SCHEMA,
    "table.schema.json": TABLE_SCHEMA,
    "changes.schema.json": CHANGES_SCHEMA,
    "release.schema.json": RELEASE_SCHEMA,
}


def write_schemas(out_dir: Path) -> List[Dict[str, Any]]:
    """Write all canonical JSON Schema files into ``out_dir / "schemas"``.

    Returns a lexicographically sorted list of ``{file, bytes, sha256}`` dicts
    where ``file`` is relative to ``out_dir`` using forward slashes.
    """
    out_path = Path(out_dir)
    schemas_dir = out_path / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)

    written: List[Dict[str, Any]] = []
    for filename in sorted(RECORD_SCHEMAS):
        payload = json.dumps(
            RECORD_SCHEMAS[filename],
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        ) + "\n"
        raw = payload.encode("utf-8")
        target = schemas_dir / filename
        target.write_bytes(raw)
        written.append(
            {
                "file": f"schemas/{filename}",
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    return written
