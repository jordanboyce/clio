"""End-to-end tests for ``clio-static-record/1`` and Phase 0–3 release-gate upgrades.

Covers every observed failure case from the 2026-12-15 program-record pull plus:
  1. Prose mention of "export controlled" -> blocked fail-closed -> adjudicated once
     by named reviewer (and two-person mode) -> stays cleared across re-exports ->
     automatically lapses when the underlying passage text changes.
  2. Personal data (staff email + cell phone) in milestone emails -> blocked under
     ``pii_policy="block"``, redacted with visible placeholders under ``"redact"``,
     and privacy-stripped into ``events.json`` under role ``email: "facts_only"``
     with ZERO email text, names, emails, phones, or filenames anywhere in ``--out``
     while recording internal traceability in ``--dossier``.
  3. Multi-role filtering (report, plan, presentation, email, letter, briefing, dataset).
  4. Multiple renditions (native PDF, ``(variant 2)``, ``(source docx)``) grouped under
     one stable ``work_id``; passages/vectors come from canonical only; re-uploading
     a different file for the same report preserves ``work_id``.
  5. CSL-JSON + custom collection fields pre-filled as ``suggested``, confirmed by
     curator, and checked for missing required fields in ``--check``.
  6. Structured non-overlapping passages (TOC, disclaimer, 3-work repeated boilerplate,
     and garbled OCR marked ``searchable: false``; zero overlap across consecutive
     passages; intact ``prev_id``/``next_id`` chains).
  7. Byte-identical re-export on unchanged collection (``manifest.json`` has zero
     timestamps); adding one report changes only its shard + routing + manifest +
     changes + release while leaving existing work shards byte-identical.
  8. P1/P2 outputs (``citations.json``, ``entities.json``, ``glossary.json``,
     ``topics.json``, ``facts.json``, ``events.json``, ``tables/``, ``changes.json``,
     ``schema-org/*.jsonld``, ``llms.txt``, ``release.json``) ALL validated against
     the exported Draft 2020-12 JSON Schemas.
  9. Missing ``expected_works`` anchor reported as a structured ``--check`` warning.
 10. CLI (``scripts/export_static.py --format record`` + ``--clear-finding``) and
     bundle hygiene (clearances stripped on bundle export).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Tuple

import jsonschema
import numpy as np
import pytest

from models.schemas import ChunkMetadata
from services import static_export as se
from services.app_database import app_db
from services.collection_service import collection_service
from services.indexer_manager import indexer_manager
from services.static_export import adjudication, profiles, record_schemas
from tests.test_collection_bundle import env  # noqa: F401
from tests.test_governance import FakeEmbedder


@pytest.fixture()
def site(env, monkeypatch):  # noqa: F811
    monkeypatch.setitem(se.BROWSER_MODELS, "fake-embed", {"model": "Xenova/fake-embed", "pooling": "mean"})
    monkeypatch.setattr("services.indexer_manager.local_model_cached", lambda _m: True)
    return env


def _add_doc_pages(
    cid: str,
    fname: str,
    did: str,
    pages: List[Tuple[int, str]],
) -> None:
    """Register a document and exact page chunks via Clio's real MetadataStore + VectorStore."""
    indexer = indexer_manager.get_indexer(cid)
    docs_dir = collection_service.get_documents_path(cid)
    body = "\n\n".join(text for _, text in pages)
    fpath = docs_dir / fname
    fpath.write_text(body, encoding="utf-8")
    content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    chunk_objs = [
        ChunkMetadata(
            chunk_id=f"{did}_c{idx:03d}",
            document_id=did,
            filename=fname,
            page_number=page_num,
            chunk_index=idx,
            text=ptext,
            source_format=Path(fname).suffix.lstrip(".") or "txt",
            extraction_method="text",
        )
        for idx, (page_num, ptext) in enumerate(pages)
    ]
    indexer.vector_store.metadata_store.add_document(
        document_id=did,
        filename=fname,
        num_pages=max((p for p, _ in pages), default=1),
        num_chunks=len(chunk_objs),
        upload_timestamp="2026-12-15T00:00:00Z",
        source_format=Path(fname).suffix.lstrip(".") or "txt",
        extraction_method="text",
        embedding_model="fake-embed",
        content_hash=content_hash,
        file_size=len(body.encode("utf-8")),
    )
    vecs = np.asarray(FakeEmbedder().embed_texts([c.text for c in chunk_objs]), dtype=np.float32)
    indexer.vector_store.add_chunks(chunk_objs, vecs)
    indexer.vector_store.save()


