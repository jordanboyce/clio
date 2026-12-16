#!/usr/bin/env python
"""Gold-questions CI gate and feedback-export converter.

Two subcommands:

1. ``check-suite`` — Deterministic zero-LLM citation accuracy gate over a gold
   Q&A suite JSON (or Clio's exported ``answers.json``). Runs Clio's C4
   citation & uncited-claim checker on every case, computes pass/support rates,
   and exits 1 when accuracy drops below the configured threshold.

       python scripts/gold_gate.py check-suite tests/fixtures/gold_citation_suite.json --min-pass-rate 1.0
       python scripts/gold_gate.py check-suite path/to/answers.json --min-pass-rate 0.90

2. ``import-feedback`` — Convert ``GET /api/admin/answer-feedback/export``
   (``reported-answers.json``) into ``retrieval_bench`` / ``answer_eval``
   ``queries.json`` format, resolving filenames to corpus document IDs when
   ``--corpus`` is provided.

       python scripts/gold_gate.py import-feedback reported-answers.json --corpus corpus.json --out queries.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.answer_check import CITATION_GROUP, check_answer, uncited_claims  # noqa: E402


def load_suite_cases(path: Path) -> List[Dict[str, Any]]:
    """Load cases from either a gold-suite JSON or an exported answers.json."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Suite file must be a JSON object")

    # Clio answers.json format: {"answers": [{id, question, answer, citations: [{text, ...}]}]}
    if isinstance(raw.get("answers"), list) and "cases" not in raw:
        cases = []
        for idx, item in enumerate(raw["answers"], start=1):
            cites = item.get("citations") or []
            sources = [str(c.get("text") or "") for c in cites if isinstance(c, dict)]
            cases.append({
                "id": str(item.get("id") or f"answer-{idx}"),
                "question": str(item.get("question") or ""),
                "answer": str(item.get("answer") or ""),
                "sources": sources,
                "context": str(item.get("question") or ""),
                "expect_pass": True,
                "require_citation": True,
            })
        return cases

    if isinstance(raw.get("cases"), list):
        cases = []
        for idx, item in enumerate(raw["cases"], start=1):
            if not isinstance(item, dict) or not isinstance(item.get("answer"), str):
                raise ValueError(f"Case #{idx} must be an object with an 'answer' string")
            sources = item.get("sources") or []
            if not isinstance(sources, list):
                raise ValueError(f"Case #{idx}: 'sources' must be a list")
            text_sources = [
                (s.get("text") or s.get("text_snippet") or "") if isinstance(s, dict) else str(s)
                for s in sources
            ]
            cases.append({
                "id": str(item.get("id") or f"case-{idx}"),
                "question": str(item.get("question") or ""),
                "answer": item["answer"],
                "sources": text_sources,
                "context": str(item.get("context") or item.get("question") or ""),
                "expect_pass": bool(item.get("expect_pass", True)),
                "require_citation": bool(item.get("require_citation", True)),
            })
        return cases

    raise ValueError("Suite JSON must contain either 'cases' or 'answers'")


