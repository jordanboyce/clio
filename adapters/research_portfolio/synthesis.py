"""Cross-report synthesis & pre-export AI authoring pipelines for ``adapters/research_portfolio/``.

Runs inside Clio *before export* with human-in-the-loop verification to generate
and lock:
1. **Role-Tailored Executive Briefs** per milestone across configured personas
   (e.g., ``UTILITY_EXECUTIVE``, ``PLANT_ENGINEER``, ``REGULATORY_REVIEWER``),
   with every claim bound to verified ``citation_span_id``s.
2. **Milestone Dependency & Evolution Threads** linking foundational reports ->
   utility pilots -> 2028/2035 operational targets.
3. **Industry "Who's Doing What" Capability Matrix** mapping plant problems to
   milestones, pilot sites, maturity, and open gaps.

Supports BOTH an optional LLM synthesis callable (``llm_fn``) AND a deterministic
zero-network extractive fallback so air-gapped deployments and automated tests
can run identically without external API keys.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from adapters.research_portfolio.store import ResearchPortfolioStore
from services.access_tiers import effective_document_tier, is_permitted, strictest_tier
from services.epistemic import verify_claim_citations
from services.sqlite_utils import sqlite_connect

# Optional LLM hook signature: (system_prompt: str, user_prompt: str) -> str (JSON)
LLMCallable = Callable[[str, str], str]

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


def _split_sentences(text: str) -> List[str]:
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return []
    parts = [s.strip() for s in _SENTENCE_SPLIT_RE.split(clean) if len(s.strip()) >= 20]
    return parts or ([clean] if len(clean) >= 12 else [])


def _load_collection_spans_and_docs(
    db_path: Path,
    *,
    collection: Optional[Mapping[str, Any]] = None,
    ceiling: Optional[str] = None,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Set[str]]:
    """Load permitted documents, their citation_spans, and superseded document IDs."""
    docs: Dict[str, Dict[str, Any]] = {}
    spans: Dict[str, Dict[str, Any]] = {}
    superseded: Set[str] = set()

    with sqlite_connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        doc_rows = conn.execute("SELECT * FROM documents").fetchall()
        for r in doc_rows:
            d = dict(r)
            eff = effective_document_tier(collection, d)
            d["effective_access_tier"] = eff
            if ceiling and not is_permitted(eff, ceiling):
                continue
            docs[d["document_id"]] = d
            if d.get("superseded_by"):
                superseded.add(d["document_id"])

        if docs:
            marks = ",".join("?" for _ in docs)
            span_rows = conn.execute(
                f"SELECT * FROM citation_spans WHERE document_id IN ({marks}) "
                f"ORDER BY document_id, page_number, char_start",
                list(docs.keys()),
            ).fetchall()
            for r in span_rows:
                s = dict(r)
                spans[s["citation_id"]] = s

    return docs, spans, superseded


def _milestone_candidate_spans(
    store: ResearchPortfolioStore,
    milestone: Dict[str, Any],
    all_spans: Dict[str, Dict[str, Any]],
    *,
    evidence_ceiling: Optional[str] = None,
    docs: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Collect citation spans backing a milestone at or below ``evidence_ceiling``."""
    target_doc_ids: Set[str] = set()
    target_span_ids: Set[str] = set()

    # Deliverables linked to this milestone
    for d in store.list_deliverables(milestone["milestone_id"]):
        if d.get("document_id"):
            if evidence_ceiling and docs is not None and d["document_id"] not in docs:
                continue
            target_doc_ids.add(str(d["document_id"]))

    # Explicit public_evidence_links (may be span IDs or dicts with citation_span_id / document_id)
    for lnk in milestone.get("public_evidence_links") or []:
        if isinstance(lnk, dict):
            if lnk.get("citation_span_id"):
                target_span_ids.add(str(lnk["citation_span_id"]))
            if lnk.get("document_id"):
                target_doc_ids.add(str(lnk["document_id"]))
        elif isinstance(lnk, str):
            if lnk.startswith("cit_"):
                target_span_ids.add(lnk)
            else:
                target_doc_ids.add(lnk)

    # Value metrics already bound to this milestone
    for m in store.list_value_metrics(milestone["milestone_id"]):
        if m.get("citation_span_id"):
            target_span_ids.add(str(m["citation_span_id"]))

    # Internal docs only when evidence_ceiling permits them (never for PUBLIC_RELEASED briefs!)
    if evidence_ceiling != "PUBLIC_RELEASED":
        for did in milestone.get("internal_document_ids") or []:
            if docs is None or str(did) in docs:
                target_doc_ids.add(str(did))

    selected: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for sid in sorted(target_span_ids):
        if sid in all_spans and sid not in seen:
            seen.add(sid)
            selected.append(all_spans[sid])
    for s in all_spans.values():
        if s["document_id"] in target_doc_ids and s["citation_id"] not in seen:
            seen.add(s["citation_id"])
            selected.append(s)

    return selected


