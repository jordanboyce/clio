"""Tests for hardened source classifications, export spill scanner,
collection-level disclosure notices, air-gap review dossier, and Library
document vs. paper form detection.
"""

import json

import pytest

from config import settings
from services import data_controls as dc
from services.app_database import SQLiteBackend, app_db
from services.config_manager import config_manager
from services.research import library as research_library
from services.static_export import disclosure, spill_check
from services.static_export.common import StaticExportError


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    monkeypatch.setattr(settings, "data_classifications", "")
    monkeypatch.setattr(settings, "data_classifications_locked", False)
    monkeypatch.setattr(settings, "controlled_data_hosts", "")
    monkeypatch.setattr(settings, "export_deny_terms", "")
    monkeypatch.setattr(settings, "export_require_two_person_review", False)
    monkeypatch.setattr(settings, "identity_provider", "")
    return tmp_path


# ── Classification catalog & policy hardening ───────────────────────────────


def test_default_catalog_includes_broad_government_and_nda_markings(isolated_db):
    ids = {m["id"] for m in dc.catalog()}
    assert {"export_controlled", "cui", "ouo", "nda", "proprietary"} <= ids
    for m in dc.catalog():
        assert m["local_only"] is True
        assert m["export_policy"] in dc.EXPORT_POLICIES


def test_omitted_export_policy_and_retired_markings_fail_closed_to_deny_collection(isolated_db, monkeypatch):
    cleaned = dc.clean_catalog([{"label": "Program X", "local_only": True}])
    assert cleaned[0]["export_policy"] == "deny_collection"
    monkeypatch.setattr(settings, "data_classifications", json.dumps(cleaned))
    assert dc.export_policy_of("program_x") == "deny_collection"
    assert dc.export_policy_of("retired_old_marking") == "deny_collection"


def test_invalid_export_policy_is_refused(isolated_db):
    with pytest.raises(ValueError, match="export_policy must be one of"):
        dc.clean_catalog([{"label": "Custom", "local_only": True, "export_policy": "allow_all"}])


def test_locked_catalog_refuses_runtime_changes(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "data_classifications_locked", True)
    res = config_manager.update_config({
        "data_classifications": [{"label": "Public note", "local_only": False}],
    })
    assert not res["success"]
    assert "DATA_CLASSIFICATIONS_LOCKED" in res["errors"][0]

    res2 = config_manager.update_config({"export_deny_terms": "Project Falcon"})
    assert not res2["success"]
    assert "DATA_CLASSIFICATIONS_LOCKED" in res2["errors"][0]


# ── Export spill scanner ────────────────────────────────────────────────────


def test_spill_scanner_catches_banners_deny_terms_and_withheld_filenames(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "export_deny_terms", "Project Hyperion, FA8650-26-C-1234")
    notice = {
        "title": "Project Hyperion Propulsion Study",
        "summary": "This Official Use Only work references vendor_nozzle_test_2026 findings.",
        "topics": ["Propulsion", "Distribution Statement D"],
        "control_notice": "Export controlled — source details withheld.",
        "access_instructions": "Contact office for FA8650-26-C-1234 access.",
    }
    findings = spill_check.scan_disclosure(
        notice,
        withheld_filenames=["vendor_nozzle_test_2026.pdf"],
    )
    kinds = {f["kind"] for f in findings}
    assert kinds == {"marking_banner", "deny_term", "withheld_filename"}


def test_spill_scanner_passes_clean_vague_disclosure_with_control_caveat(isolated_db):
    notice = {
        "title": "High-Temperature Composite Materials Research",
        "summary": "Investigates thermal endurance and structural behavior of advanced composites for aerospace environments.",
        "topics": ["Materials science", "Thermal testing"],
        "control_notice": "Export controlled (ITAR/EAR) — source details and files are withheld.",
        "access_instructions": "Request access under NDA or DD 2345 via research-office@agency.gov.",
    }
    findings = spill_check.scan_disclosure(notice, withheld_filenames=["secret_vendor_blade_specs.pdf"])
    assert findings == []


