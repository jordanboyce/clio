"""Draft a cited briefing from the run's proven documents, and from nothing else.

The answers come from the deployment's own model through Clio's ask route. This
module's part is everything around them:

* **Scope.** Every question names the run's proven documents and only those. An
  empty scope is never sent, and a scope too large for one request fails
  instead of being trimmed.
* **Citations.** Each ``[Source N]`` must be a source Clio returned, and every
  returned source must be one of the proven documents. One that is not means
  the answer drew on something outside the approved set: the briefing is
  rejected, and what was received is kept as a file plainly marked incomplete.
* **Spend.** A question is counted before it is put, because a call whose
  answer is lost may still have been paid for. Attempts for a question and
  calls in a run are both capped. An answer that arrived is saved at once and
  never asked for again by the same generation.
* **Separation.** In the files written here the model's words, the passages
  Clio quoted, and what this code checked by comparing ids are three different
  fields. Nothing checked here says an answer is right.

A briefing is a draft for a person to review. It is never sent anywhere and
never added to the collection it describes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from clio_research import ledger as L
from clio_research import markdown as md
from clio_research import retrieval, scope
from clio_research.artifacts import write_atomic, write_json_atomic
from clio_research.client import ApiError, NotSent, ResponseLost, ScopeTooLarge
from clio_research.config import Question
from clio_research.context import Context, StageError
from clio_research.listing import ListingChanged, list_all

log = logging.getLogger("clio_research")

BRIEFING_SCHEMA_VERSION = 1
# The forms Clio's own answer check reads as citations (services/answer_check.py):
# [Source 1], [source 1], [Source 1, Source 2], [Source 3: file.pdf, page 4].
_CITATION_GROUP = re.compile(r"\[Source\s+\d+(?:\s*[,;:](?:\s*Source)?[^\]]*)?\]", re.IGNORECASE)
_SOURCE_NUMBER = re.compile(r"Source\s+(\d+)", re.IGNORECASE)
_NO_SUCH_SOURCE = 10 ** 9      # stands for a number too long to be one

ANSWERED = "answered"
NO_CITATIONS = "no_citations"
CITATION_MISSING = "citation_missing"
CITATION_OUT_OF_SCOPE = "citation_out_of_scope"
SOURCES_MALFORMED = "sources_malformed"
EMPTY_ANSWER = "empty_answer"
_REJECTING = (CITATION_OUT_OF_SCOPE, SOURCES_MALFORMED, EMPTY_ANSWER, CITATION_MISSING)

LIMITATIONS = [
    "This is a draft written by a language model. It has not been reviewed by a person.",
    "What was checked by machine: every [Source N] marker matches a source Clio returned, and every "
    "returned source is one of the documents this run proved searchable. Whether a cited passage "
    "supports the sentence it is attached to was not checked, and cannot be by this tool.",
    "An answer with no citations is shown as it came. It may be saying that the documents do not "
    "establish the point, which is a finding. Read it before relying on it.",
    "Citations are recognised in the forms Clio's own check reads: [Source N], a group such as "
    "[Source 1, Source 2], and [Source 3: file, page 4]. A citation written any other way is not seen.",
]
_CACHE_NOTE = ("At least one answer was served from Clio's answer cache: it was written earlier, for the same or a "
               "closely similar question. A cached answer does not carry Clio's flag for wording aimed at an AI.")
_INSTRUCTION_NOTE = ("A passage returned for at least one question contains wording aimed at an AI. It was "
                     "treated as quoted text. Read that answer with particular care.")


class _Stop(Exception):
    """No more questions are put; what was received is kept as an incomplete draft."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _NoModel(Exception):
    """The deployment has no model of its own: this is a retrieval-only run."""


def new_generation_id() -> str:
    return f"g-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"


# ── asking ───────────────────────────────────────────────────────────────────