def evaluate_suite(cases: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Run C4 citation and uncited-claim checks across every case in the suite."""
    rows: List[Dict[str, Any]] = []
    matched_expectation = 0
    positive_total = 0
    positive_passed = 0
    false_positives = 0
    false_negatives = 0

    for case in cases:
        passages = [{"text_snippet": text} for text in case["sources"]]
        checks = check_answer(case["answer"], passages)
        uncited = uncited_claims(case["answer"], passages, case.get("context") or "")
        has_citation = bool(CITATION_GROUP.search(case["answer"]))
        missing_required_cite = bool(case.get("require_citation", True)) and not has_citation
        actual_pass = not checks and not uncited and not missing_required_cite
        expected = bool(case.get("expect_pass", True))
        ok = actual_pass == expected

        if ok:
            matched_expectation += 1
        if expected:
            positive_total += 1
            if actual_pass:
                positive_passed += 1
            else:
                false_positives += 1
        elif actual_pass:
            false_negatives += 1

        rows.append({
            "id": case["id"],
            "question": case.get("question") or "",
            "expect_pass": expected,
            "actual_pass": actual_pass,
            "ok": ok,
            "missing_citation": missing_required_cite,
            "answer_checks": checks,
            "uncited_claims": uncited,
        })

    total = len(rows)
    return {
        "total": total,
        "matched": matched_expectation,
        "pass_rate": round(matched_expectation / total, 4) if total else 1.0,
        "positive_total": positive_total,
        "positive_passed": positive_passed,
        "citation_accuracy": round(positive_passed / positive_total, 4) if positive_total else 1.0,
        "false_positives": false_positives,
        "false_negatives": false_negatives,
        "rows": rows,
    }


def convert_feedback_to_queries(
    feedback_export: Dict[str, Any],
    *,
    corpus_docs: Optional[Sequence[Dict[str, Any]]] = None,
    merge_into: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Convert ``/api/admin/answer-feedback/export`` JSON into ``queries.json`` format."""
    cases = feedback_export.get("cases") if isinstance(feedback_export, dict) else None
    if not isinstance(cases, list):
        raise ValueError("Feedback export JSON must contain a 'cases' list")

    by_filename: Dict[str, str] = {}
    by_doc_id: set[str] = set()
    for doc in corpus_docs or []:
        did = str(doc.get("id") or doc.get("document_id") or "").strip()
        fname = str(doc.get("filename") or "").strip().lower()
        if did:
            by_doc_id.add(did)
        if fname and did:
            by_filename[fname] = did

    queries: List[Dict[str, Any]] = list((merge_into or {}).get("queries") or [])
    existing_ids = {str(q.get("id")) for q in queries}
    categories = list((merge_into or {}).get("categories") or [])

    added = 0
    needs_review: List[str] = []
    for case in cases:
        if not isinstance(case, dict):
            continue
        question = str(case.get("question") or "").strip()
        if not question:
            continue
        qid = str(case.get("id") or f"reported-{len(queries) + 1}")
        if qid in existing_ids:
            continue
        existing_ids.add(qid)

        raw_kind = str(case.get("kind") or "reported").strip().lower() or "reported"
        category = f"feedback_{raw_kind}" if not raw_kind.startswith("feedback_") else raw_kind
        if category not in categories:
            categories.append(category)

        relevant: List[str] = []
        reported = case.get("reported") or {}
        for did in reported.get("cited_document_ids") or []:
            if not by_doc_id or did in by_doc_id:
                if did not in relevant:
                    relevant.append(did)
        for fname in case.get("expected_sources") or []:
            mapped = by_filename.get(str(fname).strip().lower())
            if mapped and mapped not in relevant:
                relevant.append(mapped)

        if not relevant:
            needs_review.append(qid)

        queries.append({
            "id": qid,
            "category": category,
            "query": question,
            "relevant": relevant,
            "note": case.get("note") or "",
        })
        added += 1

    return {
        "version": int((merge_into or {}).get("version") or 1),
        "categories": categories,
        "queries": queries,
        "conversion_summary": {
            "added": added,
            "needs_ground_truth": needs_review,
        },
    }


def _cmd_check_suite(args: argparse.Namespace) -> int:
    try:
        cases = load_suite_cases(args.suite)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"gold_gate: {exc}", file=sys.stderr)
        return 2

    result = evaluate_suite(cases)
    failures: List[str] = []
    if result["pass_rate"] < args.min_pass_rate:
        failures.append(
            f"suite pass_rate = {result['pass_rate']:.4f} < floor {args.min_pass_rate:.4f}"
        )
    if args.min_citation_accuracy is not None and result["citation_accuracy"] < args.min_citation_accuracy:
        failures.append(
            f"citation_accuracy = {result['citation_accuracy']:.4f} < floor {args.min_citation_accuracy:.4f}"
        )

    if args.json:
        print(json.dumps({**result, "gate_failures": failures}, indent=2, ensure_ascii=False))
    else:
        print(
            f"Gold citation suite ({args.suite}): {result['matched']}/{result['total']} matched "
            f"(pass_rate={result['pass_rate']:.3f}, citation_accuracy={result['citation_accuracy']:.3f}, "
            f"fp={result['false_positives']}, fn={result['false_negatives']})"
        )
        for row in result["rows"]:
            if not row["ok"]:
                print(
                    f"  FAIL {row['id']}: expect_pass={row['expect_pass']} actual_pass={row['actual_pass']} "
                    f"checks={len(row['answer_checks'])} uncited={len(row['uncited_claims'])}",
                    file=sys.stderr,
                )

    if failures:
        print("CI gate FAILED:\n  - " + "\n  - ".join(failures), file=sys.stderr)
        return 1
    return 0


def _cmd_import_feedback(args: argparse.Namespace) -> int:
    try:
        feedback = json.loads(args.feedback.read_text(encoding="utf-8"))
        corpus_docs = None
        if args.corpus:
            raw_corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
            corpus_docs = raw_corpus.get("documents") if isinstance(raw_corpus, dict) else raw_corpus
        merge_into = json.loads(args.merge.read_text(encoding="utf-8")) if args.merge else None
        converted = convert_feedback_to_queries(feedback, corpus_docs=corpus_docs, merge_into=merge_into)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"gold_gate: {exc}", file=sys.stderr)
        return 2

    summary = converted.pop("conversion_summary")
    text = json.dumps(converted, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(
            f"Wrote {len(converted['queries'])} queries ({summary['added']} added, "
            f"{len(summary['needs_ground_truth'])} needing ground-truth labels) to {args.out}",
            file=sys.stderr,
        )
    else:
        print(text)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check-suite", help="Run deterministic C4 citation check gate on a gold suite or answers.json")
    p_check.add_argument("suite", type=Path, help="Path to gold suite JSON or answers.json")
    p_check.add_argument("--min-pass-rate", type=float, default=1.0, help="Fail (exit 1) below this overall pass rate (default 1.0)")
    p_check.add_argument("--min-citation-accuracy", type=float, default=None, help="Fail (exit 1) below this positive-case citation accuracy")
    p_check.add_argument("--json", action="store_true", help="Output JSON report")
    p_check.set_defaults(func=_cmd_check_suite)

    p_import = sub.add_parser("import-feedback", help="Convert answer-feedback export into retrieval_bench queries.json")
    p_import.add_argument("feedback", type=Path, help="Path to reported-answers.json from /api/admin/answer-feedback/export")
    p_import.add_argument("--corpus", type=Path, default=None, help="Optional corpus.json to map filenames to document IDs")
    p_import.add_argument("--merge", type=Path, default=None, help="Optional existing queries.json to append into")
    p_import.add_argument("--out", type=Path, default=None, help="Write queries.json here (default: stdout)")
    p_import.set_defaults(func=_cmd_import_feedback)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
