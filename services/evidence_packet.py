"""Tamper-evident audit Evidence Packets for regulated Q&A reviews.

Builds a self-contained record of a single Clio question and answer: the exact
question, the model's answer, the deterministic answer-check verdict
(services/answer_check.py), every cited passage with its document ID, page,
classification/sensitivity marking, and revision/supersede status, plus a
canonical SHA-256 digest over the payload so a reviewer or auditor can verify
that the packet was not altered after export.

Standard library only (plus services.answer_check). Never calls an LLM.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from services.answer_check import check_answer, uncited_claims as find_uncited_claims

SCHEMA_VERSION = "clio.evidence-packet.v1"


def _iso_utc(timestamp: Optional[str] = None) -> str:
    if timestamp:
        return str(timestamp)
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_sources(sources: Optional[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for idx, src in enumerate(sources or [], start=1):
        if not isinstance(src, dict):
            continue
        item: Dict[str, Any] = {
            "n": int(src.get("n") or idx),
            "filename": str(src.get("filename") or ""),
            "document_id": str(src.get("document_id") or ""),
            "page_number": src.get("page_number"),
            "text_snippet": str(src.get("text_snippet") or src.get("excerpt") or ""),
        }
        if src.get("sha256"):
            item["sha256"] = str(src["sha256"])
        if src.get("sensitivity"):
            item["sensitivity"] = str(src["sensitivity"])
        if src.get("classification"):
            item["classification"] = str(src["classification"])
        if src.get("superseded_by"):
            item["superseded_by"] = src["superseded_by"]
        if src.get("duplicates"):
            item["duplicates"] = list(src["duplicates"])
        normalized.append(item)
    return normalized


def _canonical_payload_bytes(payload: Dict[str, Any]) -> bytes:
    """Deterministic UTF-8 JSON representation used for SHA-256 integrity hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def compute_digest(payload: Dict[str, Any]) -> str:
    """Return the hex SHA-256 digest of a canonical packet payload."""
    return hashlib.sha256(_canonical_payload_bytes(payload)).hexdigest()


def build_packet(
    *,
    question: str,
    answer: str,
    sources: Optional[Iterable[Dict[str, Any]]] = None,
    collection: str = "",
    provider: str = "",
    model: str = "",
    answer_checks: Optional[List[Dict[str, Any]]] = None,
    uncited_claims: Optional[List[Dict[str, Any]]] = None,
    deployment_profile: str = "",
    clio_version: str = "",
    exported_by: str = "",
    exported_at: Optional[str] = None,
    extra_context: str = "",
) -> Dict[str, Any]:
    """Build a canonical, SHA-256-sealed Evidence Packet."""
    norm_sources = _normalize_sources(sources)

    checks = list(answer_checks) if answer_checks is not None else check_answer(answer or "", norm_sources)
    uncited = (
        list(uncited_claims)
        if uncited_claims is not None
        else find_uncited_claims(answer or "", norm_sources, context=f"{question}\n{extra_context}".strip())
    )

    superseded_sources = [
        {"n": s["n"], "filename": s["filename"], "superseded_by": s["superseded_by"]}
        for s in norm_sources
        if s.get("superseded_by")
    ]
    markings = sorted({
        m
        for s in norm_sources
        for m in (s.get("classification"), s.get("sensitivity"))
        if m
    })

    verdict = "review_required" if (checks or uncited or superseded_sources) else "passed"

    payload: Dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "exported_at": _iso_utc(exported_at),
        "collection": str(collection or ""),
        "provider": str(provider or ""),
        "model": str(model or ""),
        "deployment_profile": str(deployment_profile or ""),
        "clio_version": str(clio_version or ""),
        "exported_by": str(exported_by or ""),
        "question": str(question or ""),
        "answer": str(answer or ""),
        "verification": {
            "verdict": verdict,
            "method": "deterministic_code (services/answer_check.py, no LLM)",
            "answer_checks": checks,
            "uncited_claims": uncited,
            "superseded_sources": superseded_sources,
        },
        "markings": markings,
        "sources": norm_sources,
    }

    digest = compute_digest(payload)
    return {
        "schema": SCHEMA_VERSION,
        "integrity": {
            "algorithm": "sha256",
            "digest": digest,
        },
        "payload": payload,
    }