# ── Collection disclosure notices & review workflow ─────────────────────────


def test_disclosure_self_review_on_solo_host_and_edit_invalidates_approval(isolated_db):
    assert disclosure.review_mode() == "self"
    assert disclosure.two_person_review_enforced() is False

    draft = disclosure.save_disclosure("col1", {
        "title": "Propulsion Materials Overview",
        "summary": "Broad research on thermal coatings and lifetime modeling.",
        "topics": ["Materials", "Thermal"],
        "access_instructions": "Email POC to request access under NDA.",
        "release_reference": "PAO-2026-009",
        "show_release_reference": False,
    }, actor="solo-user")
    assert not disclosure.is_approved_and_current(draft)

    approved = disclosure.approve_disclosure("col1", approved=True, actor="solo-user")
    assert disclosure.is_approved_and_current(approved)
    assert approved["review_mode"] == "self"

    pub = disclosure.public_entry(approved, fallback_markings=["Export controlled"])
    assert pub["title"] == "Propulsion Materials Overview"
    assert "release_reference" not in pub  # show_release_reference is False
    assert "authored_by" not in pub
    assert "Export controlled" in pub["control_notice"]

    # Editing text invalidates prior approval.
    edited = disclosure.save_disclosure("col1", {
        "title": "Propulsion Materials Overview",
        "summary": "Updated summary text that requires fresh sign-off.",
        "topics": ["Materials"],
    }, actor="solo-user")
    assert not disclosure.is_approved_and_current(edited)


def test_disclosure_two_person_review_when_identity_active(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "export_require_two_person_review", True)
    monkeypatch.setattr(settings, "identity_provider", "oidc")
    assert disclosure.two_person_review_enforced() is True
    assert disclosure.review_mode() == "two_person"

    disclosure.save_disclosure("col2", {
        "title": "Guidance Algorithm Capability Summary",
        "summary": "High-level overview of autonomous navigation research.",
    }, actor="alice@agency.gov")

    with pytest.raises(StaticExportError) as err:
        disclosure.approve_disclosure("col2", approved=True, actor="alice@agency.gov")
    assert err.value.code == "two_person_required"

    approved = disclosure.approve_disclosure("col2", approved=True, actor="bob@agency.gov")
    assert disclosure.is_approved_and_current(approved)
    assert approved["approved_by"] == "bob@agency.gov"
    assert approved["review_mode"] == "two_person"


def test_disclosure_blocks_approval_when_spill_scanner_flags_content(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "export_deny_terms", "Codename Aurora")
    disclosure.save_disclosure("col3", {
        "title": "Codename Aurora Overview",
        "summary": "Overview of test results.",
    }, actor="owner")

    with pytest.raises(StaticExportError) as err:
        disclosure.approve_disclosure("col3", approved=True, actor="owner")
    assert err.value.code == "spill_check"


def test_disclosure_bundle_carry_and_restore_drops_approval(isolated_db):
    disclosure.save_disclosure("col4", {
        "title": "Cleared Summary",
        "summary": "Broad domain summary.",
    }, actor="owner")
    disclosure.approve_disclosure("col4", approved=True, actor="owner")

    carried = disclosure.carried("col4")
    assert carried and carried["title"] == "Cleared Summary"
    assert "approved_at" not in carried

    assert disclosure.restore("col4-copy", carried) is True
    restored = disclosure.load("col4-copy")
    assert restored is not None
    assert not disclosure.is_approved_and_current(restored)


# ── Library source_form: non-academic PDFs/DOCXs stay documents ─────────────