def _score_sentence_for_persona(sentence: str, focus_keywords: Sequence[str]) -> Tuple[int, int]:
    low = sentence.lower()
    kw_hits = sum(1 for kw in focus_keywords if kw in low)
    has_metric = 1 if re.search(r"\b\d+(?:\.\d+)?\s*(?:%|\$|million|hours|days|trl|mw)\b", low) else 0
    return kw_hits, has_metric


def _deterministic_persona_brief(
    milestone: Dict[str, Any],
    persona_cfg: Dict[str, Any],
    candidate_spans: Sequence[Dict[str, Any]],
    max_claims: int = 3,
) -> Dict[str, Any]:
    """Deterministic extractive synthesis: selects best persona-relevant sentences locked to span IDs."""
    focus = persona_cfg.get("focus_keywords") or []
    scored: List[Tuple[Tuple[int, int, int], str, str]] = []

    for idx, span in enumerate(candidate_spans):
        sid = span["citation_id"]
        for sent in _split_sentences(span.get("excerpt_text") or ""):
            kw_hits, has_metric = _score_sentence_for_persona(sent, focus)
            scored.append(((kw_hits, has_metric, -idx), sent, sid))

    scored.sort(key=lambda item: item[0], reverse=True)
    claims: List[Dict[str, Any]] = []
    seen_text: Set[str] = set()
    for _score, sent, sid in scored:
        key = sent.lower()
        if key in seen_text:
            continue
        seen_text.add(key)
        claims.append({
            "claim_id": f"{milestone['milestone_id']}-{persona_cfg['id'].lower()}-{len(claims) + 1}",
            "text": sent,
            "citation_span_ids": [sid],
            "verification_status": "DRAFT_AI_PROPOSED",
        })
        if len(claims) >= max_claims:
            break

    headline = (
        f"{persona_cfg.get('short_label') or persona_cfg['id']} Brief: {milestone['title']}"
    )
    if claims:
        summary_lines = [f"- {c['text']} [{c['citation_span_ids'][0]}]" for c in claims]
        summary_md = "\n".join(summary_lines)
    else:
        summary_md = (
            f"No citation-locked passages available yet for {milestone['title']} "
            f"under this access tier."
        )

    return {
        "headline": headline,
        "summary_markdown": summary_md,
        "claims": claims,
        "model_fingerprint": "deterministic-extractive-v1",
    }


def _llm_persona_brief(
    llm_fn: LLMCallable,
    milestone: Dict[str, Any],
    persona_cfg: Dict[str, Any],
    candidate_spans: Sequence[Dict[str, Any]],
    model_fingerprint: str,
) -> Dict[str, Any]:
    """Invoke an injected LLM callable to author a structured claim-locked persona brief."""
    span_block = "\n".join(
        f"- [{s['citation_id']}] (p.{s['page_number']}): {s['excerpt_text'][:500]}"
        for s in candidate_spans[:12]
    )
    system_prompt = (
        "You are an expert DOE LWRS technical synthesizer. Return strict JSON with keys "
        "'headline', 'summary_markdown', and 'claims' (list of objects with 'text' and "
        "'citation_span_ids'). Every single claim MUST cite at least one valid citation_span_id "
        "from the provided evidence. Never invent numbers or external claims."
    )
    user_prompt = (
        f"Persona: {persona_cfg['label']} ({persona_cfg['id']})\n"
        f"Milestone: {milestone['title']} ({milestone.get('report_number') or milestone['milestone_id']})\n"
        f"Horizon: {milestone.get('transformation_horizon')} | Pillar: {milestone.get('research_pillar')} | "
        f"Function: {milestone.get('plant_function')} | TRL: {milestone.get('trl_level')}\n\n"
        f"Verified Evidence Spans:\n{span_block}\n"
    )
    raw = llm_fn(system_prompt, user_prompt)
    parsed = json.loads(raw)
    claims = [
        {
            "claim_id": c.get("claim_id") or f"{milestone['milestone_id']}-{persona_cfg['id'].lower()}-{i}",
            "text": str(c.get("text") or "").strip(),
            "citation_span_ids": list(c.get("citation_span_ids") or []),
            "verification_status": "DRAFT_AI_PROPOSED",
        }
        for i, c in enumerate(parsed.get("claims") or [], start=1)
        if str(c.get("text") or "").strip()
    ]
    return {
        "headline": str(parsed.get("headline") or f"{persona_cfg['label']}: {milestone['title']}"),
        "summary_markdown": str(parsed.get("summary_markdown") or ""),
        "claims": claims,
        "model_fingerprint": model_fingerprint or "custom-llm",
    }


