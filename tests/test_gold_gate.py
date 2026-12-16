"""Tests for the gold-questions CI gate (retrieval_bench, answer_eval, and gold_gate)."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import answer_eval  # noqa: E402
import gold_gate  # noqa: E402
import retrieval_bench  # noqa: E402


def test_gold_citation_suite_fixture_passes():
    fixture = ROOT / "tests" / "fixtures" / "gold_citation_suite.json"
    exit_code = gold_gate.main(["check-suite", str(fixture), "--min-pass-rate", "1.0"])
    assert exit_code == 0


def test_gold_gate_fails_on_answers_json_citation_drop(tmp_path):
    answers_json = tmp_path / "answers.json"
    answers_json.write_text(json.dumps({
        "label": "Written in advance",
        "model": None,
        "threshold": None,
        "answers": [
            {
                "id": "a1",
                "question": "What was the workload drop?",
                "answer": "Workload dropped by 42% [Source 1].",
                "citations": [{"n": 1, "id": "c1", "text": "Workload dropped by 42%."}],
            },
            {
                "id": "a2",
                "question": "What was the cost?",
                "answer": "The project cost $9.5 million [Source 1].",
                "citations": [{"n": 1, "id": "c2", "text": "The project cost $2.1 million."}],
            },
        ],
    }), encoding="utf-8")

    # 50% accuracy fails a 0.90 floor with exit code 1
    assert gold_gate.main(["check-suite", str(answers_json), "--min-pass-rate", "0.90"]) == 1
    # Passes a 0.50 floor
    assert gold_gate.main(["check-suite", str(answers_json), "--min-pass-rate", "0.50"]) == 0


def test_import_feedback_converts_to_queries_json(tmp_path):
    feedback = {
        "cases": [
            {
                "id": "reported-7",
                "kind": "wrong_answer",
                "question": "What is the alarm threshold in the Main Control Room?",
                "expected_sources": ["mcr_guide.pdf"],
                "reported": {"cited": ["mcr_guide.pdf"], "cited_document_ids": ["doc-mcr"]},
                "note": "Check p.3",
            },
            {
                "id": "reported-8",
                "kind": "wrong_citation",
                "question": "Which utility hosted the turbine pilot?",
                "expected_sources": [],
                "reported": {"cited": ["wrong.pdf"], "cited_document_ids": []},
            },
        ]
    }
    corpus = {"documents": [{"id": "doc-mcr", "filename": "mcr_guide.pdf"}]}
    converted = gold_gate.convert_feedback_to_queries(feedback, corpus_docs=corpus["documents"])
    assert len(converted["queries"]) == 2
    q0 = converted["queries"][0]
    assert q0["id"] == "reported-7"
    assert q0["relevant"] == ["doc-mcr"]
    assert converted["conversion_summary"]["added"] == 2
    assert converted["conversion_summary"]["needs_ground_truth"] == ["reported-8"]


def test_retrieval_bench_evaluate_gate():
    c = retrieval_bench.ConfigResult(
        name="reranker-3x",
        settings={"enable_reranker": True},
        categories=["answerable", "revision"],
        outcomes=[
            retrieval_bench.QueryOutcome(
                query_id="q1", category="answerable", units=1, hit_ranks=[1],
                latency_ms=10.0, reranked=True, top1_score=0.9,
            ),
            retrieval_bench.QueryOutcome(
                query_id="q2", category="revision", units=1, hit_ranks=[2],
                latency_ms=12.0, reranked=True, top1_score=0.8,
                stale_rank=None, has_stale=True,
            ),
        ],
    )
    report = retrieval_bench.BenchmarkReport(
        environment={}, sequential=[c], concurrent=[], total_seconds=1.0
    )

    # Passes realistic floors
    assert retrieval_bench.evaluate_gate(
        report, min_recall5=0.90, min_recall10=0.90, min_mrr=0.70, min_revision_safety=0.90
    ) == []

    # Fails when MRR (0.75) < 0.85
    fails = retrieval_bench.evaluate_gate(report, min_mrr=0.85)
    assert len(fails) == 1
    assert "mrr" in fails[0]

    # Fails when dropping > max_drop vs baseline
    baseline = {"sequential": [{"name": "reranker-3x", "mrr": 0.90, "recall@10": 1.0}]}
    reg_fails = retrieval_bench.evaluate_gate(report, baseline=baseline, max_drop=0.05)
    assert len(reg_fails) == 1
    assert "dropped" in reg_fails[0]


def test_answer_eval_evaluate_gate():
    summary = {
        "questions": 40,
        "errors": 0,
        "citation_precision": 0.92,
        "supported_sentence_rate": 0.95,
        "answered_when_answerable": 0.95,
        "declined_when_unanswerable": 0.90,
    }
    assert answer_eval.evaluate_gate(
        summary, min_citation_precision=0.90, min_supported_rate=0.90, max_errors=0
    ) == []

    # Fails if citation precision drops below 0.90
    low = {**summary, "citation_precision": 0.84}
    fails = answer_eval.evaluate_gate(low, min_citation_precision=0.90)
    assert len(fails) == 1
    assert "citation_precision" in fails[0]

    # Fails if citation precision regresses vs baseline by > 0.02
    reg_fails = answer_eval.evaluate_gate(
        {**summary, "citation_precision": 0.88},
        baseline={"summary": summary},
        max_drop=0.02,
    )
    assert len(reg_fails) == 1
    assert "dropped" in reg_fails[0]
