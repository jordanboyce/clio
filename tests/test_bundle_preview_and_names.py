"""The previews' markings payload, and an import's name among its namesakes.

The Import and Export dialogs (frontend/src/components/ImportCollectionModal.vue,
ExportCollectionModal.vue) read a `markings` object off the previews the bundle
module serves: `{collection: {id, label, local_only} | null, documents:
[{id, label, local_only, count}], local_only, unknown: [labels], keyword_only}`.
These tests pin that shape, and that importing the same bundle twice - the
dialog sends the same default name - makes collections a list can tell apart.
"""

import pytest

from services import collection_bundle as cb
from services import data_controls
from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from tests.test_collection_bundle import SignedEmbedder, _source_collection, _wait, env  # noqa: F401


def _store(cid):
    return indexer_manager.get_indexer(cid).vector_store.metadata_store


def test_import_preview_markings_say_what_the_bundle_carries(env):
    """One line per marking, the unknown ones named, local-only said."""
    cid, (holidays, expenses) = _source_collection(env)
    _store(cid).set_document_governance(holidays, classification="cui")
    _store(cid).set_document_governance(expenses, classification="proprietary")
    path, _ = cb.export_collection(cid)

    summary = cb.inspect_bundle(path)

    markings = summary["markings"]
    assert markings["collection"] is None  # only its sources are marked
    assert {d["id"]: d["count"] for d in markings["documents"]} == {"cui": 1, "proprietary": 1}
    assert all(d["label"] and d["local_only"] is True for d in markings["documents"])
    assert markings["local_only"] is True
    assert markings["unknown"] == []
    # The embedding provider is local in these tests, so nothing is held back.
    assert markings["keyword_only"] is False
    # The words a person reads come from the catalogue, not the ids.
    assert {d["label"] for d in markings["documents"]} == {"CUI", "Proprietary"}


def test_import_preview_marks_a_collection_and_names_unknown_markings(env):
    """The collection's own marking, and a marking this server does not know."""
    cid, (holidays, _) = _source_collection(env)
    app_db.update_collection(cid, classification="cui", sensitivity="confidential")
    # A marking no longer (or never) on this server's list stays local only.
    _store(cid).set_document_governance(holidays, classification="eyes_only")
    path, _ = cb.export_collection(cid)

    summary = cb.inspect_bundle(path)
    markings = summary["markings"]

    assert markings["collection"] == {"id": "cui", "label": "CUI", "local_only": True}
    assert markings["documents"] == [{"id": "eyes_only", "label": "eyes only",
                                      "local_only": True, "count": 1}]
    assert markings["local_only"] is True
    assert markings["unknown"] == ["eyes only"]
    assert summary["classification"] == "cui" and summary["sensitivity"] == "confidential"


def test_import_preview_markings_are_empty_when_nothing_is_marked(env):
    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)

    markings = cb.inspect_bundle(path)["markings"]

    assert markings["collection"] is None and markings["documents"] == []
    assert markings["local_only"] is False and markings["unknown"] == []
    assert markings["keyword_only"] is False


def test_export_preview_carries_the_same_markings_payload(env):
    """The Export dialog says what a download would carry, from the same shape."""
    cid, (holidays, _) = _source_collection(env)
    _store(cid).set_document_governance(holidays, classification="cui")

    preview = cb.export_preview(cid)
    markings = preview["markings"]

    # The collection itself is unmarked; its source is.
    assert preview["classification"] is None
    assert markings["collection"] is None
    assert markings["documents"] == [{"id": "cui", "label": "CUI",
                                      "local_only": True, "count": 1}]
    assert markings["local_only"] is True

    # A collection-level marking is the payload's `collection`.
    app_db.update_collection(cid, classification="cui")
    marked = cb.export_preview(cid)
    assert marked["classification"] == "cui"
    assert marked["markings"]["collection"] == {"id": "cui", "label": "CUI", "local_only": True}

    plain = cb.export_preview(_source_collection(env)[0])
    assert plain["classification"] is None
    assert plain["markings"]["collection"] is None and plain["markings"]["local_only"] is False


def test_the_bundle_carries_each_sources_marking_for_the_preview_to_read(env):
    """The preview counts markings off the manifest, so the manifest has them."""
    cid, (holidays, _) = _source_collection(env)
    _store(cid).set_document_governance(holidays, classification="cui")
    path, _ = cb.export_collection(cid)

    import json
    import zipfile

    with zipfile.ZipFile(path) as zf:
        entries = json.loads(zf.read("manifest.json"))["documents"]
    assert [d["classification"] for d in entries if d["filename"] == "holidays.txt"] == ["cui"]


def test_importing_the_same_bundle_twice_makes_names_a_list_can_tell_apart(env):
    """The dialog sends the bundle's own name both times; the second gets a number."""
    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)

    first = cb.import_collection(path, owner_id="bob@example.com")
    _wait(first["job_id"])
    second = cb.import_collection(path, owner_id="bob@example.com")
    _wait(second["job_id"])

    assert first["name"] == "Handbooks"
    assert second["name"] == "Handbooks (1)"
    bob = [c["name"] for c in app_db.get_all_collections()
           if c.get("owner_id") == "bob@example.com"]
    assert bob.count("Handbooks") == 1 and bob.count("Handbooks (1)") == 1


def test_an_import_name_someone_already_uses_gets_a_number_too(env):
    """An explicit name is no exception: two of one name cannot be told apart."""
    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)

    first = cb.import_collection(path, owner_id="default", name="Handbook")
    _wait(first["job_id"])
    second = cb.import_collection(path, owner_id="default", name="Handbook")
    _wait(second["job_id"])

    assert (first["name"], second["name"]) == ("Handbook", "Handbook (1)")


def test_a_numbered_name_stays_within_the_length_a_name_may_have(env):
    """A long name is shortened to make room for its number, and case does not
    make two names look like one."""
    from services import authored_text

    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)
    long_name = "H" * authored_text.MAX_NAME_CHARS

    first = cb.import_collection(path, owner_id="default", name=long_name)
    _wait(first["job_id"])
    second = cb.import_collection(path, owner_id="default", name=long_name)
    _wait(second["job_id"])

    assert len(first["name"]) <= authored_text.MAX_NAME_CHARS
    assert len(second["name"]) <= authored_text.MAX_NAME_CHARS
    assert first["name"] != second["name"]
    assert second["name"].startswith("H" * (authored_text.MAX_NAME_CHARS - len(" (999)")))

    # A name that differs only in case is the same name to the list.
    third = cb.import_collection(path, owner_id="default", name="handbook")
    _wait(third["job_id"])
    fourth = cb.import_collection(path, owner_id="default", name="HANDBOOK")
    _wait(fourth["job_id"])
    assert fourth["name"] == "HANDBOOK (1)"


def test_two_people_may_each_have_their_own_handbooks(env):
    """The number is per owner: another person's same name is not in the way."""
    cid, _ = _source_collection(env)
    path, _ = cb.export_collection(cid)

    mine = cb.import_collection(path, owner_id="bob@example.com")
    theirs = cb.import_collection(path, owner_id="carol@example.com")
    _wait(mine["job_id"])
    _wait(theirs["job_id"])

    # Neither has a collection of that name before, so neither gets a number.
    assert mine["name"] == theirs["name"] == "Handbooks"