def generate_persona_briefs(
    db_path: Path,
    milestone_id: str,
    *,
    collection: Optional[Mapping[str, Any]] = None,
    target_access_tier: Optional[str] = None,
    llm_fn: Optional[LLMCallable] = None,
    model_fingerprint: str = "deterministic-extractive-v1",
    strict_citations: bool = True,
    auto_verify_by: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Generate and persist role-tailored briefs for all configured personas of a milestone.

    Strictly verifies every generated claim against permitted ``citation_spans``
    before persisting. By default briefs enter ``DRAFT_AI_PROPOSED`` for
    human-in-the-loop sign-off via ``store.verify_persona_brief`` (unless
    ``auto_verify_by`` is explicitly supplied by an authorized reviewer workflow).
    """
    store = ResearchPortfolioStore(db_path)
    milestone = store.get_milestone(milestone_id)
    if not milestone:
        raise KeyError(f"Milestone '{milestone_id}' not found")

    taxonomy = store.get_active_taxonomy()
    personas = (taxonomy or {}).get("personas") or []
    brief_tier = target_access_tier or milestone["access_tier"]

    docs, all_spans, superseded = _load_collection_spans_and_docs(
        db_path, collection=collection, ceiling=brief_tier
    )
    candidate_spans = _milestone_candidate_spans(
        store, milestone, all_spans, evidence_ceiling=brief_tier, docs=docs
    )

    saved: List[Dict[str, Any]] = []
    for persona_cfg in personas:
        if llm_fn is not None and candidate_spans:
            draft = _llm_persona_brief(llm_fn, milestone, persona_cfg, candidate_spans, model_fingerprint)
        else:
            draft = _deterministic_persona_brief(milestone, persona_cfg, candidate_spans)

        # Verify every claim against permitted citation spans before storing.
        check = verify_claim_citations(
            draft["claims"],
            all_spans,
            strict=strict_citations and bool(draft["claims"]),
            allowed_document_ids=set(docs.keys()),
            superseded_document_ids=superseded,
        )
        ver_status = "ENGINEER_VERIFIED" if auto_verify_by else "DRAFT_AI_PROPOSED"
        persisted_claims = [
            {
                **c,
                "verification_status": ver_status,
                **({"verified_by": auto_verify_by} if auto_verify_by else {}),
            }
            for c in check["claims"]
        ]

        # Derive effective brief access tier from milestone + cited documents (strictest wins).
        cited_doc_tiers = [
            docs[sp["document_id"]]["effective_access_tier"]
            for c in persisted_claims
            for sid in c.get("citation_span_ids") or []
            if (sp := all_spans.get(sid)) and sp["document_id"] in docs
        ]
        effective_tier = strictest_tier(brief_tier, *cited_doc_tiers)

        row = store.upsert_persona_brief(
            milestone_id=milestone_id,
            persona=persona_cfg["id"],
            headline=draft["headline"],
            summary_markdown=draft["summary_markdown"],
            claims=persisted_claims,
            access_tier=effective_tier,
            verification_status=ver_status,
            verified_by=auto_verify_by,
            model_fingerprint=draft["model_fingerprint"],
        )
        saved.append(row)
    return saved


def build_evolution_graph(
    db_path: Path,
    *,
    collection: Optional[Mapping[str, Any]] = None,
    auto_verify_by: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Build cross-report Milestone Dependency & Evolution Threads.

    Discovers two deterministic classes of evolution edges:
      1. Explicit report-number cross-references in ``citation_spans`` text
         (``FEEDS_INTO`` / ``EXTENDS`` with exact ``citation_span_ids``).
      2. Chronological horizon & maturity progression within the same
         ``research_pillar`` + ``plant_function`` (e.g. ``NEAR_TERM`` foundational
         report -> ``HORIZON_2028`` pilot -> ``HORIZON_2035`` target).
    """
    store = ResearchPortfolioStore(db_path)
    milestones = store.list_milestones()
    if len(milestones) < 2:
        return []

    taxonomy = store.get_active_taxonomy()
    horizon_order = {
        h["id"]: idx
        for idx, h in enumerate((taxonomy or {}).get("transformation_horizons") or [])
    }

    docs, all_spans, _sup = _load_collection_spans_and_docs(db_path, collection=collection)
    deliverables_by_ms = {m["milestone_id"]: store.list_deliverables(m["milestone_id"]) for m in milestones}

    # Map document_id -> milestone_ids for cross-reference detection
    doc_to_ms: Dict[str, List[str]] = {}
    for m in milestones:
        mid = m["milestone_id"]
        for d in deliverables_by_ms.get(mid, ()):
            if d.get("document_id"):
                doc_to_ms.setdefault(str(d["document_id"]), []).append(mid)
        for did in m.get("internal_document_ids") or []:
            doc_to_ms.setdefault(str(did), []).append(mid)

    report_num_to_ms = {
        m["report_number"].strip().lower(): m
        for m in milestones
        if m.get("report_number") and m["report_number"].strip()
    }

    edges_created: List[Dict[str, Any]] = []
    ver_status = "ENGINEER_VERIFIED" if auto_verify_by else "DRAFT_AI_PROPOSED"

    # 1. Explicit report_number references across citation_spans
    for span in all_spans.values():
        citing_milestones = doc_to_ms.get(span["document_id"]) or []
        if not citing_milestones:
            continue
        text_low = (span.get("excerpt_text") or "").lower()
        for rnum_low, src_ms in report_num_to_ms.items():
            if rnum_low not in text_low:
                continue
            for tgt_mid in citing_milestones:
                if tgt_mid == src_ms["milestone_id"]:
                    continue
                tgt_ms = next((m for m in milestones if m["milestone_id"] == tgt_mid), None)
                if not tgt_ms:
                    continue
                edge_tier = strictest_tier(
                    src_ms["access_tier"],
                    tgt_ms["access_tier"],
                    docs.get(span["document_id"], {}).get("effective_access_tier"),
                )
                edge_type = "PILOTS" if tgt_ms.get("status") == "PILOTED" else "FEEDS_INTO"
                edge = store.upsert_graph_edge(
                    source_milestone_id=src_ms["milestone_id"],
                    target_milestone_id=tgt_mid,
                    edge_type=edge_type,
                    rationale=(
                        f"{tgt_ms['title']} explicitly references foundational report "
                        f"{src_ms['report_number']} ({src_ms['title']})."
                    ),
                    citation_span_ids=[span["citation_id"]],
                    access_tier=edge_tier,
                    verification_status=ver_status,
                    verified_by=auto_verify_by,
                )
                edges_created.append(edge)

    # 2. Chronological horizon / TRL progression within shared pillar + plant_function
    buckets: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for m in milestones:
        if m.get("research_pillar") and m.get("plant_function"):
            buckets.setdefault((m["research_pillar"], m["plant_function"]), []).append(m)

    for (pillar, fn), group in buckets.items():
        if len(group) < 2:
            continue
        ordered = sorted(
            group,
            key=lambda m: (
                horizon_order.get(m.get("transformation_horizon") or "", 99),
                int(m.get("fiscal_year") or 9999),
                int(m.get("trl_level") or 0),
                m["milestone_id"],
            ),
        )
        for prev_ms, next_ms in zip(ordered, ordered[1:]):
            prev_h = horizon_order.get(prev_ms.get("transformation_horizon") or "", 99)
            next_h = horizon_order.get(next_ms.get("transformation_horizon") or "", 99)
            prev_fy = int(prev_ms.get("fiscal_year") or 0)
            next_fy = int(next_ms.get("fiscal_year") or 0)
            if next_h > prev_h:
                etype = "ENABLES_HORIZON"
            elif next_ms.get("status") == "PILOTED" and prev_ms.get("status") == "PUBLISHED":
                etype = "PILOTS"
            elif next_fy > prev_fy:
                etype = "FEEDS_INTO"
            else:
                continue

            span_ids = [
                s["citation_id"]
                for s in _milestone_candidate_spans(
                    store, next_ms, all_spans, evidence_ceiling=next_ms["access_tier"], docs=docs
                )[:2]
            ]
            edge_tier = strictest_tier(prev_ms["access_tier"], next_ms["access_tier"])
            edge = store.upsert_graph_edge(
                source_milestone_id=prev_ms["milestone_id"],
                target_milestone_id=next_ms["milestone_id"],
                edge_type=etype,
                rationale=(
                    f"Evolution thread in {pillar} / {fn}: {prev_ms['title']} "
                    f"({prev_ms.get('transformation_horizon') or 'FY' + str(prev_fy)}) "
                    f"-> {next_ms['title']} ({next_ms.get('transformation_horizon') or 'FY' + str(next_fy)})."
                ),
                citation_span_ids=span_ids,
                access_tier=edge_tier,
                verification_status=ver_status,
                verified_by=auto_verify_by,
            )
            edges_created.append(edge)

    return edges_created


def _maturity_from_milestone(milestone: Dict[str, Any]) -> str:
    trl = int(milestone.get("trl_level") or 0)
    status = (milestone.get("status") or "").upper()
    if status == "PILOTED" or trl >= 7:
        return "UTILITY_PILOTED"
    if status == "PUBLISHED" and trl >= 5:
        return "VALIDATED_METHODOLOGY"
    if status == "IN_PROGRESS" or trl >= 3:
        return "PROTOTYPE_DEVELOPMENT"
    return "CONCEPT"


def build_capability_matrix(
    db_path: Path,
    *,
    collection: Optional[Mapping[str, Any]] = None,
    auto_verify_by: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Build Industry 'Who's Doing What' Capability Matrix from taxonomy problems & milestones."""
    store = ResearchPortfolioStore(db_path)
    taxonomy = store.get_active_taxonomy()
    problems = (taxonomy or {}).get("capability_problems") or []
    milestones = store.list_milestones()
    docs, all_spans, _sup = _load_collection_spans_and_docs(db_path, collection=collection)

    ver_status = "ENGINEER_VERIFIED" if auto_verify_by else "DRAFT_AI_PROPOSED"
    entries: List[Dict[str, Any]] = []

    for prob in problems:
        prob_id = str(prob.get("id") or "").strip()
        prob_label = str(prob.get("label") or prob_id).strip()
        keywords = [str(k).lower() for k in (prob.get("keywords") or []) if str(k).strip()]
        p_fn = prob.get("plant_function")
        p_pillar = prob.get("research_pillar")

        matched_any = False
        for ms in milestones:
            # Match by keyword hit in title, public_summary, or permitted citation spans
            ms_spans = _milestone_candidate_spans(
                store, ms, all_spans, evidence_ceiling=ms["access_tier"], docs=docs
            )
            haystack = " ".join([
                ms.get("title") or "",
                ms.get("public_summary") or "",
                *[s.get("excerpt_text") or "" for s in ms_spans[:6]],
            ]).lower()

            hit_keywords = [kw for kw in keywords if kw in haystack]
            if not hit_keywords:
                continue
            matched_any = True

            # Find spans that specifically mention the problem keywords
            matched_span_ids = [
                s["citation_id"]
                for s in ms_spans
                if any(kw in (s.get("excerpt_text") or "").lower() for kw in keywords)
            ][:4]
            if not matched_span_ids and ms_spans:
                matched_span_ids = [ms_spans[0]["citation_id"]]

            open_gaps: List[str] = []
            if not ms.get("utility_partners"):
                open_gaps.append("No utility pilot partner documented yet")
            if (ms.get("trl_level") or 0) < 7:
                open_gaps.append(
                    f"Currently TRL {ms.get('trl_level') or 'unassigned'}; field plant demonstration needed to reach TRL 7+"
                )

            entry = store.upsert_capability_entry(
                entry_id=f"cap_{prob_id}_{ms['milestone_id']}",
                plant_problem=prob_label,
                plant_function=ms.get("plant_function") or p_fn,
                research_pillar=ms.get("research_pillar") or p_pillar,
                milestone_id=ms["milestone_id"],
                pilot_sites=ms.get("utility_partners") or [],
                maturity_stage=_maturity_from_milestone(ms),
                trl_level=ms.get("trl_level"),
                open_gaps=open_gaps,
                citation_span_ids=matched_span_ids,
                access_tier=ms["access_tier"],
                verification_status=ver_status,
                verified_by=auto_verify_by,
            )
            entries.append(entry)

        if not matched_any:
            # Explicitly surface uncovered capability problems as an Open Research Gap!
            entry = store.upsert_capability_entry(
                entry_id=f"cap_{prob_id}_gap",
                plant_problem=prob_label,
                plant_function=p_fn,
                research_pillar=p_pillar,
                milestone_id=None,
                pilot_sites=[],
                maturity_stage="RESEARCH_GAP",
                trl_level=None,
                open_gaps=[
                    f"Pathway Gap: No published milestone currently addresses '{prob_label}'"
                ],
                citation_span_ids=[],
                access_tier="PUBLIC_RELEASED",
                verification_status=ver_status,
                verified_by=auto_verify_by,
            )
            entries.append(entry)

    return entries
