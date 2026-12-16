"""Tests for custom key/value document metadata and filtering across Store, Search, Ask, and MCP."""

from pathlib import Path

import pytest

from models.schemas import ChatMessage, ChatRequest, SearchFilters
from services.custom_metadata import (
    canonical_filter_fingerprint,
    normalize_key,
    normalize_metadata_filter,
    normalize_metadata_payload,
    parse_metadata_json,
)
from services.metadata_store import MetadataStore
from services import table_row_search


def _seed_store(tmp_path: Path) -> MetadataStore:
    store = MetadataStore(tmp_path / "metadata.db")
    store.add_documents([
        {
            "document_id": "doc_mcr",
            "filename": "inl_mcr_report.pdf",
            "num_pages": 10,
            "num_chunks": 2,
            "upload_timestamp": "2025-01-10T00:00:00Z",
            "source_format": "pdf",
            "custom_metadata": {
                "area": "Human and Technology Integration",
                "plant_zone": "Main Control Room",
                "partners": ["Constellation", "EPRI"],
                "report_number": "INL/RPT-24-77891",
                "publication_date": "2024-06-15",
            },
        },
        {
            "document_id": "doc_occ",
            "filename": "inl_occ_guide.pdf",
            "num_pages": 8,
            "num_chunks": 1,
            "upload_timestamp": "2025-02-10T00:00:00Z",
            "source_format": "pdf",
            "custom_metadata": {
                "area": "Integrated Operation for Nuclear",
                "plant_zone": ["Outage Control Center", "Main Control Room"],
                "partners": ["Duke Energy", "EPRI"],
                "report_number": "INL/RPT-23-71002",
                "publication_date": "2023-09-01",
            },
        },
        {
            "document_id": "doc_bop",
            "filename": "turbine_monitoring.csv",
            "num_pages": 1,
            "num_chunks": 1,
            "upload_timestamp": "2025-03-10T00:00:00Z",
            "source_format": "csv",
            "custom_metadata": {
                "area": "Data Architecture and Analytics",
                "plant_zone": "Turbine/BOP and Monitoring",
                "partners": ["Southern Nuclear"],
                "report_number": "INL/EXT-25-80111",
                "publication_date": "2025-02-20",
            },
        },
    ])
    store.add_chunks([
        {"chunk_id": "c_mcr_1", "document_id": "doc_mcr", "filename": "inl_mcr_report.pdf",
         "page_number": 1, "chunk_index": 0, "text": "Control room modernization alarm panel.", "source_format": "pdf"},
        {"chunk_id": "c_mcr_2", "document_id": "doc_mcr", "filename": "inl_mcr_report.pdf",
         "page_number": 2, "chunk_index": 1, "text": "Operator workload evaluation.", "source_format": "pdf"},
        {"chunk_id": "c_occ_1", "document_id": "doc_occ", "filename": "inl_occ_guide.pdf",
         "page_number": 1, "chunk_index": 0, "text": "Outage control center digital twin.", "source_format": "pdf"},
        {"chunk_id": "c_bop_1", "document_id": "doc_bop", "filename": "turbine_monitoring.csv",
         "page_number": 1, "chunk_index": 0, "text": "Vibration sensor telemetry.", "source_format": "csv"},
    ])
    return store


def test_normalization_and_validation():
    assert normalize_key("Plant Zone") == "plant_zone"
    assert normalize_key("report-number") == "report-number"
    with pytest.raises(ValueError):
        normalize_key("bad$key!")

    payload = normalize_metadata_payload({
        "Area": "  ION ",
        "partners": ["EPRI", "epri", "Constellation", ""],
        "empty_key": None,
    })
    assert payload["area"] == (["ION"], False)
    assert payload["partners"] == (["EPRI", "Constellation"], True)
    assert payload["empty_key"] is None

    with pytest.raises(ValueError):
        normalize_metadata_filter({"area": {"unknown_op": "x"}})
    assert parse_metadata_json('{"area": "ION"}') == {"area": "ION"}
    with pytest.raises(ValueError):
        parse_metadata_json("[1, 2, 3]")


def test_metadata_crud_preservation_and_cleanup(tmp_path):
    store = _seed_store(tmp_path)

    # Read back scalar and multi-value keys
    mcr = store.get_document_custom_metadata("doc_mcr")
    assert mcr["plant_zone"] == "Main Control Room"
    assert mcr["partners"] == ["Constellation", "EPRI"]

    # Merge updates one key, clears another, keeps the rest
    v_before = store.corpus_version()
    updated = store.set_document_metadata(
        "doc_mcr", {"report_number": "INL/RPT-24-99999", "area": None}, merge=True
    )
    assert updated["report_number"] == "INL/RPT-24-99999"
    assert "area" not in updated
    assert updated["plant_zone"] == "Main Control Room"
    assert store.corpus_version() != v_before

    # Re-indexing same document_id without custom_metadata preserves existing tags
    store.add_documents([{
        "document_id": "doc_mcr",
        "filename": "inl_mcr_report.pdf",
        "num_pages": 10,
        "num_chunks": 2,
        "upload_timestamp": "2025-01-10T00:00:00Z",
        "source_format": "pdf",
    }])
    assert store.get_document_custom_metadata("doc_mcr")["report_number"] == "INL/RPT-24-99999"

    # Replace mode wipes unspecified keys
    replaced = store.set_document_metadata("doc_mcr", {"plant_zone": "Main Control Room"}, merge=False)
    assert replaced == {"plant_zone": "Main Control Room"}

    # Missing document raises KeyError
    with pytest.raises(KeyError):
        store.set_document_metadata("nonexistent", {"area": "ION"})

    # Deleting document cleans up its metadata
    store.delete_document("doc_mcr")
    assert store.get_document_custom_metadata("doc_mcr") == {}

    # Clear all removes remaining metadata
    store.clear_all()
    assert store.get_document_custom_metadata("doc_occ") == {}