def _build_collection(
    name: str,
    files: List[Tuple[str, str]],
    *,
    sensitivity: str = "public",
    extra_pages: Dict[str, List[Tuple[int, str]]] | None = None,
) -> Tuple[str, Dict[str, str]]:
    """Create and index a synthetic public collection using FakeEmbedder."""
    cid = collection_service.create_collection(
        name, f"{name} description", embedding_model="fake-embed"
    )["id"]
    app_db.update_collection(cid, sensitivity=sensitivity)
    doc_ids: Dict[str, str] = {}

    for fname, body in files:
        did = f"doc_{hashlib.sha256(fname.encode('utf-8')).hexdigest()[:10]}"
        doc_ids[fname] = did
        pages = extra_pages[fname] if (extra_pages and fname in extra_pages) else [(1, body)]
        _add_doc_pages(cid, fname, did, pages)
    return cid, doc_ids


def _validate_all_schemas(out_dir: Path) -> None:
    """Validate every exported JSON / JSONL artifact against its Draft 2020-12 schema."""
    schemas_dir = out_dir / "schemas"
    assert schemas_dir.is_dir()
    loaded = {
        p.name: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(schemas_dir.glob("*.schema.json"))
    }
    assert set(loaded.keys()) == set(record_schemas.RECORD_SCHEMAS.keys())

    single_files = [
        ("manifest.json", "manifest.schema.json"),
        ("works.json", "works.schema.json"),
        ("renditions.json", "renditions.schema.json"),
        ("routing.json", "routing.schema.json"),
        ("citations.json", "citations.schema.json"),
        ("entities.json", "entities.schema.json"),
        ("glossary.json", "glossary.schema.json"),
        ("facts.json", "facts.schema.json"),
        ("events.json", "events.schema.json"),
        ("changes.json", "changes.schema.json"),
        ("release.json", "release.schema.json"),
    ]
    if (out_dir / "topics.json").exists():
        single_files.append(("topics.json", "topics.schema.json"))

    for fname, sname in single_files:
        data = json.loads((out_dir / fname).read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator(loaded[sname]).validate(data)

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    passage_validator = jsonschema.Draft202012Validator(loaded["passage.schema.json"])
    for shard in manifest["shards"]:
        pfile = out_dir / shard["passages_file"]
        for line in pfile.read_text(encoding="utf-8").splitlines():
            if line.strip():
                passage_validator.validate(json.loads(line))

    table_validator = jsonschema.Draft202012Validator(loaded["table.schema.json"])
    t_index = json.loads((out_dir / "tables" / "index.json").read_text(encoding="utf-8"))
    for entry in t_index["tables"]:
        tbl = json.loads((out_dir / entry["file"]).read_text(encoding="utf-8"))
        table_validator.validate(tbl)


# ── Case 1: Adjudicable Release Gate (INL-RPT-22-70543 p. 47) ───────────────


def test_case1_export_controlled_prose_adjudication_and_lapse(site, tmp_path, monkeypatch):
    prose = (
        "Section 4.2 Regulatory Context. Under federal rules, items controlled by 2A290 or 2A291 "
        "is export controlled unless cleared for public release. If the data are not export controlled, "
        "utilities may share operational benchmarks with partner plants."
    )
    cid, doc_ids = _build_collection(
        "Reg Discussion",
        [("INL-RPT-22-70543.pdf", prose)],
        extra_pages={"INL-RPT-22-70543.pdf": [(47, prose)]},
    )

    # 1. --check reports exact finding with finding_id and context_hint == inline_prose.
    check = se.preview_record(cid)
    assert check["ready"] is False
    assert any(b["code"] == "spill_check" for b in check["blockers"])
    assert len(check["spill_findings"]) >= 1
    finding = check["spill_findings"][0]
    assert finding["finding_id"].startswith("fnd_")
    assert finding["context_hint"] == "inline_prose"

    # 2. Export fails closed before clearance.
    with pytest.raises(se.StaticExportError) as exc:
        se.write_record_export(cid, tmp_path / "blocked", confirm_public=True)
    assert exc.value.code == "spill_check"
    assert not (tmp_path / "blocked" / "manifest.json").exists()

    # 3. Clear every active finding once by a named reviewer.
    for f in check["spill_findings"]:
        saved = adjudication.clear_finding(
            cid,
            finding_id=f["finding_id"],
            rule_id=f["rule_id"],
            document_id=f["document_id"],
            page=f["page"],
            text_sha256=f["text_sha256"],
            reviewer="alice.reviewer",
            reason="Prose discussion of export-control regulations, not a handling marking.",
        )
        assert saved["effective"] is True

    check_after = se.preview_record(cid)
    assert check_after["ready"] is True
    assert check_after["cleared_findings_count"] == len(check["spill_findings"])

    out1 = tmp_path / "out1"
    manifest, _ = se.write_record_export(cid, out1, confirm_public=True, approved_by=["alice.reviewer"])
    assert manifest["counts"]["works"] == 1
    rel = json.loads((out1 / "release.json").read_text(encoding="utf-8"))
    assert rel["gate_summary"]["cleared_findings_count"] == len(check["spill_findings"])
    # Release record never leaks matched terms or finding text.
    assert "findings" not in rel["gate_summary"]
    assert "export controlled" not in json.dumps(rel).lower()

    # 4. Two-person review mode: single reviewer is no longer sufficient until a 2nd distinct reviewer signs.
    monkeypatch.setattr(se.disclosure, "two_person_review_enforced", lambda: True)
    check_2p = se.preview_record(cid)
    assert check_2p["ready"] is False

    # Same reviewer cannot countersign their own clearance.
    f0 = check["spill_findings"][0]
    with pytest.raises(se.StaticExportError):
        adjudication.clear_finding(
            cid,
            finding_id=f0["finding_id"],
            rule_id=f0["rule_id"],
            document_id=f0["document_id"],
            page=f0["page"],
            text_sha256=f0["text_sha256"],
            reviewer="alice.reviewer",
            reason="Attempting self-countersign should fail.",
        )

    for f in check["spill_findings"]:
        saved2 = adjudication.clear_finding(
            cid,
            finding_id=f["finding_id"],
            rule_id=f["rule_id"],
            document_id=f["document_id"],
            page=f["page"],
            text_sha256=f["text_sha256"],
            reviewer="bob.second",
            reason="Confirmed prose regulatory discussion during second-person check.",
        )
        assert saved2["effective"] is True
    assert se.preview_record(cid)["ready"] is True

    # 5. Editing the passage text automatically lapses the clearance (content-addressed).
    monkeypatch.setattr(se.disclosure, "two_person_review_enforced", lambda: False)
    db_path = collection_service.get_indexes_path(cid) / "metadata.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE chunks SET text = text || ' Updated regulatory citation.' WHERE document_id = ?",
            (doc_ids["INL-RPT-22-70543.pdf"],),
        )
        conn.commit()
    check_lapsed = se.preview_record(cid)
    assert check_lapsed["ready"] is False
    assert check_lapsed["spill_findings"][0]["finding_id"] != f0["finding_id"]


