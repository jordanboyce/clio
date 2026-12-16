"""Tests for curated entity registry, alias merging, typed entity graph, and per-entity/per-topic ego-graphs."""

from pathlib import Path

from services.entity_graph import extract_entities
from services.entity_registry import EntityRegistry, parse_registry_text
from services.metadata_store import MetadataStore


_SAMPLE_ENTRIES = [
    {
        "id": "limerick",
        "canonical_name": "Limerick Generating Station",
        "type": "plant",
        "aliases": ["Limerick", "LGS"],
        "metadata": {"state": "PA", "reactors": 2},
    },
    {
        "id": "constellation",
        "canonical_name": "Constellation Energy",
        "type": "utility",
        "aliases": ["Constellation", "Exelon Generation"],
    },
    {
        "id": "ion",
        "canonical_name": "Integrated Operation for Nuclear",
        "type": "project",
        "aliases": ["ION"],
    },
    {
        "id": "jane-doe",
        "canonical_name": "Jane Doe",
        "type": "person",
        "aliases": ["J. Doe"],
    },
]


def test_parse_registry_json_yaml_and_csv():
    yaml_text = """
entities:
  - id: limerick
    canonical_name: Limerick Generating Station
    type: plant
    aliases:
      - Limerick
      - LGS
  - canonical_name: Constellation Energy
    type: utility
    aliases: [Constellation]
"""
    yaml_entries = parse_registry_text(yaml_text, fmt="yaml")
    assert len(yaml_entries) == 2
    assert yaml_entries[0]["entity_id"] == "limerick"
    assert yaml_entries[0]["entity_type"] == "plant"
    assert yaml_entries[0]["aliases"] == ["Limerick", "LGS"]
    assert yaml_entries[1]["entity_id"] == "constellation-energy"

    csv_text = (
        "id,canonical_name,type,aliases,state\n"
        "limerick,Limerick Generating Station,plant,Limerick|LGS,PA\n"
        "constellation,Constellation Energy,utility,Constellation,\n"
    )
    csv_entries = parse_registry_text(csv_text, fmt="csv")
    assert len(csv_entries) == 2
    assert csv_entries[0]["aliases"] == ["Limerick", "LGS"]
    assert csv_entries[0]["metadata"] == {"state": "PA"}


def test_alias_merging_and_short_acronym_case_sensitivity():
    reg = EntityRegistry(_SAMPLE_ENTRIES)

    # All three forms merge into one canonical entity_id with no heuristic duplicate
    ents1 = extract_entities("Limerick upgraded its alarm panel.", registry=reg)
    ents2 = extract_entities("At LGS, Constellation led the ION deployment.", registry=reg)
    ents3 = extract_entities("Limerick Generating Station partnered with Exelon Generation.", registry=reg)

    assert "limerick" in ents1
    assert "limerick" not in [e for e in ents1 if e != "limerick"]
    assert ents2[:3] == ["limerick", "constellation", "ion"]
    assert "lgs" not in ents2  # no duplicate untyped acronym node
    assert "limerick" in ents3 and "constellation" in ents3

    # Short acronym "ION" must not falsely match lowercase English text like "ion"
    lower_ents = extract_entities("A positive ion beam in water.", registry=reg)
    assert "ion" not in lower_ents


