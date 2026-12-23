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

from services.answer_check import (
    annotate_claim_verification,
    check_answer,
    uncited_claims as find_uncited_claims,
)

SCHEMA_VERSION = "clio.evidence-packet.v1"
SCHEMA_VERSION_V2 = "clio.evidence-packet.v2"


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

    schema = str(packet.get("schema") or payload.get("schema") or SCHEMA_VERSION)
    if schema == SCHEMA_VERSION_V2:
        out: Dict[str, Any] = {
            "valid": True,
            "schema": schema,
            "bundle_kind": payload.get("bundle_kind"),
            "digest": actual,
            "exported_at": payload.get("exported_at"),
            "audit_chain_valid": (payload.get("audit_chain") or {}).get("valid"),
        }
        if payload.get("bundle_kind") == "qa_session":
            src_list = [s for s in (payload.get("sources") or []) if isinstance(s, dict)]
            out["rechecked_answer_checks"] = check_answer(str(payload.get("answer") or ""), src_list)
            out["rechecked_uncited_claims"] = find_uncited_claims(
                str(payload.get("answer") or ""),
                src_list,
                context=str(payload.get("question") or ""),
            )
        return out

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
    if str(packet.get("schema") or "") == SCHEMA_VERSION_V2:
        return render_bundle_markdown(packet)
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


# ── v2 Immutable Verification Bundle (Pillar 4) ──────────────────────────