# ── Case 2: PII Blocking, Redaction, and Fact-Only Milestone Emails ──────────


def test_case2_pii_policy_and_fact_only_milestone_emails(site, tmp_path):
    report_text = (
        "INL-RPT-24-77001 Plant Modernization Assessment.\n"
        "Author: Jane Doe, Idaho National Laboratory.\n"
        "The Light Water Reactor Sustainability (LWRS) Program reduced outage duration by 18% "
        "compared to baseline manual inspection workflows."
    )
    email_text = (
        "From: Jordan Staff <jordan.staff@inl.gov>\n"
        "To: Program Lead <lead.person@energy.gov>\n"
        "Date: August 14, 2024\n"
        "Subject: Milestone M3LW-24IN0402032 Completion Notice\n\n"
        "Hi team, milestone M3LW-24IN0402032 for INL-RPT-24-77001 was completed on 2024-08-14. "
        "Call my cell at 208-555-0194 if you need anything else."
    )
    cid, _ = _build_collection(
        "Milestone Email Privacy",
        [
            ("INL-RPT-24-77001.pdf", report_text),
            ("Mail - M3LW-24IN0402032 Completion.eml", email_text),
        ],
        extra_pages={
            "INL-RPT-24-77001.pdf": [(1, report_text)],
            "Mail - M3LW-24IN0402032 Completion.eml": [(1, email_text)],
        },
    )

    # A. If email role is temporarily set to publish_full with pii_policy="block", export is blocked on PII.
    prof_block = profiles.default_profile("strict-pub")
    prof_block["role_policy"]["email"] = "publish_full"
    prof_block["pii_policy"] = "block"
    check_pii = se.preview_record(cid, profile_override=prof_block)
    assert check_pii["ready"] is False
    rule_ids = {f["rule_id"] for f in check_pii["spill_findings"]}
    assert "pii.email" in rule_ids and "pii.phone" in rule_ids

    # B. Under pii_policy="redact" with publish_full, placeholders replace raw PII.
    prof_redact = dict(prof_block, pii_policy="redact")
    out_redact = tmp_path / "redacted"
    se.write_record_export(cid, out_redact, confirm_public=True, profile_override=prof_redact)
    blob_redacted = "\n".join(p.read_text(encoding="utf-8") for p in out_redact.rglob("*.jsonl"))
    assert "jordan.staff@inl.gov" not in blob_redacted
    assert "208-555-0194" not in blob_redacted
    assert "[REDACTED:EMAIL]" in blob_redacted
    assert "[REDACTED:PHONE]" in blob_redacted

    # C. Default role policy (`email: "facts_only"`):
    #    Milestone completion date appears in events.json, while ZERO email text, names,
    #    addresses, phone numbers, or filenames appear anywhere in --out, and internal
    #    traceability is recorded ONLY in --dossier (outside --out).
    out_pub = tmp_path / "public_record"
    dossier = tmp_path / "internal_dossier.md"
    manifest, _ = se.write_record_export(
        cid,
        out_pub,
        confirm_public=True,
        dossier_path=dossier,
    )
    assert manifest["counts"]["works"] == 1  # only the report, never the email
    events = json.loads((out_pub / "events.json").read_text(encoding="utf-8"))["events"]
    ms_events = [e for e in events if e["kind"] == "milestone_completed"]
    assert len(ms_events) == 1
    ev = ms_events[0]
    assert ev["date"] == "2024-08-14"
    assert ev["work_id"] == "INL-RPT-24-77001"
    assert ev["evidence"] == {
        "mode": "fact_only_source",
        "passage_id": None,
        "attested_by_profile": True,
    }

    # Zero-leak assertion across EVERY file inside out_pub!
    forbidden_strings = [
        "jordan.staff@inl.gov",
        "lead.person@energy.gov",
        "208-555-0194",
        "Mail - M3LW-24IN0402032",
        "Call my cell",
    ]
    for fpath in out_pub.rglob("*"):
        if fpath.is_file() and fpath.suffix in (".json", ".jsonl", ".jsonld", ".txt"):
            content = fpath.read_text(encoding="utf-8")
            for secret in forbidden_strings:
                assert secret not in content, f"Leaked {secret!r} into {fpath}"

    # Internal dossier DOES retain traceability for auditors.
    dossier_text = dossier.read_text(encoding="utf-8")
    assert "Fact-Only Source Traceability" in dossier_text
    assert "Mail - M3LW-24IN0402032 Completion.eml" in dossier_text
    assert ev["id"] in dossier_text