def _ask(ctx: Context, generation_id: str, question: Question, approved: scope.Approved,
         use_cache: bool) -> dict[str, Any]:
    """Put one question, within the bounds on attempts and calls. Returns what Clio answered."""
    settings = ctx.config.briefing
    try:
        ctx.client.scoped(approved.document_ids)      # before an attempt is counted: nothing is sent for this
    except ScopeTooLarge:
        raise _Stop("scope_too_large") from None
    while True:
        if ctx.ledger.attempts(generation_id).get(question.id, 0) >= settings.max_attempts_per_question:
            raise _Stop("attempts_exhausted")
        if ctx.ledger.ask_calls_in_run(ctx.run_id) >= settings.max_ask_calls_per_run:
            raise _Stop("ask_calls_cap_reached")
        attempt = ctx.ledger.note_attempt(generation_id, question.id)    # on disk before the call is made
        try:
            answer = ctx.client.ask(
                ctx.config.collection_id, question.text, document_ids=approved.document_ids,
                depth=settings.depth, top_k=settings.top_k, use_cache=use_cache, read_timeout=settings.ask_timeout,
            )
        except ScopeTooLarge:
            raise _Stop("scope_too_large") from None
        except ApiError as error:
            if error.status == 503 and error.code == "model_not_configured":
                raise _NoModel() from None
            if error.status in (401, 403, 404):
                raise StageError(str(error), error.as_detail()) from None
            if error.status == 429:
                # A spent daily budget, or a rate limit that outlasted the client's bounded waits.
                raise _Stop(error.code) from None
            if error.status >= 500:
                log.warning("question %s: Clio answered %s %s (attempt %s)", question.id, error.status,
                            error.code, attempt)
                continue          # the model may have run; the attempt is spent either way
            raise _Stop(f"refused_{error.code}") from None
        except NotSent:
            raise _Stop("clio_unreachable") from None
        except ResponseLost:
            log.warning("question %s: the answer was lost on the way back (attempt %s)", question.id, attempt)
            continue              # it may have been generated and paid for; bounded by the attempts above
        return {**answer, "attempts": attempt}