def test_non_academic_pdf_and_docx_classify_as_documents_not_papers():
    memo_doc = {"filename": "2026_SOP_Handbook.pdf", "source_format": "pdf"}
    assert research_library.source_form(memo_doc, None, references=0) == "document"
    assert research_library.source_form(
        memo_doc,
        {"analyzed_at": "2026-12-14T00:00:00Z", "title": "SOP Handbook", "authors": []},
        references=0,
    ) == "document"

    deck_doc = {"filename": "Quarterly_Briefing.pptx", "source_format": "pptx"}
    assert research_library.source_form(deck_doc, {"analyzed_at": "2026-12-14T00:00:00Z"}, references=0) == "document"

    # Real scholarly papers still classify as papers.
    scholarly_pdf = {"filename": "okafor-2021.pdf", "source_format": "pdf"}
    assert research_library.source_form(
        scholarly_pdf,
        {"analyzed_at": "2026-12-14T00:00:00Z", "doi": "10.5555/jie.2021.0042"},
        references=0,
    ) == "paper"
    assert research_library.source_form(
        scholarly_pdf,
        {"analyzed_at": "2026-12-14T00:00:00Z", "abstract": "We measured...", "authors": ["M. Okafor"]},
        references=0,
    ) == "paper"
    assert research_library.source_form(
        scholarly_pdf,
        {"analyzed_at": "2026-12-14T00:00:00Z"},
        references=3,
    ) == "paper"


# ── End-to-end static export with collection-level disclosure notices ───────


def test_mixed_collection_export_with_approved_disclosure_withholds_controlled_sources(tmp_path, monkeypatch):
    from services import static_export as se
    from services.indexer_manager import indexer_manager
    from tests.test_collection_bundle import _source_collection
    from tests.test_governance import FakeEmbedder

    # Set up isolated env using collection_bundle helper.
    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    from services.collection_service import collection_service
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    monkeypatch.setattr(indexer_manager, "_indexers", {})
    monkeypatch.setattr(indexer_manager, "_get_embedding_service", lambda model: FakeEmbedder())
    monkeypatch.setattr(settings, "data_classifications", "")
    monkeypatch.setattr(settings, "export_deny_terms", "")
    monkeypatch.setitem(se.BROWSER_MODELS, "fake-embed", {"model": "Xenova/fake-embed", "pooling": "mean"})

    cid, ids = _source_collection(tmp_path)
    app_db.update_collection(cid, sensitivity="public")
    ix = indexer_manager.get_indexer(cid)
    # Mark holidays.txt as export_controlled; keep expenses.txt public.
    controlled_id, public_id = ids[0], ids[1]
    ix.vector_store.metadata_store.set_document_governance(controlled_id, classification="export_controlled")

    # Without an approved disclosure notice, export is refused with local_only.
    pre_blocked = se.preview(cid)
    assert pre_blocked["ready"] is False
    assert any(b["code"] == "local_only" for b in pre_blocked["blockers"])
    assert pre_blocked["controlled_excluded"] == 1
    assert pre_blocked["controlled_notice_required"] is True

    # Author and approve a clean collection-level disclosure notice.
    disclosure.save_disclosure(cid, {
        "title": "Operational Policy & Controlled Research Summary",
        "summary": "Includes controlled policy research alongside open guidance. Contact the office for controlled details.",
        "topics": ["Operations", "Policy"],
        "access_instructions": "Request access via compliance-office@agency.gov.",
    }, actor="owner")
    disclosure.approve_disclosure(cid, approved=True, actor="owner", withheld_filenames=["holidays.txt"])

    pre_ready = se.preview(cid)
    assert pre_ready["ready"] is True
    assert pre_ready["documents"] == 1
    assert pre_ready["controlled_excluded"] == 1
    assert pre_ready["disclosure"]["approved"] is True

    out = tmp_path / "site_out"
    manifest, detail = se.write_export(cid, out, confirm_public=True, include="reader")
    assert len(manifest["documents"]) == 1
    assert manifest["documents"][0]["id"] == public_id
    assert manifest["disclosure"]["title"] == "Operational Policy & Controlled Research Summary"
    assert "holidays" not in json.dumps(manifest).lower()
    assert controlled_id not in json.dumps(manifest)
    assert detail["controlled_excluded"] == 1
    assert detail["has_disclosure"] is True
    assert detail["notice_only"] is False

    # Reader contents page displays the cleared disclosure card and never mentions the withheld source.
    index_html = (out / "read" / "index.html").read_text(encoding="utf-8")
    assert "Operational Policy &amp; Controlled Research Summary" in index_html
    assert "holidays.txt" not in index_html

    # Air-gap release review dossier captures internal disposition and PASS verdict.
    dossier = disclosure.build_review_dossier(cid)
    assert "INTERNAL REVIEW ARTIFACT ONLY" in dossier
    assert "Controlled sources withheld:** 1" in dossier
    assert "PASS" in dossier