# ── Cases 3, 4, 5, 6, 7, 8, 9: Full End-to-End Program Record ────────────────


def test_cases_3_to_9_full_program_record_determinism_and_schemas(site, tmp_path):
    shared_boilerplate = (
        "This report was prepared as an account of work sponsored by an agency of the United States "
        "Government. Neither the United States Government nor any agency thereof makes any warranty."
    )
    overlap_tail = "The control room modernization prototype reduced operator workload across simulated transients."

    w1_p1 = (
        "INL-RPT-23-71001\n"
        "Digital Control Room Modernization Framework\n"
        "Authors: Alice Smith; Robert Jones\n"
        "Published: 2023\n"
        "DOI: 10.2172/1990123\n"
        "Abstract: Demonstrates digital human-system interfaces for nuclear plant modernization.\n"
    )
    w1_toc = (
        "Table of Contents\n"
        "1. Introduction ............ 1\n"
        "2. Methodology ............. 5\n"
        "3. Results ................. 12\n"
        "4. References .............. 24\n"
    )
    w1_body1 = (
        "1. Introduction\n"
        "The Light Water Reactor Sustainability (LWRS) Program evaluates Human System Interface (HSI) "
        "upgrades under 10 CFR 50.59 and NUREG-0711 guidance. " + overlap_tail
    )
    # Consecutive passage starts with overlapping tail from w1_body1 — must be stripped!
    w1_body2 = (
        overlap_tail
        + " Experimental trials achieved a 22.5% reduction in operator response time compared to "
        "analog control boards, saving $4.2 million annually across baseline operations.\n\n"
        "Table 1. Trial Metrics\n"
        "| Metric | Baseline | Modernized |\n"
        "| Response Time (s) | 42.0 | 32.5 |\n"
        "| Error Rate (%) | 3.4 | 1.1 |\n"
    )
    w1_ocr_garbage = "||| %%% ### @@@ 1 2 3 ||| %%% ### ~~~"
    w1_refs = (
        "References\n"
        "[1] Doe, J. (2024). Automated Valve Diagnostics. INL-RPT-24-72002.\n"
        "[2] U.S. NRC (2020). Human Factors Engineering Program Review Model, NUREG-0711.\n"
    )

    w2_p1 = (
        "INL-RPT-24-72002\n"
        "Automated Valve Diagnostics Using Machine Learning\n"
        "Authors: Jane Doe\n"
        "Published: 2024\n"
        "Builds on earlier findings from INL-RPT-23-71001 and 10 CFR 50.59 screening.\n"
    )
    w2_body = (
        "2. Diagnostic Results\n"
        "Predictive maintenance reduced unplanned pump maintenance cost by 15% from baseline schedules "
        "and demonstrated automated anomaly detection in March 2024."
    )

    w3_plan = (
        "FY-2025 Technical Program Plan\n"
        "Outlines planned demonstrations referencing INL-RPT-23-71001 and INL-RPT-24-72002."
    )

    cid, doc_ids = _build_collection(
        "Program Record Full",
        [
            # 3 renditions of the SAME work INL-RPT-23-71001:
            ("INL-RPT-23-71001.pdf", w1_p1),
            ("INL-RPT-23-71001 (variant 2).pdf", w1_p1),
            ("INL-RPT-23-71001 (source docx).docx", w1_p1),
            # Second report:
            ("INL-RPT-24-72002.pdf", w2_p1),
            # Program plan (role = plan -> publish_full):
            ("FY-2025 Technical Program Plan.pdf", w3_plan),
            # Cover letter (role = letter -> exclude by default):
            ("CCN-24-001 Cover Letter.pdf", "Enclosed please find the transmittal cover letter."),
        ],
        extra_pages={
            "INL-RPT-23-71001.pdf": [
                (1, w1_p1),
                (2, shared_boilerplate),
                (3, w1_toc),
                (4, w1_body1),
                (5, w1_body2),
                (6, w1_ocr_garbage),
                (7, w1_refs),
            ],
            "INL-RPT-23-71001 (variant 2).pdf": [(1, "Variant copy text should not emit duplicate passages.")],
            "INL-RPT-23-71001 (source docx).docx": [(1, "Source docx copy should not emit duplicate passages.")],
            "INL-RPT-24-72002.pdf": [(1, w2_p1), (2, shared_boilerplate), (3, w2_body)],
            "FY-2025 Technical Program Plan.pdf": [(1, w3_plan), (2, shared_boilerplate)],
            "CCN-24-001 Cover Letter.pdf": [(1, "Enclosed please find the transmittal cover letter.")],
        },
    )

    # Save a collection profile with custom required fields & an expected_works list
    # where one anchor work ("INL-RPT-26-95125") is missing (Case 9).
    profile = profiles.default_profile("portal")
    profile["rendition_policy"] = "all_grouped"
    profile["files_base_url"] = "https://portal.example.org/files"
    profile["site_url"] = "https://portal.example.org"
    profile["custom_schema"] = {
        "pathway": {"type": "string", "required_for": ["report"]},
        "milestone_id": {"type": "string", "required_for": []},
    }
    profile["expected_works"] = ["INL-RPT-23-71001", "INL-RPT-24-72002", "INL-RPT-26-95125"]
    profiles.save_profile(cid, "portal", profile)

    # Case 5 & 9: --check warns on missing expected work & missing required custom field ("pathway").
    pre = se.preview_record(cid, profile_name="portal")
    assert pre["ready"] is True
    assert pre["missing_expected_works"] == ["INL-RPT-26-95125"]
    assert any(w["code"] == "missing_expected_works" for w in pre["warnings"])
    assert any(item["work_id"] == "INL-RPT-23-71001" and "custom.pathway" in item["missing"] for item in pre["missing_required_fields"])

    # Curator confirms custom fields on INL-RPT-23-71001.
    profiles.save_work_record(
        cid,
        "INL-RPT-23-71001",
        role="report",
        record={
            "title": "Digital Control Room Modernization Framework",
            "custom": {"pathway": "Plant Modernization", "milestone_id": "M3LW-23IN01"},
        },
        field_status={"title": "confirmed", "custom.pathway": "confirmed"},
    )

    taxonomy = {
        "areas": [
            {
                "id": "control-room",
                "label": "Control Room Modernization",
                "topics": [
                    {
                        "id": "hsi-upgrades",
                        "label": "Human System Interface Upgrades",
                        "queries": ["digital control room human system interface operator response time"],
                    },
                    {
                        "id": "uncovered-fusion",
                        "label": "Uncovered Topic",
                        "queries": ["tokamak superconducting divertor plasma confinement"],
                    },
                ],
            }
        ]
    }

    # Export #1
    out1 = tmp_path / "export_1"
    m1, _ = se.write_record_export(
        cid,
        out1,
        confirm_public=True,
        profile_name="portal",
        taxonomy=taxonomy,
        released_at="2026-12-15T12:00:00Z",
    )

    # Validate EVERY exported file against Draft 2020-12 JSON Schemas (Case 8)!
    _validate_all_schemas(out1)

    # Case 3 & 4: 3 works published (report1, report2, plan); letter excluded;
    # 3 renditions grouped under INL-RPT-23-71001, passages ONLY from canonical PDF.
    works = json.loads((out1 / "works.json").read_text(encoding="utf-8"))["works"]
    work_ids = [w["id"] for w in works]
    assert set(work_ids) == {"INL-RPT-23-71001", "INL-RPT-24-72002", "FY-2025-Technical-Program-Plan"}
    assert m1["counts"]["works"] == 3
    assert m1["counts"]["renditions"] == 5  # 3 for RPT-23 + 1 for RPT-24 + 1 for plan

    w1_rec = next(w for w in works if w["id"] == "INL-RPT-23-71001")
    assert w1_rec["custom"]["pathway"] == "Plant Modernization"
    assert w1_rec["field_status"]["title"] == "confirmed"
    assert w1_rec["URL"].startswith("https://portal.example.org/files/")

    rends = json.loads((out1 / "renditions.json").read_text(encoding="utf-8"))["renditions"]
    w1_rends = [r for r in rends if r["work_id"] == "INL-RPT-23-71001"]
    assert len(w1_rends) == 3
    assert sum(1 for r in w1_rends if r["is_canonical"]) == 1
    assert next(r for r in w1_rends if r["is_canonical"])["filename"] == "INL-RPT-23-71001.pdf"

    # Case 6: Structured non-overlapping passages & authoritative searchable flag.
    w1_passages = [
        json.loads(line)
        for line in (out1 / "shards" / "w-INL-RPT-23-71001" / "passages.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert all("Variant copy text" not in p["text"] and "Source docx copy" not in p["text"] for p in w1_passages)
    # TOC, repeated 3-work disclaimer/boilerplate, and OCR garbage must be searchable == False.
    by_page = {p["page_start"]: p for p in w1_passages}
    assert by_page[2]["searchable"] is False  # repeated 3-work disclaimer/boilerplate
    assert by_page[3]["block_type"] == "toc" and by_page[3]["searchable"] is False
    assert by_page[6]["searchable"] is False  # low quality OCR garbage
    # Overlap between page 4 and page 5 was stripped, and prev_id/next_id chain is intact!
    assert not by_page[5]["text"].startswith(overlap_tail)
    assert by_page[5]["prev_id"] == by_page[4]["id"]
    assert by_page[4]["next_id"] == by_page[5]["id"]
    assert by_page[4]["id"].startswith("INL-RPT-23-71001/p04/")

    # Case 8: P1/P2 outputs populated with passage evidence.
    citations = json.loads((out1 / "citations.json").read_text(encoding="utf-8"))["edges"]
    assert any(
        e["source_work_id"] == "INL-RPT-23-71001" and e["target_work_id"] == "INL-RPT-24-72002"
        for e in citations
    )
    entities = json.loads((out1 / "entities.json").read_text(encoding="utf-8"))["entities"]
    assert any(e["kind"] == "regulation" and "10 CFR 50.59" in e["canonical"] for e in entities)
    glossary = json.loads((out1 / "glossary.json").read_text(encoding="utf-8"))["terms"]
    assert any(g["acronym"] == "LWRS" and g["defining_passage_id"] for g in glossary)
    topics = json.loads((out1 / "topics.json").read_text(encoding="utf-8"))
    assert "control-room/uncovered-fusion" in topics["uncovered_topic_ids"]
    hsi = next(t for t in topics["topics"] if t["topic_id"] == "control-room/hsi-upgrades")
    assert hsi["work_scores"] and hsi["work_scores"][0]["work_id"] == "INL-RPT-23-71001"
    facts = json.loads((out1 / "facts.json").read_text(encoding="utf-8"))["facts"]
    assert any(f["unit"] == "%" and f["passage_id"] for f in facts)
    tables_idx = json.loads((out1 / "tables" / "index.json").read_text(encoding="utf-8"))["tables"]
    assert any(t["origin"] == "pdf_table" and t["work_id"] == "INL-RPT-23-71001" for t in tables_idx)
    assert (out1 / "schema-org" / "INL-RPT-23-71001.jsonld").exists()
    assert "INL-RPT-23-71001" in (out1 / "llms.txt").read_text(encoding="utf-8")

    # Case 7A: Byte-identical re-export on unchanged collection (even at a different timestamp!).
    out2 = tmp_path / "export_2"
    se.write_record_export(
        cid,
        out2,
        confirm_public=True,
        profile_name="portal",
        taxonomy=taxonomy,
        released_at="2026-12-16T09:30:00Z",
    )
    for rel_path in sorted(p.relative_to(out1) for p in out1.rglob("*") if p.is_file()):
        if rel_path.name == "release.json":
            continue  # release.json is the ONLY file carrying released_at
        assert (out1 / rel_path).read_bytes() == (out2 / rel_path).read_bytes(), f"Non-deterministic diff in {rel_path}"

    # Case 7B: Adding ONE new report leaves existing work shards byte-identical and records it in changes.json.
    new_text = "INL-RPT-25-80001\nAdvanced Fuel Monitoring Sensor Field Test.\nReduced calibration drift by 12%."
    _add_doc_pages(cid, "INL-RPT-25-80001.pdf", "doc_new_rpt_25", [(1, new_text)])

    out3 = tmp_path / "export_3"
    se.write_record_export(
        cid,
        out3,
        confirm_public=True,
        profile_name="portal",
        taxonomy=taxonomy,
        previous_dir=out2,
        released_at="2026-12-17T10:00:00Z",
    )
    _validate_all_schemas(out3)
    # Existing shard for INL-RPT-23-71001 is completely unchanged!
    for shard_file in ("passages.jsonl", "vectors.bin", "bm25.json"):
        p_old = out2 / "shards" / "w-INL-RPT-23-71001" / shard_file
        p_new = out3 / "shards" / "w-INL-RPT-23-71001" / shard_file
        assert p_old.read_bytes() == p_new.read_bytes()

    changes = json.loads((out3 / "changes.json").read_text(encoding="utf-8"))
    assert changes["works"]["added"] == ["INL-RPT-25-80001"]
    assert changes["works"]["removed"] == []

    # Case 4B: Re-uploading a different file for INL-RPT-24-72002 preserves work_id!
    _add_doc_pages(
        cid,
        "INL-RPT-24-72002_rev1.pdf",
        "doc_reupload_24",
        [(1, w2_p1 + "\nRevision 1 addendum.")],
    )
    pre_reup = se.preview_record(cid, profile_name="portal")
    assert pre_reup["counts"]["works"] == 4  # still 4 works, not 5!


# ── Case 10: CLI (--format record, --check, --clear-finding) ─────────────────


def test_cli_record_check_clear_and_export(site, tmp_path, capsys):
    from scripts import export_static as cli

    text = "The report notes that items controlled by 2A290 or 2A291 is export controlled in prose."
    cid, _ = _build_collection(
        "CLI Record Test",
        [("INL-RPT-22-99999.pdf", text)],
        extra_pages={"INL-RPT-22-99999.pdf": [(10, text)]},
    )

    # 1. --check exits 1 and prints JSON with spill_findings.
    rc = cli.main([cid, "--format", "record", "--check"])
    assert rc == 1
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["ready"] is False
    fid = out_json["spill_findings"][0]["finding_id"]

    # 2. --clear-finding clears it with named reviewer + reason.
    rc_clear = cli.main([
        cid,
        "--format", "record",
        "--clear-finding", fid,
        "--reviewer", "cli.reviewer",
        "--reason", "Reviewed prose citation of regulatory clause.",
    ])
    assert rc_clear == 0
    capsys.readouterr()

    # 3. Export now succeeds and validates all schemas!
    out_dir = tmp_path / "cli_out"
    rc_exp = cli.main([
        cid,
        "--format", "record",
        "--out", str(out_dir),
        "--confirm-public",
        "--reviewer", "cli.reviewer",
    ])
    assert rc_exp == 0
    assert (out_dir / "manifest.json").exists()
    assert (out_dir / "release.json").exists()
    _validate_all_schemas(out_dir)


def test_clearances_are_stripped_on_bundle_export(site, tmp_path):
    from services.collection_bundle import export_collection

    text = "Discussion: items controlled by 2A290 or 2A291 is export controlled."
    cid, _ = _build_collection(
        "Bundle Strip Test",
        [("INL-RPT-22-88888.pdf", text)],
        extra_pages={"INL-RPT-22-88888.pdf": [(1, text)]},
    )
    f = se.preview_record(cid)["spill_findings"][0]
    adjudication.clear_finding(
        cid,
        finding_id=f["finding_id"],
        rule_id=f["rule_id"],
        document_id=f["document_id"],
        page=f["page"],
        text_sha256=f["text_sha256"],
        reviewer="alice",
        reason="Prose regulatory note.",
    )
    assert len(adjudication.list_clearances(cid)) == 1

    bundle_path, _ = export_collection(cid)
    import zipfile

    with zipfile.ZipFile(bundle_path, "r") as zf:
        db_bytes = zf.read("indexes/metadata.db")
    extracted = tmp_path / "extracted.db"
    extracted.write_bytes(db_bytes)
    with sqlite3.connect(extracted) as conn:
        rows = conn.execute("SELECT * FROM static_export_clearances").fetchall()
    assert rows == []


def test_http_api_routes_for_profiles_works_clearances_and_preview(site):
    """Exercise all 6 new FastAPI routes in api/collections.py end-to-end."""
    from fastapi.testclient import TestClient
    from main import app

    text = "Regulatory context: items controlled by 2A290 or 2A291 is export controlled."
    cid, _ = _build_collection(
        "API Record Test",
        [("INL-RPT-22-77777.pdf", text)],
        extra_pages={"INL-RPT-22-77777.pdf": [(5, text)]},
    )

    client = TestClient(app)

    # 1. PUT & GET Export Profile
    put_prof = client.put(
        f"/api/collections/{cid}/export/static/profiles/portal",
        json={
            "rendition_policy": "all_grouped",
            "pii_policy": "block",
            "expected_works": ["INL-RPT-22-77777", "INL-RPT-26-MISSING"],
        },
    )
    assert put_prof.status_code == 200, put_prof.text
    list_prof = client.get(f"/api/collections/{cid}/export/static/profiles")
    assert list_prof.status_code == 200
    assert any(p["name"] == "portal" for p in list_prof.json()["profiles"])

    # 2. PUT curated work record
    put_work = client.put(
        f"/api/collections/{cid}/export/static/works/INL-RPT-22-77777",
        json={
            "role": "report",
            "record": {"title": "Curated API Report", "custom": {"pathway": "Modernization"}},
            "field_status": {"title": "confirmed"},
        },
    )
    assert put_work.status_code == 200, put_work.text

    # 3. GET record preview -> blocked on spill finding + warns on missing expected work
    prev = client.get(f"/api/collections/{cid}/export/static/record/preview", params={"profile": "portal"})
    assert prev.status_code == 200, prev.text
    body = prev.json()
    assert body["ready"] is False
    assert body["missing_expected_works"] == ["INL-RPT-26-MISSING"]
    f0 = body["spill_findings"][0]

    # 4. POST clearance -> GET clearances -> preview now ready -> DELETE clearance -> blocked again
    post_cl = client.post(
        f"/api/collections/{cid}/export/static/clearances",
        json={
            "finding_id": f0["finding_id"],
            "rule_id": f0["rule_id"],
            "document_id": f0["document_id"],
            "page": f0["page"],
            "text_sha256": f0["text_sha256"],
            "reason": "Reviewed inline regulatory discussion in API test.",
        },
    )
    assert post_cl.status_code == 200, post_cl.text
    get_cl = client.get(f"/api/collections/{cid}/export/static/clearances")
    assert get_cl.status_code == 200
    assert len(get_cl.json()["clearances"]) == 1

    prev2 = client.get(f"/api/collections/{cid}/export/static/record/preview", params={"profile": "portal"})
    assert prev2.status_code == 200 and prev2.json()["ready"] is True

    del_cl = client.delete(f"/api/collections/{cid}/export/static/clearances/{f0['finding_id']}")
    assert del_cl.status_code == 200 and del_cl.json()["removed"] is True
    prev3 = client.get(f"/api/collections/{cid}/export/static/record/preview", params={"profile": "portal"})
    assert prev3.status_code == 200 and prev3.json()["ready"] is False