def test_store_registry_rebuild_typed_graph_and_ego_graph(tmp_path: Path):
    store = MetadataStore(tmp_path / "metadata.db")
    store.add_documents([
        {
            "document_id": "d1",
            "filename": "mcr_limerick.pdf",
            "num_pages": 5,
            "num_chunks": 1,
            "upload_timestamp": "2025-01-01T00:00:00Z",
            "source_format": "pdf",
            "custom_metadata": {"plant_zone": "Main Control Room"},
        },
        {
            "document_id": "d2",
            "filename": "ion_lgs.pdf",
            "num_pages": 6,
            "num_chunks": 1,
            "upload_timestamp": "2025-01-02T00:00:00Z",
            "source_format": "pdf",
            "custom_metadata": {"plant_zone": "Main Control Room"},
        },
        {
            "document_id": "d3",
            "filename": "bop_constellation.pdf",
            "num_pages": 4,
            "num_chunks": 1,
            "upload_timestamp": "2025-01-03T00:00:00Z",
            "source_format": "pdf",
            "custom_metadata": {"plant_zone": "Turbine/BOP"},
        },
    ])
    store.add_chunks([
        {"chunk_id": "c1", "document_id": "d1", "filename": "mcr_limerick.pdf",
         "page_number": 1, "chunk_index": 0,
         "text": "Limerick worked with Constellation on alarm rationalization."},
        {"chunk_id": "c2", "document_id": "d2", "filename": "ion_lgs.pdf",
         "page_number": 1, "chunk_index": 0,
         "text": "LGS piloted ION with Jane Doe from INL."},
        {"chunk_id": "c3", "document_id": "d3", "filename": "bop_constellation.pdf",
         "page_number": 1, "chunk_index": 0,
         "text": "Exelon Generation evaluated turbine vibration at Limerick Generating Station."},
    ])

    # Load curated registry and rebuild chunk_entities
    res = store.upsert_entity_registry(_SAMPLE_ENTRIES, replace=True)
    assert res["upserted"] == 4
    rebuilt = store.rebuild_chunk_entities()
    assert rebuilt == 3

    # Limerick, LGS, and Limerick Generating Station merged across all 3 documents!
    listed = store.list_collection_entities(registry_only=True)
    by_id = {e["id"]: e for e in listed}
    assert by_id["limerick"]["document_count"] == 3
    assert by_id["limerick"]["entity_type"] == "plant"
    assert by_id["limerick"]["label"] == "Limerick Generating Station"
    assert by_id["constellation"]["document_count"] == 2
    assert by_id["constellation"]["entity_type"] == "utility"

    # Typed entity network preserves curated entities even at 100% doc frequency
    from services.research import network

    reg = store.load_entity_registry()
    doc_entities = store.entities_by_document(["d1", "d2", "d3"])
    titles = {"d1": "mcr_limerick.pdf", "d2": "ion_lgs.pdf", "d3": "bop_constellation.pdf"}
    net = network.entity_network(doc_entities, titles, registry=reg, registry_only=True)
    nodes_by_id = {n["id"]: n for n in net["nodes"]}
    assert set(nodes_by_id.keys()) == {"limerick", "constellation", "ion", "jane-doe"}
    assert nodes_by_id["limerick"]["entity_type"] == "plant"
    assert nodes_by_id["limerick"]["source"] == "registry"

    # Ego-graph lookup works by alias ("LGS") and returns synchronized table
    ego = network.entity_ego_graph(
        doc_entities, titles, center="LGS", depth=1, registry=reg, registry_only=True
    )
    assert ego["found"] is True
    assert ego["center"] == "limerick"
    neighbor_ids = {row["entity_id"] for row in ego["table"]}
    assert neighbor_ids == {"constellation", "ion", "jane-doe"}
    const_row = next(r for r in ego["table"] if r["entity_id"] == "constellation")
    assert const_row["shared_document_count"] == 2

    # Filtering ego-graph by entity_types keeps only plant + utility
    ego_typed = network.entity_ego_graph(
        doc_entities, titles, center="Limerick", depth=1,
        registry=reg, entity_types=["plant", "utility"], registry_only=True,
    )
    assert {row["entity_id"] for row in ego_typed["table"]} == {"constellation"}

    # Per-topic graph (no center, scoped to Main Control Room metadata filter)
    mcr_docs = store.get_filtered_document_ids(metadata={"plant_zone": "Main Control Room"})
    mcr_entities = store.entities_by_document(sorted(mcr_docs))
    topic_graph = network.entity_ego_graph(
        mcr_entities, titles, center=None, registry=reg, registry_only=True
    )
    assert {n["id"] for n in topic_graph["nodes"]} == {"limerick", "constellation", "ion", "jane-doe"}
    assert len(topic_graph["table"]) > 0