def build_verification_bundle(
    *,
    bundle_kind: str,
    collection: str = "default",
    entity: Optional[Dict[str, Any]] = None,
    basis_summary: Optional[Dict[str, Any]] = None,
    links: Optional[Iterable[Dict[str, Any]]] = None,
    verifications: Optional[Iterable[Dict[str, Any]]] = None,
    audit_chain: Optional[Dict[str, Any]] = None,
    question: Optional[str] = None,
    answer: Optional[str] = None,
    sources: Optional[Iterable[Dict[str, Any]]] = None,
    change_impact: Optional[Dict[str, Any]] = None,
    prompt_model_meta: Optional[Dict[str, Any]] = None,
    deployment_profile: str = "",
    clio_version: str = "",
    exported_by: str = "",
    exported_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a canonical SHA-256-sealed v2 verification bundle for NQA-1-style review.

    Supports ``pra_entity_basis``, ``qa_session``, and ``change_impact_screening``.
    """
    payload: Dict[str, Any] = {
        "schema": SCHEMA_VERSION_V2,
        "bundle_kind": str(bundle_kind),
        "exported_at": _iso_utc(exported_at),
        "collection": str(collection or ""),
        "exported_by": str(exported_by or ""),
        "deployment_profile": str(deployment_profile or ""),
        "clio_version": str(clio_version or ""),
        "prompt_model_meta": dict(prompt_model_meta or {}),
    }

    if entity is not None:
        payload["entity"] = entity
    if basis_summary is not None:
        payload["basis_summary"] = basis_summary
    if links is not None:
        payload["links"] = list(links)
    if verifications is not None:
        payload["verifications"] = list(verifications)
    if audit_chain is not None:
        payload["audit_chain"] = audit_chain
    if change_impact is not None:
        payload["change_impact"] = change_impact

    if bundle_kind == "qa_session" or question is not None or answer is not None:
        norm_sources = _normalize_sources(sources)
        q_str = str(question or "")
        a_str = str(answer or "")
        payload["question"] = q_str
        payload["answer"] = a_str
        payload["sources"] = norm_sources
        payload["claim_verifications"] = annotate_claim_verification(a_str, norm_sources, context=q_str)
        payload["answer_checks"] = check_answer(a_str, norm_sources)
        payload["uncited_claims"] = find_uncited_claims(a_str, norm_sources, context=q_str)

    # Collect classification markings across linked citations or Q&A sources.
    markings: set[str] = set()
    for lnk in payload.get("links") or []:
        cit = lnk.get("citation") or {}
        if cit.get("classification_tier"):
            markings.add(str(cit["classification_tier"]))
    for src in payload.get("sources") or []:
        for key in ("classification", "sensitivity"):
            if src.get(key):
                markings.add(str(src[key]))
    payload["markings"] = sorted(markings)

    digest = compute_digest(payload)
    return {
        "schema": SCHEMA_VERSION_V2,
        "integrity": {
            "algorithm": "sha256",
            "digest": digest,
        },
        "payload": payload,
    }


def render_bundle_markdown(packet: Dict[str, Any]) -> str:
    """Render a v2 verification bundle as audit-ready Markdown."""
    payload = packet["payload"]
    digest = packet["integrity"]["digest"]
    kind = payload.get("bundle_kind", "verification_bundle")

    lines: List[str] = [
        "# Clio Engineering Verification Bundle",
        "",
        "> Immutable, SHA-256-sealed engineering evidence package. Verify hashes and original documents before licensing or safety-basis reliance.",
        "",
        "## Bundle Metadata",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Schema | `{packet.get('schema', SCHEMA_VERSION_V2)}` |",
        f"| Bundle kind | `{kind}` |",
        f"| Exported (UTC) | `{payload.get('exported_at', '')}` |",
        f"| Collection | `{payload.get('collection', '')}` |",
        f"| Bundle SHA-256 | `{digest}` |",
    ]
    if payload.get("exported_by"):
        lines.append(f"| Exported by | `{payload['exported_by']}` |")
    if payload.get("markings"):
        lines.append(f"| Markings | {', '.join(payload['markings'])} |")
    meta = payload.get("prompt_model_meta") or {}
    if meta:
        meta_bits = [f"{k}={v}" for k, v in sorted(meta.items()) if v]
        if meta_bits:
            lines.append(f"| Model / Prompt | `{', '.join(meta_bits)}` |")
    chain = payload.get("audit_chain")
    if isinstance(chain, dict):
        status_str = "VALID" if chain.get("valid") else "INVALID"
        lines.append(
            f"| Audit Ledger Chain | **{status_str}** ({chain.get('count', 0)} records, head `{str(chain.get('head_sha256') or 'GENESIS')[:16]}`) |"
        )

    entity = payload.get("entity")
    if isinstance(entity, dict):
        lines += [
            "",
            f"## PRA Entity: `{entity.get('native_id', '')}`",
            "",
            f"- **Project:** `{entity.get('project_id', '')}`",
            f"- **Entity type:** `{entity.get('entity_type', '')}`",
            f"- **Canonical ID:** `{entity.get('canonical_entity_id', '')}`",
        ]
        if entity.get("description"):
            lines.append(f"- **Description:** {entity['description']}")
        params = []
        if entity.get("mean_probability") is not None:
            params.append(f"p = {entity['mean_probability']}")
        if entity.get("failure_rate") is not None:
            params.append(f"lambda = {entity['failure_rate']}/h")
        if entity.get("mission_time_hr") is not None:
            params.append(f"mission_time = {entity['mission_time_hr']} hr")
        if entity.get("distribution_type"):
            params.append(f"dist = {entity['distribution_type']}")
        if params:
            lines.append(f"- **Parameters:** `{' | '.join(params)}`")
        summary = payload.get("basis_summary") or {}
        if summary:
            lines.append(
                f"- **Basis Status:** `{summary.get('status', 'UNKNOWN')}` "
                f"(verified: {summary.get('verified_count', 0)}, stale: {summary.get('stale_count', 0)}, total links: {summary.get('total_links', 0)})"
            )

    links = payload.get("links") or []
    if links:
        lines += ["", "## Linked Documentary Evidence", ""]
        for idx, lnk in enumerate(links, start=1):
            cit = lnk.get("citation") or {}
            lines.append(
                f"### {idx}. {cit.get('filename') or cit.get('document_id', '')} (p.{cit.get('page_number', 1)}) — `{lnk.get('lifecycle_state', '')}`"
            )
            lines.append(
                f"- **Citation ID:** `{cit.get('citation_id', '')}` | **Revision:** `{cit.get('revision_label') or 'Rev 1'}` "
                f"| **Active:** `{cit.get('is_active_revision', True)}` | **Relation:** `{lnk.get('relation_type', '')}`"
            )
            if cit.get("doc_sha256"):
                lines.append(f"- **Document SHA-256:** `{cit['doc_sha256']}`")
            if cit.get("section_path"):
                lines.append(f"- **Section:** `{cit['section_path']}`")
            if lnk.get("verified_by"):
                lines.append(f"- **Reviewer Sign-Off:** `{lnk['verified_by']}` at `{lnk.get('verified_at', '')}`")
            if lnk.get("rationale"):
                lines.append(f"- **Rationale:** {lnk['rationale']}")
            if lnk.get("stale_warning"):
                sw = lnk["stale_warning"]
                lines.append(
                    f"- **Stale Revision Warning:** Superseded by `{sw.get('superseding_filename') or sw.get('superseding_doc_id')}` "
                    f"({sw.get('superseding_revision') or 'newer rev'})"
                )
            lines.append("")
            for ex_ln in str(cit.get("excerpt") or "").splitlines() or [""]:
                lines.append(f"> {ex_ln}")
            lines.append("")

    if payload.get("question") or payload.get("answer"):
        lines += [
            "",
            "## Question & Verified Synthesis",
            "",
            f"**Question:** {payload.get('question', '')}",
            "",
            payload.get("answer", ""),
            "",
        ]
        claims = payload.get("claim_verifications") or []
        if claims:
            lines += ["### Sentence-Level Claim Binding", ""]
            for c in claims:
                cids = ", ".join(c.get("citation_ids") or []) or "none"
                lines.append(f"- `[{c.get('status')}]` (citations: `{cids}`): {c.get('sentence', '')}")
            lines.append("")

    verifications = payload.get("verifications") or []
    if verifications:
        lines += ["", "## Immutable Verification Sign-Off Ledger (Hash-Chained)", ""]
        lines += ["| Seq | State | Reviewer | Role | Recorded (UTC) | Record SHA-256 |", "|---|---|---|---|---|---|"]
        for v in verifications:
            lines.append(
                f"| #{v.get('sequence_num', '')} | `{v.get('new_state', '')}` | `{v.get('reviewer_id', '')}` "
                f"| `{v.get('reviewer_role') or ''}` | `{v.get('recorded_at', '')}` | `{str(v.get('record_sha256') or '')[:16]}` |"
            )

    return "\n".join(lines).rstrip() + "\n"


def _pdf_escape(text: str) -> str:
    # Keep PDF Type1 WinAnsi safe ASCII text so offline rendering never fails on Unicode symbols.
    safe = (
        str(text or "")
        .replace("\u2014", "--")
        .replace("\u2013", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2026", "...")
        .replace("\u00b7", " | ")
        .replace("\u2192", "->")
    )
    safe = safe.encode("ascii", "replace").decode("ascii")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_ascii(text: str, width: int) -> List[str]:
    out: List[str] = []
    for raw_line in str(text or "").splitlines() or [""]:
        line = raw_line.rstrip()
        if not line:
            out.append("")
            continue
        while len(line) > width:
            cut = line.rfind(" ", 0, width)
            if cut <= 0:
                cut = width
            out.append(line[:cut].rstrip())
            line = line[cut:].lstrip()
        out.append(line)
    return out


def render_bundle_pdf(packet: Dict[str, Any]) -> bytes:
    """Render an Evidence Packet (v1 or v2) into a self-contained offline PDF 1.4 document.

    Pure Python standard library only (Type1 Helvetica / Helvetica-Bold / Courier);
    zero external binaries, fonts, or network calls so it works inside strict air-gap enclaves.
    """
    md_text = render_markdown(packet)
    digest = str((packet.get("integrity") or {}).get("digest") or "")

    # Convert Markdown lines into typed (font, size, text) rows for clean PDF layout.
    styled_rows: List[tuple[str, int, str]] = []
    for raw in md_text.splitlines():
        s = raw.strip()
        if s.startswith("# "):
            styled_rows.append(("F2", 15, s[2:].strip()))
            styled_rows.append(("F1", 6, ""))
        elif s.startswith("## "):
            styled_rows.append(("F1", 6, ""))
            styled_rows.append(("F2", 12, s[3:].strip()))
        elif s.startswith("### "):
            styled_rows.append(("F1", 4, ""))
            styled_rows.append(("F2", 10, s[4:].strip()))
        elif s.startswith("|---"):
            continue
        elif s.startswith("|") and s.endswith("|"):
            cells = [c.strip().replace("`", "").replace("**", "") for c in s.strip("|").split("|")]
            row_txt = "  |  ".join(cells)
            for wl in _wrap_ascii(row_txt, 88):
                styled_rows.append(("F3", 8, wl))
        elif s.startswith("> "):
            body = s[2:].replace("`", "").replace("**", "")
            for wl in _wrap_ascii(body, 86):
                styled_rows.append(("F3", 8, "  " + wl))
        elif not s:
            styled_rows.append(("F1", 6, ""))
        else:
            clean = s.replace("`", "").replace("**", "")
            for wl in _wrap_ascii(clean, 92):
                styled_rows.append(("F1", 9, wl))

    # Paginate on US Letter (612 x 792 pt), margins 48 pt, footer at y=30 pt.
    pages_ops: List[List[str]] = []
    cur_ops: List[str] = []
    y = 744
    min_y = 54

    for font, size, text in styled_rows:
        line_h = size + 4
        if y - line_h < min_y:
            pages_ops.append(cur_ops)
            cur_ops = []
            y = 744
        if text:
            cur_ops.append(f"BT /{font} {size} Tf 48 {y} Td ({_pdf_escape(text)}) Tj ET")
        y -= line_h
    if cur_ops or not pages_ops:
        pages_ops.append(cur_ops)

    total_pages = len(pages_ops)
    for idx, ops in enumerate(pages_ops, start=1):
        footer = f"Clio Verification Bundle  |  SHA-256: {digest[:24]}...  |  Page {idx} of {total_pages}"
        ops.append(f"BT /F3 7 Tf 48 28 Td ({_pdf_escape(footer)}) Tj ET")

    # Assemble minimal, spec-compliant PDF 1.4 object table.
    # 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold, 5: F3 Courier,
    # followed by pairs of (Content stream, Page dict).
    objects: List[bytes] = []
    page_obj_nums: List[int] = []
    base_obj = 6
    for i in range(total_pages):
        page_obj_nums.append(base_obj + i * 2 + 1)

    kids_str = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [ {kids_str} ] /Count {total_pages} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")

    for i, ops in enumerate(pages_ops):
        content_num = base_obj + i * 2
        stream_bytes = ("\n".join(ops) + "\n").encode("ascii")
        objects.append(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream"
        )
        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
            f"/Contents {content_num} 0 R >>"
        ).encode("ascii")
        objects.append(page_dict)

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: List[int] = [0]
    for obj_num, body in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{obj_num} 0 obj\n".encode("ascii"))
        buf.extend(body)
        buf.extend(b"\nendobj\n")

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)