def test_notice_only_export_when_entire_collection_is_controlled(tmp_path, monkeypatch):
    from services import static_export as se
    from services.indexer_manager import indexer_manager
    from tests.test_collection_bundle import _source_collection
    from tests.test_governance import FakeEmbedder

    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    from services.collection_service import collection_service
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    monkeypatch.setattr(indexer_manager, "_indexers", {})
    monkeypatch.setattr(indexer_manager, "_get_embedding_service", lambda model: FakeEmbedder())
    monkeypatch.setattr(settings, "data_classifications", "")
    monkeypatch.setattr(settings, "export_deny_terms", "")

    cid, _ = _source_collection(tmp_path)
    app_db.update_collection(cid, sensitivity="public", classification="ouo")

    # Blocked without notice.
    assert se.preview(cid)["ready"] is False

    disclosure.save_disclosure(cid, {
        "title": "Controlled Research Capability Overview",
        "summary": "Broad summary of agency-controlled research capabilities.",
        "topics": ["Materials", "Testing"],
        "access_instructions": "Contact program office.",
    }, actor="owner")
    disclosure.approve_disclosure(cid, approved=True, actor="owner")

    pre = se.preview(cid)
    assert pre["ready"] is True
    assert pre["notice_only"] is True
    assert pre["documents"] == 0 and pre["passages"] == 0

    out = tmp_path / "notice_only_out"
    manifest, detail = se.write_export(cid, out, confirm_public=True, include="reader")
    assert manifest["documents"] == []
    assert manifest["passages"]["count"] == 0
    assert manifest["vectors"] is None
    assert manifest["disclosure"]["title"] == "Controlled Research Capability Overview"
    assert detail["notice_only"] is True
    assert (out / "read" / "index.html").exists()


def test_deny_collection_policy_blocks_even_with_approved_disclosure(tmp_path, monkeypatch):
    from services import static_export as se
    from services.indexer_manager import indexer_manager
    from tests.test_collection_bundle import _source_collection
    from tests.test_governance import FakeEmbedder

    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    from services.collection_service import collection_service
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    monkeypatch.setattr(indexer_manager, "_indexers", {})
    monkeypatch.setattr(indexer_manager, "_get_embedding_service", lambda model: FakeEmbedder())
    monkeypatch.setattr(
        settings, "data_classifications",
        json.dumps([{"id": "strict_sap", "label": "Strict SAP", "local_only": True, "export_policy": "deny_collection"}]),
    )

    cid, ids = _source_collection(tmp_path)
    app_db.update_collection(cid, sensitivity="public")
    indexer_manager.get_indexer(cid).vector_store.metadata_store.set_document_governance(ids[0], classification="strict_sap")
    disclosure.save_disclosure(cid, {"title": "Summary", "summary": "Vague hint."}, actor="owner")
    disclosure.approve_disclosure(cid, approved=True, actor="owner")

    pre = se.preview(cid)
    assert pre["ready"] is False
    assert any(b["code"] == "local_only" for b in pre["blockers"])