def _number(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _string(value: Any) -> Optional[str]:
    return value if isinstance(value, str) else None


def _kept(answer: dict[str, Any]) -> dict[str, Any]:
    """The fields of Clio's answer that are saved, each in the type the API gives it.

    Unknown fields are let go, and a field of another type is kept as nothing:
    what is saved here is later compared, counted and written into a draft.
    """
    usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
    sources = answer.get("sources") if isinstance(answer.get("sources"), list) else []
    return {
        "answer": str(answer.get("answer") or ""),
        "sources": [
            {"n": _number(s.get("n")), "document_id": _string(s.get("document_id")),
             "filename": _string(s.get("filename")), "page_number": _number(s.get("page_number")),
             "excerpt": str(s.get("excerpt") or ""), "sensitivity": _string(s.get("sensitivity")),
             "instruction_text": s.get("instruction_text")}
            for s in sources if isinstance(s, dict)
        ],
        "model": _string(answer.get("model")), "cached": bool(answer.get("cached")),
        "depth": _string(answer.get("depth")), "corpus_version": _string(answer.get("corpus_version")),
        "usage": {"input_tokens": _number(usage.get("input_tokens")) or 0,
                  "output_tokens": _number(usage.get("output_tokens")) or 0},
        "attempts": answer.get("attempts"),
    }


# ── checking ─────────────────────────────────────────────────────────────────


def _markers(answer: str) -> list[int]:
    """Every source number the answer cites, in any form Clio's own check counts."""
    found: set[int] = set()
    for group in _CITATION_GROUP.findall(answer):
        for digits in _SOURCE_NUMBER.findall(group):
            found.add(int(digits) if len(digits) <= 6 else _NO_SUCH_SOURCE)
    return sorted(found)


def check_citations(saved: dict[str, Any], approved: scope.Approved) -> dict[str, Any]:
    """Compare ids, and nothing more: markers against returned sources, returned sources against the scope."""
    by_document = approved.by_document
    returned = saved["sources"]
    numbers = [s["n"] for s in returned]
    # Every returned source is looked at, so two under one number cannot hide one another.
    outside = [s["n"] for s in returned if s["document_id"] is None or s["document_id"] not in by_document]
    sources = {s["n"]: s for s in returned if s["n"] is not None}
    markers = _markers(saved["answer"])
    missing = [n for n in markers if n not in sources]
    if outside:
        status = CITATION_OUT_OF_SCOPE
    elif None in numbers or len(set(numbers)) != len(numbers):
        status = SOURCES_MALFORMED
    elif not saved["answer"].strip():
        status = EMPTY_ANSWER
    elif missing:
        status = CITATION_MISSING
    else:
        status = ANSWERED if markers else NO_CITATIONS
    return {
        "status": status,
        "markers": markers,
        "citations": [
            {"n": n, "document_id": sources[n]["document_id"], "source_ids": by_document[sources[n]["document_id"]],
             "page_number": sources[n]["page_number"], "in_scope": True}
            for n in markers if n in sources and sources[n]["document_id"] in by_document
        ],
        "markers_without_a_source": missing,
        "returned_sources_outside_scope": outside,
        "returned_but_not_cited": sorted(n for n in sources if n not in markers),
        "sources_returned": len(returned),
        "instruction_text_flagged": any(s.get("instruction_text") for s in saved["sources"]),
        "attempts": saved.get("attempts"),
        "cached": saved["cached"],
        "usage": saved["usage"],
        "corpus_version": saved.get("corpus_version"),
    }


# ── the document ─────────────────────────────────────────────────────────────


def _document(ctx: Context, generation_id: str, approved: scope.Approved, fingerprint: str, regenerated: bool,
              answered: list[tuple[Question, dict[str, Any], dict[str, Any]]], *, complete: bool,
              reason: Optional[str] = None) -> dict[str, Any]:
    settings = ctx.config.briefing
    run = ctx.ledger.get_run(ctx.run_id)
    flagged = any(checked["instruction_text_flagged"] for _, _, checked in answered)
    return {
        "schema_version": BRIEFING_SCHEMA_VERSION,
        "kind": "briefing",
        "draft": True,
        "status": "complete" if complete else "incomplete",
        "incomplete_because": None if complete else reason,
        "title": settings.title,
        "generation_id": generation_id,
        "run_id": ctx.run_id,
        "snapshot_id": run["snapshot_id"],
        "scope_fingerprint": fingerprint,
        "created_at": L.utc_now(),
        "collection_id": ctx.config.collection_id,
        "clio_host": ctx.config.clio_host,
        "settings": {"depth": settings.depth, "top_k": settings.top_k, "use_cache": not regenerated,
                     "regenerated": regenerated},
        "scope": list(approved.entries),
        "questions_asked": len(answered),
        "questions_configured": len(settings.questions),
        "questions": [
            {"id": question.id, "question": question.text,
             # Written by the model.
             "model_output": {"answer": saved["answer"], "model": saved["model"], "cached": saved["cached"]},
             # Quoted by Clio from the documents.
             "returned_sources": saved["sources"],
             # Worked out here by comparing ids.
             "checked": checked}
            for question, saved, checked in answered
        ],
        "usage_total": {
            "ask_calls": sum(ctx.ledger.attempts(generation_id).values()),
            "input_tokens": sum(saved["usage"]["input_tokens"] for _, saved, _ in answered),
            "output_tokens": sum(saved["usage"]["output_tokens"] for _, saved, _ in answered),
        },
        "limitations": (LIMITATIONS + ([_INSTRUCTION_NOTE] if flagged else [])
                        + ([_CACHE_NOTE] if any(saved["cached"] for _, saved, _ in answered) else [])),
    }


def _markdown(document: dict[str, Any]) -> str:
    complete = document["status"] == "complete"
    heading = f"# DRAFT: {document['title']}" if complete else f"# INCOMPLETE DRAFT: {document['title']}"
    ended = [item["checked"]["status"] for item in document["questions"]]
    refused = sum(1 for status in ended if status in _REJECTING)
    lines = [heading, ""]
    if complete:
        lines += ["**A draft written by a language model. It has not been reviewed by a person.**", ""]
    else:
        lines += [f"**Not a briefing. It was stopped: {md.text(document['incomplete_because'])}. "
                  "Kept for diagnosis only. Do not circulate.**", ""]
    lines += [
        f"- Generation `{document['generation_id']}`, run `{document['run_id']}`, {document['created_at']}",
        f"- Collection `{document['collection_id']}` on {document['clio_host']}",
        f"- Drawn from {len(document['scope'])} proven source(s), listed at the end",
        f"- Questions put: {document['questions_asked']} of {document['questions_configured']} "
        f"(with citations: {ended.count(ANSWERED)}, without: {ended.count(NO_CITATIONS)}"
        + (f", rejected: {refused}" if refused else "") + ")",
        "",
    ]
    for item in document["questions"]:
        checked = item["checked"]
        output = item["model_output"]
        lines += [f"## {item['question']}", "",
                  f"*Model's answer* ({md.code(output.get('model') or 'model not named')}"
                  + (", served from Clio's answer cache" if output.get("cached") else "") + "):", ""]
        # Shown as plain text: nothing the model wrote is markup here. briefing.json has it exactly.
        lines += [f"> {md.text(line)}" if line else ">" for line in output["answer"].splitlines() or [""]]
        if checked["status"] == NO_CITATIONS:
            lines += ["", f"*Checked by machine:* no citations. Clio returned {checked.get('sources_returned', 0)} "
                          "source(s) and the answer points at none of them. It may be saying that the documents "
                          "do not establish the point, or it may not be an answer at all."]
        else:
            lines += ["", f"*Checked by machine:* {checked['status']}."]
        if checked["citations"]:
            lines += ["", "| Marker | Source | Page | Document |", "| --- | --- | --- | --- |"]
            lines += [f"| [Source {c['n']}] | {', '.join(md.code(s) for s in c['source_ids'])} | "
                      f"{c['page_number'] or ''} | {md.code(c['document_id'])} |" for c in checked["citations"]]
        if checked["markers_without_a_source"]:
            lines += ["", f"Markers with no source behind them: {checked['markers_without_a_source']}."]
        if checked["returned_sources_outside_scope"]:
            lines += ["", f"Returned sources outside the approved documents: "
                          f"{checked['returned_sources_outside_scope']}."]
        if checked["instruction_text_flagged"]:
            lines += ["", "A passage returned for this question contains wording aimed at an AI."]
        lines.append("")
    lines += ["## Sources this draft was limited to", ""]
    lines += [f"- {md.code(entry['source_id'])} (document {md.code(entry['document_id'])})"
              for entry in document["scope"]]
    lines += ["", "## What was and was not checked", ""] + [f"- {text}" for text in document["limitations"]]
    return "\n".join(lines) + "\n"


def _publish(work_dir: Path, final_dir: Path, document: dict[str, Any]) -> Path:
    """Put a complete briefing where finished briefings live, all at once.

    Both files are written into a folder beside the destination and the folder
    is renamed into place, so the completed path either holds a whole briefing
    or does not exist.
    """
    staging = final_dir.with_name(f".{final_dir.name}.incoming")
    shutil.rmtree(staging, ignore_errors=True)
    try:
        write_json_atomic(staging / "briefing.json", document)
        write_atomic(staging / "briefing.md", _markdown(document).encode("utf-8"))
        if final_dir.exists():
            shutil.rmtree(final_dir)
        os.replace(staging, final_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return final_dir / "briefing.json"


def paths_of_a_run(run_dir: Path, question_ids: list[str]) -> list[Path]:
    """Every file this stage may write for one run, with a generation id of the usual length."""
    generation_id = new_generation_id()
    work_dir = run_dir / "diagnostic" / generation_id
    staging = (run_dir / "briefing" / generation_id).with_name(f".{generation_id}.incoming")
    return ([work_dir / "answers" / f"{question_id}.json" for question_id in question_ids]
            + [work_dir / "INCOMPLETE-briefing.json", staging / "briefing.json"])


def _keep_incomplete(work_dir: Path, document: dict[str, Any]) -> None:
    write_json_atomic(work_dir / "INCOMPLETE-briefing.json", document)
    write_atomic(work_dir / "INCOMPLETE-briefing.md", _markdown(document).encode("utf-8"))


# ── the stage ────────────────────────────────────────────────────────────────


def _scope_still_holds(ctx: Context, approved: scope.Approved) -> Optional[str]:
    """Each proven document must still be listed, alone, under its name. Returns why not, or None."""
    try:
        listed = list_all(ctx.client, ctx.config.collection_id)
    except ListingChanged:
        return "listing_kept_changing"
    for entry in approved.entries:
        if listed.get(entry["upload_name"], []) != [entry["document_id"]]:
            return "scope_changed"
    return None


def draft_briefing(ctx: Context) -> tuple[str, dict[str, Any]]:
    settings = ctx.config.briefing
    ledger, run_id = ctx.ledger, ctx.run_id

    def outcome(stage_status: str, **briefing: Any) -> tuple[str, dict[str, Any]]:
        log.info("briefing: %s%s", briefing.get("status"), f" ({briefing['reason']})" if briefing.get("reason") else "")
        return stage_status, {"briefing": briefing}

    if not settings.enabled:
        return outcome("skipped", status="disabled")
    approved = scope.approved(ctx)
    if approved is None:
        return outcome("skipped", status="skipped", reason="sources_not_all_proven")
    if retrieval.checks_unmet(ctx):
        return outcome("skipped", status="skipped", reason="retrieval_checks_unmet")

    regenerate = bool(ledger.get_run(run_id)["options"].get("regenerate"))
    fingerprint = approved.with_settings({
        "questions": [[q.id, q.text] for q in settings.questions], "depth": settings.depth, "top_k": settings.top_k})
    generation = ledger.generation_of_run(run_id, fingerprint)
    if generation is None and not regenerate:
        # Not this run's first thought: has this exact scope and question set been settled before?
        earlier = ledger.last_settled_generation(fingerprint)
        if earlier is not None and earlier["status"] == "complete" and not Path(earlier["path"] or "").is_file():
            # The ledger remembers a draft that is no longer on disk. Nothing is pointed to,
            # and nothing is paid for again unless a person asks (--regenerate).
            return outcome("stopped", status="stopped", reason="earlier_draft_missing",
                           generation_id=earlier["generation_id"], from_run=earlier["run_id"], ask_calls=0)
        if earlier is not None and earlier["status"] == "complete":
            return outcome("ok", status="reused", generation_id=earlier["generation_id"], path=earlier["path"],
                           from_run=earlier["run_id"], ask_calls=0)
        if earlier is not None:
            # Rejected before, with nothing changed since. Asking again would cost again and
            # most likely be rejected again. A person can ask with --regenerate.
            return outcome("stopped", status="rejected", reason=earlier["reason"],
                           generation_id=earlier["generation_id"], carried_from_run=earlier["run_id"], ask_calls=0)

    if generation is not None and generation["status"] == "complete":
        return outcome("ok", status="complete", generation_id=generation["generation_id"], path=generation["path"],
                       ask_calls=ledger.ask_calls_in_run(run_id))
    changed = _scope_still_holds(ctx, approved)
    if changed is not None:
        return outcome("stopped", status="stopped", reason=changed, ask_calls=ledger.ask_calls_in_run(run_id))

    if generation is None:
        generation_id = new_generation_id()
        ledger.create_generation(generation_id, run_id, fingerprint, regenerate)
    else:
        generation_id = generation["generation_id"]       # the stage is being run again: carry on with it
    run_dir = ctx.config.artifacts_dir / "runs" / run_id
    work_dir = run_dir / "diagnostic" / generation_id
    answered: list[tuple[Question, dict[str, Any], dict[str, Any]]] = []
    stopped: Optional[str] = None
    try:
        for question in settings.questions:
            saved_path = work_dir / "answers" / f"{question.id}.json"
            if saved_path.is_file():
                saved = json.loads(saved_path.read_text(encoding="utf-8"))    # received before; never asked twice
            else:
                saved = _kept(_ask(ctx, generation_id, question, approved, use_cache=not regenerate))
                try:
                    write_json_atomic(saved_path, saved)
                except OSError as error:
                    # Paid for and lost. Asking the rest would only spend more with nowhere to put it.
                    raise StageError(f"an answer was received and could not be saved ({type(error).__name__}); "
                                     "check the disk under state.dir, then run again") from None
            checked = check_citations(saved, approved)
            answered.append((question, saved, checked))
            if checked["status"] in _REJECTING:
                break             # this draft cannot be published; nothing more is spent on it
    except _NoModel:
        ledger.finish_generation(generation_id, "skipped", reason="model_not_configured")
        return outcome("ok", status="skipped", reason="model_not_configured", generation_id=generation_id,
                       ask_calls=ledger.ask_calls_in_run(run_id))
    except _Stop as stop:
        stopped = stop.reason

    if stopped is None and len(answered) > 1:
        # The scope held before the first question. Is it still what every answer was drawn from?
        stopped = _scope_still_holds(ctx, approved)
    calls = ledger.ask_calls_in_run(run_id)
    rejected = next((checked["status"] for _, _, checked in answered if checked["status"] in _REJECTING), None)
    if stopped is not None or rejected is not None:
        reason = stopped or rejected
        document = _document(ctx, generation_id, approved, fingerprint, regenerate, answered,
                             complete=False, reason=reason)
        _keep_incomplete(work_dir, document)
        status = "stopped" if stopped is not None else "rejected"
        ledger.finish_generation(generation_id, status, reason=reason, path=str(work_dir))
        return outcome("stopped", status=status, reason=reason, generation_id=generation_id,
                       diagnostic=str(work_dir), ask_calls=calls)

    document = _document(ctx, generation_id, approved, fingerprint, regenerate, answered, complete=True)
    try:
        path = _publish(work_dir, run_dir / "briefing" / generation_id, document)
    except OSError as error:
        # The answers are saved, so running the stage again publishes them without asking again.
        raise StageError(f"the briefing could not be written ({type(error).__name__}); "
                         "the answers already received are kept") from None
    ledger.finish_generation(generation_id, "complete", path=str(path))
    return outcome("ok", status="complete", generation_id=generation_id, path=str(path), ask_calls=calls)