def verify_packet(packet: Dict[str, Any]) -> Dict[str, Any]:
    """Verify the SHA-256 seal and re-run deterministic answer checks on a packet."""
    if not isinstance(packet, dict) or "payload" not in packet or "integrity" not in packet:
        return {"valid": False, "reason": "missing payload or integrity block"}

    payload = packet["payload"]
    integrity = packet["integrity"]
    if not isinstance(payload, dict) or not isinstance(integrity, dict):
        return {"valid": False, "reason": "malformed payload or integrity block"}

    expected = str(integrity.get("digest") or "").strip().lower()
    actual = compute_digest(payload)
    if not expected or actual != expected:
        return {
            "valid": False,
            "reason": "integrity digest mismatch (packet was modified after export)",
            "expected": expected,
            "actual": actual,
        }

    src_list = [s for s in (payload.get("sources") or []) if isinstance(s, dict)]
    rechecked_cited = check_answer(str(payload.get("answer") or ""), src_list)
    rechecked_uncited = find_uncited_claims(
        str(payload.get("answer") or ""),
        src_list,
        context=str(payload.get("question") or ""),
    )
    return {
        "valid": True,
        "digest": actual,
        "exported_at": payload.get("exported_at"),
        "verdict": (payload.get("verification") or {}).get("verdict"),
        "rechecked_answer_checks": rechecked_cited,
        "rechecked_uncited_claims": rechecked_uncited,
    }


def render_markdown(packet: Dict[str, Any]) -> str:
    """Render an Evidence Packet as a clean, audit-ready Markdown document."""
    payload = packet["payload"]
    digest = packet["integrity"]["digest"]
    ver = payload["verification"]
    verdict_label = (
        "PASS (all checked specifics matched cited passages; no superseded sources)"
        if ver["verdict"] == "passed"
        else "REVIEW REQUIRED (see deterministic verification findings below)"
    )

    lines: List[str] = [
        "# Clio Audit Evidence Packet",
        "",
        "> Self-contained record for peer, quality, or compliance review. "
        "Keep a human reviewer responsible for decisions and verify wording, dates, and exceptions in the originals.",
        "",
        "## Record Metadata",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Schema | `{packet['schema']}` |",
        f"| Exported (UTC) | `{payload['exported_at']}` |",
        f"| Integrity (SHA-256) | `{digest}` |",
    ]
    if payload.get("collection"):
        lines.append(f"| Collection | {payload['collection']} |")
    if payload.get("provider") or payload.get("model"):
        model_label = " / ".join(p for p in (payload.get("provider"), payload.get("model")) if p)
        lines.append(f"| Model | `{model_label}` |")
    if payload.get("deployment_profile"):
        lines.append(f"| Deployment profile | `{payload['deployment_profile']}` |")
    if payload.get("markings"):
        lines.append(f"| Markings | {', '.join(payload['markings'])} |")
    lines.append(f"| Deterministic check | **{verdict_label}** |")

    lines += [
        "",
        "## Question",
        "",
        payload["question"] or "_(no question recorded)_",
        "",
        "## Answer",
        "",
        payload["answer"] or "_(empty answer)_",
        "",
        "## Deterministic Verification Findings",
        "",
        f"- Method: `{ver['method']}`",
    ]

    if not ver["answer_checks"] and not ver["uncited_claims"] and not ver["superseded_sources"]:
        lines.append("- Findings: None — all checked figures, dates, identifiers, quotes, bounds, and polarity checks matched cited passages.")
    else:
        for item in ver["answer_checks"]:
            missing = ", ".join(item.get("missing") or [])
            lines.append(f"- **Cited sentence check ({item.get('reason', 'mismatch')}):** {missing}")
        for item in ver["uncited_claims"]:
            missing = ", ".join(item.get("missing") or [])
            lines.append(f"- **Uncited sentence specific not in evidence:** {missing} (`{item.get('sentence', '')}`)")
        for sup in ver["superseded_sources"]:
            lines.append(
                f"- **Superseded source cited:** `[Source {sup['n']}]` {sup['filename']} "
                f"(replaced by `{sup['superseded_by']}`)"
            )

    lines += ["", "## Cited & Retrieved Evidence", ""]
    if not payload["sources"]:
        lines.append("_No source passages were attached._")
    else:
        for src in payload["sources"]:
            loc = f", page / section {src['page_number']}" if src.get("page_number") else ""
            meta_bits = []
            if src.get("document_id"):
                meta_bits.append(f"doc `{src['document_id']}`")
            if src.get("sha256"):
                meta_bits.append(f"sha256 `{src['sha256']}`")
            if src.get("classification"):
                meta_bits.append(f"classification `{src['classification']}`")
            if src.get("sensitivity"):
                meta_bits.append(f"sensitivity `{src['sensitivity']}`")
            if src.get("superseded_by"):
                meta_bits.append(f"**OLDER VERSION — replaced by `{src['superseded_by']}`**")
            meta_suffix = f" ({'; '.join(meta_bits)})" if meta_bits else ""
            lines.append(f"### [Source {src['n']}] {src['filename']}{loc}")
            if meta_suffix:
                lines.append(meta_suffix.strip())
            lines.append("")
            snippet = src.get("text_snippet") or ""
            for sline in snippet.splitlines() or [""]:
                lines.append(f"> {sline}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"