def test_omit_silent_policy_excludes_marked_sources_without_notice(tmp_path, monkeypatch):
    from services import static_export as se
    from services.indexer_manager import indexer_manager
    from tests.test_collection_bundle import _source_collection
    from tests.test_governance import FakeEmbedder

    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    from services.collection_service import collection_service
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    monkeypatch.setattr(indexer_manager, "_indexers", {})
    monkeypatch.setattr(indexer_manager, "_get_embedding_service", lambda model: FakeEmbedder())
    monkeypatch.setattr(
        settings, "data_classifications",
        json.dumps([{"id": "silent_nda", "label": "Silent NDA", "local_only": True, "export_policy": "omit_silent"}]),
    )
    monkeypatch.setitem(se.BROWSER_MODELS, "fake-embed", {"model": "Xenova/fake-embed", "pooling": "mean"})

    cid, ids = _source_collection(tmp_path)
    app_db.update_collection(cid, sensitivity="public")
    indexer_manager.get_indexer(cid).vector_store.metadata_store.set_document_governance(ids[0], classification="silent_nda")

    pre = se.preview(cid)
    assert pre["ready"] is True
    assert pre["documents"] == 1
    assert pre["controlled_excluded"] == 1
    assert pre["controlled_notice_required"] is False

    out = tmp_path / "silent_out"
    manifest, _ = se.write_export(cid, out, confirm_public=True)
    assert [d["id"] for d in manifest["documents"]] == [ids[1]]
    assert "disclosure" not in manifest


def test_markdown_llms_and_cli_dossier_handle_disclosure_safely(tmp_path, monkeypatch):
    from scripts import export_static as cli
    from services import static_export as se
    from services.collection_service import collection_service
    from services.indexer_manager import indexer_manager
    from tests.test_collection_bundle import _source_collection
    from tests.test_governance import FakeEmbedder

    monkeypatch.setattr(app_db, "db_path", tmp_path / "app.db")
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    monkeypatch.setattr(collection_service, "base_dir", tmp_path / "collections")
    monkeypatch.setattr(indexer_manager, "_indexers", {})
    monkeypatch.setattr(indexer_manager, "_get_embedding_service", lambda model: FakeEmbedder())
    monkeypatch.setattr(settings, "data_classifications", "")
    monkeypatch.setattr(settings, "export_deny_terms", "")
    monkeypatch.setitem(se.BROWSER_MODELS, "fake-embed", {"model": "Xenova/fake-embed", "pooling": "mean"})

    cid, ids = _source_collection(tmp_path)
    app_db.update_collection(cid, sensitivity="public")
    indexer_manager.get_indexer(cid).vector_store.metadata_store.set_document_governance(
        ids[0], classification="export_controlled")
    disclosure.save_disclosure(cid, {
        "title": "Cleared Program Summary",
        "summary": "General overview of non-sensitive research direction.",
        "topics": ["Systems", "Reliability"],
        "access_instructions": "Contact POC.",
    }, actor="owner")
    disclosure.approve_disclosure(cid, approved=True, actor="owner", withheld_filenames=["holidays.txt"])

    out = tmp_path / "web_out"
    dossier_inside = out / "dossier.md"
    # Refuses writing internal dossier inside the published web output folder.
    assert cli.main([cid, "--out", str(out), "--dossier", str(dossier_inside), "--confirm-public"]) == 1

    dossier_outside = tmp_path / "review" / "dossier.md"
    rc = cli.main([cid, "--out", str(out), "--include", "markdown,llms",
                   "--dossier", str(dossier_outside), "--confirm-public"])
    assert rc == 0
    assert dossier_outside.is_file()
    assert "INTERNAL REVIEW ARTIFACT ONLY" in dossier_outside.read_text(encoding="utf-8")

    md_index = (out / "markdown" / "_index.md").read_text(encoding="utf-8")
    llms_txt = (out / "llms.txt").read_text(encoding="utf-8")
    assert "Cleared Program Summary" in md_index
    assert "Cleared Program Summary" in llms_txt
    assert "holidays" not in md_index.lower()
    assert "holidays" not in llms_txt.lower()

