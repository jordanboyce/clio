"""The retrieval report: what was proven findable, and the operator's own checks.

This file and the briefing are kept apart on purpose. Everything here was
produced by searching and comparing ids. None of it is the model's, and none of
it says an answer is right: a check that finds its source shows the source can
be found by that query, no more.

The report holds ids, ranks and scores. It does not hold passages.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from clio_research import ledger as L
from clio_research import scope
from clio_research.artifacts import write_json_atomic
from clio_research.client import ScopeTooLarge
from clio_research.context import Context, StageError

log = logging.getLogger("clio_research")

REPORT_SCHEMA_VERSION = 1
REPORT_NAME = "retrieval.json"

LIMITATIONS = [
    "A source listed as verified or current had its extracted text read back and found by a keyword "
    "search limited to that one document. That is a check that it can be retrieved, not that it is right.",
    "A check whose expectation is met shows that the query returns a passage from the named source "
    "among its top results, within the run's proven documents. It says nothing about any answer.",
    "Passages are not kept in this report: only document ids, ranks and scores.",
]


def _run_check(ctx: Context, check: Any, approved: scope.Approved) -> dict[str, Any]:
    try:
        found = ctx.client.search(ctx.config.collection_id, check.query, document_ids=approved.document_ids,
                                  mode=check.mode, top_k=check.top_k)
    except ScopeTooLarge as error:
        raise StageError(f"more documents are proven than one search may name ({error}); "
                         "the retrieval checks cannot be limited to them", {"check": check.id}) from None
    by_document = approved.by_document
    results = []
    for passage in found.get("results") or []:
        document_id = passage.get("document_id")
        if document_id not in by_document:
            raise StageError("a search limited to the run's documents returned a passage from another; "
                             "no retrieval result can be trusted", {"check": check.id})
        results.append({"rank": passage.get("rank"), "document_id": document_id,
                        "source_ids": by_document[document_id], "page_number": passage.get("page_number"),
                        "similarity_score": passage.get("similarity_score")})
    if check.expect_source is None:
        status = "results" if results else "no_results"
    elif any(check.expect_source in r["source_ids"] for r in results):
        status = "expectation_met"
    else:
        status = "expectation_not_met"
    return {"id": check.id, "query": check.query, "mode": check.mode, "top_k": check.top_k,
            "expect_source": check.expect_source, "status": status, "results": results}


def write_report(ctx: Context) -> dict[str, Any]:
    """Run the operator's checks when they are due, and write this run's report.

    Checks are due when every source is proven and no earlier report already
    met them for exactly these sources and checks. So a run in which nothing
    changed makes no search at all. Returns what the summary keeps.
    """
    ledger, run_id = ctx.ledger, ctx.run_id
    rows = ledger.sources(run_id)
    path = ctx.config.artifacts_dir / "runs" / run_id / REPORT_NAME
    approved = scope.approved(ctx)
    checks = ctx.config.checks
    regenerate = bool(ledger.get_run(run_id)["options"].get("regenerate"))

    results: list[dict[str, Any]] = []
    fingerprint = None
    if not checks:
        section: dict[str, Any] = {"status": "none"}
    elif approved is None:
        section = {"status": "skipped", "reason": "sources_not_all_proven"}
    else:
        fingerprint = approved.with_settings([vars(check) for check in checks])
        earlier = None if regenerate else ledger.retrieval_report(fingerprint)
        # An earlier report is pointed to only while its file is still there: searching again is free.
        if (earlier is not None and earlier["status"] == "met" and earlier["run_id"] != run_id
                and Path(earlier["path"] or "").is_file()):
            section = {"status": "reused", "from_run": earlier["run_id"], "report": earlier["path"]}
        else:
            results = [_run_check(ctx, check, approved) for check in checks]
            unmet = sum(1 for r in results if r["status"] == "expectation_not_met")
            section = {"status": "unmet" if unmet else "met", "unmet": unmet}
    section["checks"] = len(checks)

    run = ledger.get_run(run_id)
    write_json_atomic(path, {
        "schema_version": REPORT_SCHEMA_VERSION,
        "kind": "retrieval_report",
        "run_id": run_id,
        "snapshot_id": run["snapshot_id"],
        "scope_fingerprint": approved.fingerprint if approved is not None else None,
        "created_at": L.utc_now(),
        "sources": [
            {"source_id": row["source_id"], "upload_name": row["upload_name"], "state": row["state"],
             "content_sha256": row["content_sha256"], "document_id": row["document_id"],
             # How the source was proven: a hash of the probe, never the probe.
             "proof": {k: row["detail"][k] for k in ("probe_sha256", "search_mode", "rank", "results",
                                                     "verified_in_run", "primary") if k in row["detail"]}}
            for row in rows
        ],
        "checks_status": section,
        "checks": results,
        "limitations": LIMITATIONS,
    })
    if fingerprint is not None and section["status"] in ("met", "unmet"):
        ledger.save_retrieval_report(run_id, fingerprint, section["status"], str(path))
    log.info("retrieval report written; checks %s", section["status"])
    return {**section, "path": str(path)}


def checks_unmet(ctx: Context) -> bool:
    """Did this run's retrieval stage end with an operator's expectation unmet?"""
    for stage in ctx.ledger.stages(ctx.run_id):
        if stage["stage"] == "verify_retrieval":
            return (stage["detail"].get("retrieval") or {}).get("status") == "unmet"
    return False


def report_path(ctx: Context) -> Path:
    return ctx.config.artifacts_dir / "runs" / ctx.run_id / REPORT_NAME