def test_metadata_filters_and_facets(tmp_path):
    store = _seed_store(tmp_path)

    # Exact case-insensitive scalar filter (matches both single and multi-valued doc)
    chunks = store.get_filtered_chunk_ids(metadata={"plant_zone": "main control room"})
    assert chunks == {"c_mcr_1", "c_mcr_2", "c_occ_1"}

    # List filter (any-of)
    docs = store.get_filtered_document_ids(metadata={"partners": ["Constellation", "Southern Nuclear"]})
    assert docs == {"doc_mcr", "doc_bop"}

    # 'all' operator (must contain every listed partner)
    docs = store.get_filtered_document_ids(metadata={"partners": {"all": ["Constellation", "EPRI"]}})
    assert docs == {"doc_mcr"}

    # 'contains' operator on report_number
    docs = store.get_filtered_document_ids(metadata={"report_number": {"contains": "RPT-24"}})
    assert docs == {"doc_mcr"}

    # Date range filter on publication_date
    docs = store.get_filtered_document_ids(
        metadata={"publication_date": {"gte": "2024-01-01", "lte": "2024-12-31"}}
    )
    assert docs == {"doc_mcr"}

    # AND combination of built-in + custom metadata
    docs = store.get_filtered_document_ids(
        source_formats=["pdf"],
        metadata={"partners": "EPRI", "publication_date": {"gte": "2024-01-01"}},
    )
    assert docs == {"doc_mcr"}

    # Unmatched filter returns explicit empty set (not None)
    empty = store.get_filtered_chunk_ids(metadata={"plant_zone": "Training and Workforce"})
    assert empty == set()

    # exists / neq operators
    assert store.get_filtered_document_ids(metadata={"area": {"exists": True}}) == {"doc_mcr", "doc_occ", "doc_bop"}
    assert store.get_filtered_document_ids(metadata={"plant_zone": {"neq": "Main Control Room"}}) == {"doc_bop"}

    # Facets surface custom metadata keys & values
    facets = store.get_filter_facets()
    assert "metadata" in facets
    assert set(facets["metadata"]["plant_zone"]) == {
        "Main Control Room",
        "Outage Control Center",
        "Turbine/BOP and Monitoring",
    }
    assert "INL/RPT-24-77891" in facets["metadata"]["report_number"]

    # Table row search respects custom metadata filters
    allowed = table_row_search._allowed_documents(
        store, {"doc_mcr", "doc_occ", "doc_bop"}, {"metadata": {"plant_zone": "Turbine/BOP and Monitoring"}}
    )
    assert allowed == {"doc_bop"}


def test_chat_filters_scope_and_fingerprint(tmp_path, monkeypatch):
    from api import chat as chat_api
    from services.structured_chat import _SourceSelection

    store = _seed_store(tmp_path)

    class _FakeIndexer:
        class _VS:
            metadata_store = store
        vector_store = _VS()

    monkeypatch.setattr(chat_api, "get_indexer", lambda cid: _FakeIndexer())

    req_mcr = ChatRequest(
        messages=[ChatMessage(role="user", content="How are alarms handled?")],
        provider="ollama",
        filters=SearchFilters(metadata={"plant_zone": "Main Control Room"}),
    )
    req_occ = ChatRequest(
        messages=[ChatMessage(role="user", content="How are alarms handled?")],
        provider="ollama",
        filters=SearchFilters(metadata={"plant_zone": "Outage Control Center"}),
    )
    req_empty = ChatRequest(
        messages=[ChatMessage(role="user", content="How are alarms handled?")],
        provider="ollama",
        filters=SearchFilters(metadata={"plant_zone": "Training and Workforce"}),
    )

    sel_mcr, _, none_mcr = chat_api._resolve_chat_scope(req_mcr, "default")
    assert sel_mcr == ["doc_mcr", "doc_occ"]
    assert none_mcr is False

    sel_occ, _, none_occ = chat_api._resolve_chat_scope(req_occ, "default")
    assert sel_occ == ["doc_occ"]
    assert none_occ is False

    sel_empty, _, none_empty = chat_api._resolve_chat_scope(req_empty, "default")
    assert sel_empty == []
    assert none_empty is True

    # Empty selection in _SourceSelection never widens to full collection
    empty_selection = _SourceSelection([], "default", None)
    assert empty_selection.merge_search_filters({}) == {"document_ids": ["__clio_empty_selection__"]}

    # Distinct plant zones produce distinct cache fingerprints
    monkeypatch.setattr(chat_api, "_corpus_version", lambda cid: "v1")
    monkeypatch.setattr(chat_api, "_collection_guidance_version", lambda cid: "g1")
    fp_mcr = chat_api._request_fingerprint(req_mcr, ["default"], "llama3")
    fp_occ = chat_api._request_fingerprint(req_occ, ["default"], "llama3")
    assert fp_mcr != fp_occ
    assert canonical_filter_fingerprint(req_mcr.filters.to_dict()) != ""


def test_mcp_normalize_search_filters_accepts_metadata():
    from services import mcp_server

    normalized = mcp_server._normalize_search_filters({
        "source_formats": "pdf",
        "metadata": {
            "plant_zone": "Main Control Room",
            "publication_date": {"gte": "2024-01-01"},
        },
    })
    assert normalized == {
        "source_formats": ["pdf"],
        "metadata": {
            "plant_zone": {"eq": "Main Control Room"},
            "publication_date": {"gte": "2024-01-01"},
        },
    }
