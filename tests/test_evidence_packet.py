"""Tests for tamper-evident Audit Evidence Packets (services/evidence_packet.py & scripts/evidence_packet.py)."""

import json
import subprocess
import sys
from pathlib import Path

from services.evidence_packet import build_packet, render_markdown, verify_packet

ROOT = Path(__file__).resolve().parent.parent


def _sample_sources():
    return [
        {
            "filename": "WI-2140-rev-G.pdf",
            "document_id": "doc-rev-g",
            "page_number": 2,
            "classification": "CUI",
            "text_snippet": "Torque the 7731-204 bracket mounting screws to 32 +/- 2 in-lb starting at Lot 2611 (ECN-0419).",
        }
    ]


def test_evidence_packet_seals_verifies_and_detects_tampering():
    packet = build_packet(
        question="What torque applies to 7731-204 bracket screws starting at Lot 2611?",
        answer="Torque the 7731-204 bracket mounting screws to 32 in-lb per ECN-0419 [Source 1].",
        sources=_sample_sources(),
        collection="Quality Controlled Docs",
        provider="ollama",
        model="llama3.3",
        exported_at="2026-12-15T18:00:00Z",
    )
    assert packet["payload"]["verification"]["verdict"] == "passed"
    assert packet["payload"]["markings"] == ["CUI"]

    result = verify_packet(packet)
    assert result["valid"] is True
    assert result["verdict"] == "passed"
    assert result["rechecked_answer_checks"] == []

    # Any post-export modification breaks the SHA-256 seal.
    tampered = json.loads(json.dumps(packet))
    tampered["payload"]["answer"] = tampered["payload"]["answer"].replace("32", "28")
    bad = verify_packet(tampered)
    assert bad["valid"] is False
    assert "mismatch" in bad["reason"]


def test_evidence_packet_flags_unsupported_numbers_and_superseded_sources():
    sources = _sample_sources()
    sources[0]["superseded_by"] = "WI-2140-rev-H.pdf"
    packet = build_packet(
        question="What torque applies?",
        answer="Use 45 in-lb on the 7731-204 bracket [Source 1].",
        sources=sources,
    )
    assert packet["payload"]["verification"]["verdict"] == "review_required"
    assert packet["payload"]["verification"]["answer_checks"]
    assert packet["payload"]["verification"]["superseded_sources"]

    md = render_markdown(packet)
    assert "REVIEW REQUIRED" in md
    assert "WI-2140-rev-H.pdf" in md
    assert "45" in md
    assert packet["integrity"]["digest"] in md


def test_evidence_packet_cli_build_and_verify(tmp_path):
    inp = tmp_path / "qa.json"
    out = tmp_path / "packet.json"
    md = tmp_path / "packet.md"
    inp.write_text(json.dumps({
        "question": "What torque applies to 7731-204?",
        "answer": "32 in-lb under ECN-0419 [Source 1].",
        "sources": _sample_sources(),
    }), encoding="utf-8")

    r_build = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "evidence_packet.py"),
         "build", str(inp), "--out", str(out), "--md", str(md), "--collection", "AS9100"],
        capture_output=True, text=True,
    )
    assert r_build.returncode == 0, r_build.stderr
    assert out.is_file() and md.is_file()

    r_verify = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "evidence_packet.py"), "verify", str(out)],
        capture_output=True, text=True,
    )
    assert r_verify.returncode == 0, r_verify.stderr
    assert "VALID" in r_verify.stdout


def test_verify_image_script_uses_lf_and_checks_cosign_and_sbom():
    raw = (ROOT / "scripts" / "verify_image.sh").read_bytes()
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    assert "cosign verify" in text
    assert "{{json .SBOM}}" in text
    assert "{{json .Provenance}}" in text
