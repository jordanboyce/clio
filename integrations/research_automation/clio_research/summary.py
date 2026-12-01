"""The account of a run: read from the ledger, written whole, never kinder than the facts."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Sequence

from clio_research import ledger as L
from clio_research import markdown as md
from clio_research.artifacts import write_atomic, write_json_atomic
from clio_research.context import Context

SUMMARY_SCHEMA_VERSION = 4

SUCCEEDED = "succeeded"
NO_CHANGE = "no_change"
INCOMPLETE = "incomplete"
NEEDS_RECONCILIATION = "needs_reconciliation"
FAILED = "failed"

EXIT_CODES = {SUCCEEDED: 0, NO_CHANGE: 0, FAILED: 1, INCOMPLETE: 3, NEEDS_RECONCILIATION: 4}
_PROVEN = (L.VERIFIED, L.CURRENT)

LIMITATIONS = [
    "A verified source is one whose extracted text was read back and found by a keyword search "
    "limited to that document. It is not a check that answers drawn from it are correct.",
    "absent_after_index means the job completed without a failure and no document is listed. "
    "Clio's app API does not say whether the file held nothing to search or is held for review.",
]


def not_reported(stages: list[dict[str, Any]], expected: Sequence[str]) -> list[str]:
    """Stages that left no outcome at all: never run, or cut off from outside before they could say."""
    reported = {stage["stage"] for stage in stages}
    return [name for name in expected if name not in reported]


def run_status(sources: list[dict[str, Any]], stages: list[dict[str, Any]], expected: Sequence[str] = ()) -> str:
    by_id = {s["source_id"]: s for s in sources}
    states = [s["state"] for s in sources]
    if any(state in L.NEEDS_A_PERSON for state in states):
        return NEEDS_RECONCILIATION
    if any(stage["status"] == "failed" for stage in stages):
        return FAILED
    if any(stage["status"] == "cancelled" for stage in stages):
        return INCOMPLETE      # stopped by hand part-way: whatever was proven, the run did not finish

    def proven(source: dict[str, Any]) -> bool:
        if source["state"] == L.DUPLICATE_OF:   # as good as the source that carries its bytes
            return by_id.get(source["detail"].get("primary"), {}).get("state") in _PROVEN
        return source["state"] in _PROVEN

    if not sources or not all(proven(s) for s in sources):
        return INCOMPLETE
    # Every source is proven, but a later stage ended early: an operator's retrieval
    # check went unmet, or a briefing was rejected or could not be finished.
    if any(stage["status"] == "stopped" for stage in stages):
        return INCOMPLETE
    # Or a stage never reported: a run with a missing stage is not a finished run.
    if not_reported(stages, expected):
        return INCOMPLETE
    drafted = (_stage_detail(stages, "draft_briefing", "briefing") or {}).get("status") == "complete"
    return SUCCEEDED if L.VERIFIED in states or drafted else NO_CHANGE


def _stage_detail(stages: list[dict[str, Any]], stage_name: str, key: str) -> Any:
    for stage in stages:
        if stage["stage"] == stage_name:
            return stage["detail"].get(key)
    return None


def missing_from_input(ctx: Context, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sources whose files are no longer in the folder: ones proven earlier, and
    ones an upload was left unfinished for. Their documents stay in Clio: nothing
    is ever deleted for them."""
    present = {s["source_id"] for s in sources}
    proven = {r["source_id"]: r for r in ctx.ledger.source_records() if r["current_sha256"]}
    gone = []
    for source_id in ctx.ledger.known_source_ids():
        if source_id in present:
            continue
        unfinished = ctx.ledger.open_row(source_id)
        record = proven.get(source_id)
        if record is None and unfinished is None:
            continue
        gone.append({
            "source_id": source_id,
            "upload_name": (record or unfinished)["upload_name"],
            "document_id": record["current_document_id"] if record else None,
            "unfinished": None if unfinished is None else {
                "state": unfinished["state"], "job_id": unfinished["job_id"], "run_id": unfinished["run_id"]},
        })
    return gone


def build(ctx: Context, status: str, expected: Sequence[str] = ()) -> dict[str, Any]:
    run = ctx.ledger.get_run(ctx.run_id)
    sources = ctx.ledger.sources(ctx.run_id)
    stages = ctx.ledger.stages(ctx.run_id)
    return {
        "missing_from_input": missing_from_input(ctx, sources) if run["snapshot_id"] else [],
        # Where the retrieval report and the briefing draft are, and how each ended.
        # Their contents are in their own files, never here.
        "retrieval": _stage_detail(stages, "verify_retrieval", "retrieval"),
        "briefing": _stage_detail(stages, "draft_briefing", "briefing"),
        "stages_not_reported": not_reported(stages, expected),
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "run_id": ctx.run_id,
        "status": status,
        "collection_id": run["collection_id"],
        "clio_host": ctx.config.clio_host,
        "snapshot_id": run["snapshot_id"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "counts": dict(Counter(s["state"] for s in sources)),
        "stages": stages,
        "sources": [
            {"source_id": s["source_id"], "upload_name": s["upload_name"], "size": s["size"],
             "content_sha256": s["content_sha256"], "state": s["state"], "job_id": s["job_id"],
             "document_id": s["document_id"], "detail": s["detail"]}
            for s in sources
        ],
        "limitations": LIMITATIONS,
    }


def _markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Research automation run",
        "",
        f"- Run: `{summary['run_id']}`",
        f"- Status: **{summary['status']}**",
        f"- Collection: `{summary['collection_id']}` on {summary['clio_host']}",
        f"- Started {summary['started_at']}, finished {summary['finished_at']}",
        "",
        "## Stages",
        "",
    ]
    lines += [f"- {stage['stage']}: {stage['status']}" for stage in summary["stages"]] or ["- none ran"]
    lines += [f"- {name}: did not report" for name in summary["stages_not_reported"]]
    lines += ["", "## Sources", "", "| Source | State | Job | Document |", "| --- | --- | --- | --- |"]
    for source in summary["sources"]:
        lines.append(f"| {md.code(source['source_id'])} | {source['state']} | {source['job_id'] or ''} "
                     f"| {source['document_id'] or ''} |")
    for title, entry in (("Retrieval checks", summary["retrieval"]), ("Briefing draft", summary["briefing"])):
        if entry:
            said = entry.get("status", "")
            if entry.get("reason"):
                said += f" ({md.text(entry['reason'])})"
            lines += ["", f"## {title}", "", f"- {said}"]
            if entry.get("path"):
                lines.append(f"- {md.code(entry['path'])}")
    if summary["missing_from_input"]:
        lines += ["", "## No longer in the folder", "",
                  "Their documents are still in Clio. Nothing was deleted.", ""]
        for m in summary["missing_from_input"]:
            left = m.get("unfinished")
            lines.append(f"- {md.code(m['source_id'])} (document {m['document_id'] or 'none proven'})"
                         + (f"; an upload was left {left['state']}"
                            + (f", job {left['job_id']}" if left["job_id"] else "") if left else ""))
    lines += ["", "## Limits of this report", ""] + [f"- {text}" for text in summary["limitations"]]
    return "\n".join(lines) + "\n"


def write(ctx: Context, status: str, expected: Sequence[str] = ()) -> Path:
    summary = build(ctx, status, expected)
    run_dir = ctx.config.artifacts_dir / "runs" / ctx.run_id
    write_atomic(run_dir / "summary.md", _markdown(summary).encode("utf-8"))
    return write_json_atomic(run_dir / "summary.json", summary)
