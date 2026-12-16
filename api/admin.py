"""Operator-only visibility endpoints.

The Phase-2 admin console reads these: who is spending the shared key on
what, what the process is doing right now, and the search audit trail that
search_history finally became once it gained identity columns.

Every endpoint calls require_admin first. Under private collections that
means ADMIN_EMAILS only (fails closed when the list is empty); with private
collections off it is a deliberate no-op — the shared-appliance model
treats everyone who can reach the app as a trusted teammate, same as
POST /api/config.
"""

import logging
from datetime import timedelta
from services.clock import utcnow
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from api.deps import require_admin
from config import settings
from services import audit, governance
from services.indexer_manager import indexer_manager

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Content governance ──────────────────────────────────────────────────
# The review surface: what the scanner held or flagged, what users
# reported, the audit trail, the hash blocklist, and who accepted the
# policy. Same gate as the rest of this module.


@router.get("/api/admin/review", summary="Content review queue", tags=["admin"])
def get_review_queue():
    """Everything awaiting review: one entry per document with every reason
    attached (content scan, prompt-injection warnings, user reports), most
    urgent first. ``quarantined``, ``flagged`` and ``reports`` keep their
    original shapes for existing clients. Sync on purpose: building the queue
    opens every collection's store, so FastAPI must run it in the threadpool
    rather than on the event loop."""
    require_admin("review flagged content")
    from services.app_database import app_db

    from services import pii_detector
    from services.prompt_injection_detector import current_tuning

    queue = governance.review_queue()
    governance.invalidate_review_summary()
    tuning = current_tuning(max_age=0)
    from services.prompt_injection_detector import scan_action

    return {
        "trust_no_one": settings.trust_no_one,
        "content_policy_action": settings.content_policy_action,
        # What the scans do now: "off" while Trust no one is off.
        "injection_scan_action": scan_action(),
        "pii_scan_action": pii_detector.action(),
        "pii_engine": pii_detector.engine_status(),
        "injection_tuning": {
            "muted": sorted(tuning["muted"]),
            "allow_phrases": list(tuning["allow"]),
            "noisy": sorted(tuning["noisy"]),
        },
        "items": queue,
        "summary": governance.summarize_queue(queue),
        "quarantined": [d for d in queue if d.get("policy_status") == "quarantined"],
        "flagged": [d for d in queue if d.get("policy_status") == "flagged"],
        "reports": governance.recent_reports(limit=50),
        "blocked_hashes": len(app_db.list_blocked_hashes()),
    }


@router.get("/api/admin/review/summary", summary="Pending-review counts", tags=["admin"])
async def get_review_summary():
    """Cheap counts for the notification badge (cached for a few seconds)."""
    require_admin("review flagged content")
    return governance.review_summary()


class ReviewNote(BaseModel):
    note: str = Field("", max_length=1000)
    # Empty closes everything open on the document. "injection" dismisses only
    # the wording warning, so a content hold or a user report is left alone.
    scope: str = ""


class ReviewItemRef(BaseModel):
    collection_id: str
    document_id: str


class BulkResolveRequest(BaseModel):
    items: list[ReviewItemRef]
    note: str = Field("", max_length=1000)
    # "" closes everything open on each document; "injection" dismisses only
    # the wording warnings and leaves holds and reports alone.
    scope: str = ""


class BulkRemoveRequest(BaseModel):
    items: list[ReviewItemRef]
    block: bool = True
    reason: str = Field("", max_length=1000)


_BULK_LIMIT = 500


@router.post(
    "/api/admin/review/resolve",
    summary="Mark several documents as reviewed and fine",
    tags=["admin"],
)
async def bulk_resolve_documents(body: BulkResolveRequest):
    """One decision for many rows: each item gets the same treatment as the
    single approve endpoint (hold lifted, injection warnings dismissed, reports
    closed, all audited per document). Items that have vanished in the meantime
    are skipped and reported, not fatal — the queue moves, that is the point."""
    require_admin("approve documents")
    if len(body.items) > _BULK_LIMIT:
        raise HTTPException(status_code=400, detail=f"At most {_BULK_LIMIT} items per call")
    if body.scope not in ("", "injection"):
        raise HTTPException(status_code=400, detail="scope must be empty or 'injection'")

    def _resolve_all():
        resolved, skipped = [], []
        for ref in body.items:
            try:
                governance.resolve_document(ref.collection_id, ref.document_id, note=body.note,
                                            scope=body.scope)
                resolved.append(ref.document_id)
            except KeyError:
                skipped.append(ref.document_id)
            except Exception as e:
                logger.warning(f"Bulk resolve failed for {ref.document_id}: {e}")
                skipped.append(ref.document_id)
        return resolved, skipped

    import asyncio

    resolved, skipped = await asyncio.to_thread(_resolve_all)
    return {"resolved": len(resolved), "skipped": skipped}


@router.post(
    "/api/admin/review/remove",
    summary="Remove several documents, optionally blocking their hashes",
    tags=["admin"],
)
async def bulk_remove_documents(body: BulkRemoveRequest):
    """The deny side of the queue: every item is removed the way the single
    remove endpoint does it (index, tracking and file; hash blocked when
    ``block`` is on; audited per document). Unknown items are skipped and
    reported. Open injection warnings on a removed document count as
    confirmed for the pattern-tuning statistics."""
    require_admin("remove documents")
    if len(body.items) > _BULK_LIMIT:
        raise HTTPException(status_code=400, detail=f"At most {_BULK_LIMIT} items per call")

    def _remove_all():
        removed, skipped, blocked = [], [], 0
        touched = set()
        for ref in body.items:
            try:
                out = governance.remove_document(
                    ref.collection_id, ref.document_id, block=body.block, reason=body.reason,
                    action="admin.remove_document", save=False,
                )
                removed.append(ref.document_id)
                touched.add(ref.collection_id)
                blocked += 1 if out.get("blocked") else 0
            except KeyError:
                skipped.append(ref.document_id)
            except Exception as e:
                logger.warning(f"Bulk remove failed for {ref.document_id}: {e}")
                skipped.append(ref.document_id)
        # Once per collection: each save rewrites that collection's whole index.
        for collection_id in touched:
            indexer_manager.get_indexer(collection_id).save_index()
        return removed, skipped, blocked

    import asyncio

    removed, skipped, blocked = await asyncio.to_thread(_remove_all)
    return {"removed": len(removed), "blocked": blocked, "skipped": skipped}


# ── Prompt-injection tuning ────────────────────────────────────────────
# What the scanner keeps getting wrong, and the levers to fix it without a
# code change: mute a pattern, allow a phrase, reset the learned statistics.


class TuningChange(BaseModel):
    action: str            # mute | unmute | allow | disallow | reset_feedback
    pattern: str = ""      # for mute / unmute / reset_feedback (empty = all)
    phrase: str = ""       # for allow / disallow


@router.get("/api/admin/injection-tuning", summary="Prompt-injection pattern tuning", tags=["admin"])
async def get_injection_tuning():
    """Every detector pattern with its reviewer statistics (how often a
    document it flagged was dismissed vs. removed), which ones are muted or
    auto-downgraded as noisy, and the admin allow phrases."""
    require_admin("tune the injection scanner")
    from services.prompt_injection_detector import tuning_summary

    return tuning_summary()


@router.post("/api/admin/injection-tuning", summary="Change prompt-injection tuning", tags=["admin"])
async def change_injection_tuning(body: TuningChange):
    """Apply one change and return the new tuning. Muting a pattern or
    allowing a phrase takes effect immediately for new scans and for the
    verdicts already stored (the queue re-reads them), and is reversible."""
    require_admin("tune the injection scanner")
    from middleware.user_context import get_request_user
    from services import prompt_injection_detector as pid

    actor = get_request_user()
    try:
        if body.action == "mute":
            pid.mute_pattern(body.pattern)
        elif body.action == "unmute":
            pid.unmute_pattern(body.pattern)
        elif body.action == "allow":
            pid.add_allow_phrase(body.phrase)
        elif body.action == "disallow":
            pid.remove_allow_phrase(body.phrase)
        elif body.action == "reset_feedback":
            pid.reset_feedback(body.pattern or None)
        else:
            raise HTTPException(status_code=400, detail="action must be mute, unmute, allow, disallow or reset_feedback")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown pattern: {body.pattern}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit.record("admin.injection_tuning", actor=actor,
                 detail={"action": body.action, "pattern": body.pattern or None,
                         "phrase": body.phrase or None})
    governance.invalidate_review_summary()
    return pid.tuning_summary()


@router.post(
    "/api/admin/documents/{collection_id}/{document_id}/approve",
    summary="Mark a document as reviewed and fine",
    tags=["admin"],
)
async def approve_document(collection_id: str, document_id: str, body: Optional[ReviewNote] = None):
    """Closes everything open on the document: a hold or flag is lifted (it is
    visible again everywhere), injection warnings are dismissed and user
    reports are answered. The scan findings stay on the row so the decision
    is reviewable later; ``resolved`` says which of the three applied."""
    require_admin("approve a document")
    try:
        return governance.resolve_document(
            collection_id, document_id, note=(body.note if body else ""),
            scope=(body.scope if body else ""),
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Document not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class RemoveRequest(BaseModel):
    block: bool = True
    reason: str = Field("", max_length=1000)


@router.post(
    "/api/admin/documents/{collection_id}/{document_id}/remove",
    summary="Remove a document, optionally blocking its hash",
    tags=["admin"],
)
async def admin_remove_document(collection_id: str, document_id: str, body: Optional[RemoveRequest] = None):
    """Delete the document and, by default, add its sha256 to the blocklist so
    the same file cannot be re-added to any collection."""
    require_admin("remove a document")
    body = body or RemoveRequest()
    try:
        return governance.remove_document(
            collection_id, document_id, block=body.block, reason=body.reason,
            action="admin.remove_document",
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Document not found")


@router.get("/api/admin/audit", summary="Audit trail", tags=["admin"])
async def get_audit(
    limit: int = 200,
    action: Optional[str] = None,
    actor: Optional[str] = None,
    collection_id: Optional[str] = None,
    document_id: Optional[str] = None,
    since: Optional[str] = None,
    before: Optional[int] = None,
    format: Optional[str] = None,
):
    """Newest-first events, filterable; ``format=csv`` returns a file.

    A page holds at most 2000 rows. ``next_before`` is the cursor for the
    next, older page (pass it back as ``before``), or null at the end.
    """
    require_admin("view the audit trail")
    limit = max(1, min(limit, 2000))
    rows = audit.list_events(
        limit=limit, action=action or None, actor=actor or None,
        collection_id=collection_id or None, document_id=document_id or None,
        since=since or None, before_id=before,
    )
    if (format or "").lower() == "csv":
        return PlainTextResponse(
            audit.to_csv(rows),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=clio-audit.csv"},
        )
    return {
        "retention_days": settings.audit_retention_days,
        "actions": audit.ACTIONS,
        "events": rows,
        "next_before": rows[-1]["id"] if len(rows) == limit else None,
    }


@router.get("/api/admin/answer-feedback", summary="What people found wrong with answers", tags=["admin"])
async def list_answer_feedback(limit: int = 500):
    require_admin("view answer feedback")
    from services.app_database import app_db

    rows = app_db.list_answer_feedback(max(1, min(int(limit), 5000)))
    return {"feedback": rows, "helpful": sum(r["verdict"] == "helpful" for r in rows),
            "wrong": sum(r["verdict"] == "wrong" for r in rows)}


@router.get("/api/admin/answer-feedback/export", summary="Reported answers as test cases", tags=["admin"])
async def export_answer_feedback():
    """Every "Something is wrong" as a case in the question-file format
    scripts/pilot_eval.py --questions reads (docs/demo/quality-evaluation.json),
    so a reported failure becomes a test case. The question is stored unless
    the answer could have used local-only data; a case without one says so."""
    require_admin("export answer feedback")
    from services.app_database import app_db

    cases = []
    for r in app_db.list_answer_feedback(5000):
        if r["verdict"] != "wrong":
            continue
        cited = list(dict.fromkeys(s.get("filename") for s in r.get("sources") or [] if s.get("filename")))
        cited_ids = list(dict.fromkeys(s.get("document_id") for s in r.get("sources") or [] if s.get("document_id")))
        cases.append({
            "id": f"reported-{r['id']}",
            "kind": r.get("problem") or "reported",
            "question": r.get("question") or "",
            "expect": "",
            "must_mention": [],
            "flag_values": [],
            "expected_sources": [] if r.get("problem") == "wrong_citation" else cited,
            "reported": {"problem": r.get("problem"), "cited": cited,
                         "cited_document_ids": cited_ids, "collection_id": r.get("collection_id"),
                         "provider": r.get("provider"), "model": r.get("model"), "at": r.get("created_at")},
            **({"note": "Add what a right answer says (expect, must_mention) before running."}
               if r.get("question") else
               {"note": "The question was not kept: the answer could have used local-only data. "
                        "Add it, and what a right answer says, before running."}),
        })
    return {
        "corpus": "Answers people marked as wrong in Ask",
        "purpose": "Reported failures as test cases for scripts/pilot_eval.py run --questions.",
        "fields": {"kind": "wrong_answer | wrong_citation | missing_source",
                   "expected_sources": "the sources the answer cited, except for a wrong citation"},
        "cases": cases,
    }


@router.get("/api/admin/blocked-hashes", summary="Hash blocklist", tags=["admin"])
async def list_blocked_hashes():
    require_admin("view the blocklist")
    from services.app_database import app_db

    return {"hashes": app_db.list_blocked_hashes()}


class BlockHashRequest(BaseModel):
    content_hash: str
    reason: str = Field("", max_length=1000)
    filename: Optional[str] = None


@router.post("/api/admin/blocked-hashes", summary="Block a file hash", tags=["admin"], status_code=201)
async def add_blocked_hash(body: BlockHashRequest):
    """Add a sha256 (64 hex chars) by hand — e.g. from an organisation's own
    list — without needing the file to be present."""
    admin = require_admin("block a file hash")
    from services.app_database import app_db

    h = body.content_hash.strip().lower()
    if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
        raise HTTPException(status_code=400, detail="content_hash must be a 64-character sha256 hex digest")
    row = app_db.add_blocked_hash(h, admin, body.reason, body.filename)
    audit.record("admin.block_hash", target=h, detail={"reason": body.reason, "filename": body.filename})
    return row


@router.delete("/api/admin/blocked-hashes/{content_hash}", summary="Unblock a file hash", tags=["admin"])
async def remove_blocked_hash(content_hash: str):
    require_admin("unblock a file hash")
    from services.app_database import app_db

    h = content_hash.strip().lower()
    if not app_db.remove_blocked_hash(h):
        raise HTTPException(status_code=404, detail="Hash not on the blocklist")
    audit.record("admin.unblock_hash", target=h)
    return {"removed": True}


@router.get("/api/admin/aup-acknowledgements", summary="Who accepted the policy", tags=["admin"])
async def list_aup_acknowledgements():
    require_admin("view policy acknowledgements")
    from services.app_database import app_db

    return {
        "required": settings.aup_required,
        "version": str(settings.aup_version),
        "acknowledgements": app_db.list_aup_acknowledgements(),
    }


class SuspendRequest(BaseModel):
    reason: str = Field("", max_length=1000)


@router.post("/api/admin/users/{email}/suspend", summary="Suspend an identity", tags=["admin"])
async def suspend_user(email: str, body: Optional[SuspendRequest] = None):
    """Refuse every request from the identity until it is reinstated, and
    revoke every MCP token it holds. Their documents stay put — removal is
    a separate, reviewable action."""
    admin = require_admin("suspend a user")
    if admin and email.strip().lower() == admin.strip().lower():
        raise HTTPException(status_code=409, detail="You cannot suspend yourself from inside the app.")
    try:
        return governance.suspend_user(email, reason=(body.reason if body else ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/api/admin/users/{email}/reinstate", summary="Lift a suspension", tags=["admin"])
async def reinstate_user(email: str):
    """Let a suspended identity sign in again. Its revoked MCP tokens stay
    revoked."""
    require_admin("reinstate a user")
    try:
        return governance.reinstate_user(email)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/admin/users/suspended", summary="Suspended identities", tags=["admin"])
async def list_suspended_users():
    """Every suspended identity, newest first, with who suspended it and why."""
    require_admin("view suspended users")
    from services.app_database import app_db

    return {"suspended": app_db.list_suspended_identities()}


# ── People: who is here, and what a leaver leaves behind ────────────────


def _people_error(exc: Exception) -> HTTPException:
    from services import people

    if isinstance(exc, people.NotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, people.UnknownPerson):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, people.Refused):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/api/admin/people", summary="Everyone who uses this deployment", tags=["admin"])
def list_people():
    """Everyone who has signed in, owns a collection, holds a live agent
    token or is suspended, most recently seen first.

    For each: when a request last carried their identity (to within ten
    minutes), the groups their last sign-in listed, whether they are an
    admin, how many live agent tokens they hold, and the collections they
    own with their sizes. ``can_transfer`` is false where collections have
    no owners (PRIVATE_COLLECTIONS off).
    """
    require_admin("view the people on this deployment")
    from services import people

    return {"people": people.list_people(), "can_transfer": bool(settings.private_collections)}


class OffboardRequest(BaseModel):
    transfer_to: Optional[str] = Field(None, max_length=320)
    reason: str = Field("", max_length=1000)


@router.post("/api/admin/people/{identity}/offboard", summary="Offboard someone who has left", tags=["admin"])
def offboard_person(identity: str, body: Optional[OffboardRequest] = None):
    """Suspend an identity, revoke every agent token it holds and, when
    ``transfer_to`` names someone, give that person every collection the
    leaver owned.

    The new owner must have signed in here and must not be suspended; that
    is checked before anything changes, so a mistyped address answers 422
    and leaves the leaver as they were. Without ``transfer_to`` the
    collections stay where they are, reachable by nobody
    (``collections_left``), until they are moved.
    """
    admin = require_admin("offboard a user")
    if admin and identity.strip().lower() == admin.strip().lower():
        raise HTTPException(status_code=409, detail="You cannot offboard yourself from inside the app.")
    from services import people

    body = body or OffboardRequest()
    try:
        return people.offboard(identity, transfer_to=body.transfer_to, reason=body.reason, actor=admin)
    except people.PeopleError as e:
        raise _people_error(e)


class TransferRequest(BaseModel):
    to: str = Field(..., min_length=1, max_length=320)


@router.post("/api/admin/people/{identity}/transfer", summary="Give a suspended person's collections to someone", tags=["admin"])
def transfer_persons_collections(identity: str, body: TransferRequest):
    """Give every collection a suspended person owns to someone else.

    409 while the owner can still sign in: an admin does not take a
    collection from someone who is using it. Share links go with each
    collection; a restricted collection keeps its label.
    """
    admin = require_admin("move someone's collections")
    from services import people

    try:
        return people.transfer_all(identity, body.to, actor=admin)
    except people.PeopleError as e:
        raise _people_error(e)


@router.post("/api/admin/collections/{collection_id}/transfer", summary="Give a suspended person's collection to someone", tags=["admin"])
def transfer_one_collection(collection_id: str, body: TransferRequest):
    """Give one collection of a suspended person to someone else. Same rules
    as moving all of them; 409 for a team collection, which has no owner."""
    admin = require_admin("move someone's collection")
    from services import people

    try:
        return people.transfer_collection(collection_id, body.to, actor=admin)
    except people.PeopleError as e:
        raise _people_error(e)


@router.get("/api/admin/usage", summary="Chat usage rollups", tags=["admin"])
async def get_usage(days: int = 30):
    """Per-user and per-day chat spend for the last `days` days."""
    require_admin("view usage reports")
    from services.app_database import app_db

    days = max(1, min(days, 365))
    since = (utcnow() - timedelta(days=days)).isoformat()
    try:
        return {
            "days": days,
            "by_user": app_db.get_usage_summary(since, group_by="user"),
            "by_day": app_db.get_usage_summary(since, group_by="day"),
            "daily_token_budget": settings.chat_daily_token_budget,
        }
    except Exception as e:
        logger.error(f"Usage rollup failed: {e}")
        raise HTTPException(status_code=500, detail="Could not read usage data")


@router.get("/api/admin/search-history", summary="Recent searches", tags=["admin"])
async def get_search_history(limit: int = 100):
    """The search audit trail: who searched what, where, and when."""
    require_admin("view the search audit trail")
    from services.app_database import app_db

    limit = max(1, min(limit, 500))
    return {
        "retention_days": settings.search_history_retention_days,
        "searches": app_db.get_search_history(limit=limit),
    }


@router.get("/api/admin/mcp-tokens", summary="Every personal MCP token", tags=["admin"])
async def list_all_mcp_tokens():
    """Every live personal MCP token on the deployment, whoever minted it.

    For each: its owner, name, the first characters (never the token, which
    is not stored), what it may reach and do, when it expires, and when it
    was last used. ``expired`` tokens are listed until their owner revokes
    them or an admin does; ``exceeds_max_lifetime`` marks one minted before
    MCP_TOKEN_MAX_DAYS with a longer expiry or none.
    """
    require_admin("view everyone's MCP tokens")
    from services import mcp_tokens

    return {"tokens": mcp_tokens.list_all_tokens(), "max_days": mcp_tokens.max_lifetime_days()}


@router.delete("/api/admin/mcp-tokens/{token_id}", summary="Revoke anyone's MCP token", tags=["admin"])
async def revoke_any_mcp_token(token_id: str):
    """Revoke one personal MCP token, whoever owns it. It stops working at
    once and cannot be brought back; its owner mints a new one if needed."""
    admin = require_admin("revoke someone's MCP token")
    from services import audit, mcp_tokens

    token = mcp_tokens.revoke_any_token(token_id)
    if token is None:
        raise HTTPException(status_code=404, detail="No live token has that id")
    audit.record("mcp_token.revoke", actor=admin, target=token_id,
                 detail={"owner": token.get("user_id"), "name": token.get("name"), "by_admin": True})
    return {"revoked": True, "owner": token.get("user_id"), "name": token.get("name")}


@router.get("/api/admin/storage", summary="Storage by collection", tags=["admin"])
async def storage_by_collection():
    """What every collection holds, largest first, with the per-collection
    cap and the free space left on the data volume.

    ``storage_bytes`` is the sum of a collection's source files, the number
    its cap is judged by. ``free_disk_bytes`` is None where the platform
    cannot say.
    """
    require_admin("view storage by collection")
    from services import storage_quota
    from services.app_database import app_db

    limit = storage_quota.limit_bytes()
    rows = []
    for c in app_db.get_all_collections():
        used = int(c.get("storage_bytes") or 0)
        owner = (c.get("owner_id") or "").strip()
        rows.append({
            "id": c.get("id"),
            "name": c.get("name"),
            "owner_id": owner or None,
            "team": owner in ("", settings.default_user_id),
            "document_count": int(c.get("document_count") or 0),
            "storage_bytes": used,
            "storage_percent": round(min(100.0, used / limit * 100), 1) if limit else None,
            "sensitivity": c.get("sensitivity"),
        })
    rows.sort(key=lambda r: (-r["storage_bytes"], r["name"] or ""))
    return {
        "collections": rows,
        "total_bytes": sum(r["storage_bytes"] for r in rows),
        "collection_limit_bytes": limit,
        "free_disk_bytes": storage_quota.free_disk_bytes(),
        "min_free_bytes": storage_quota.min_free_bytes(),
    }


@router.get("/api/admin/stats", summary="Live process stats", tags=["admin"])
async def get_stats():
    """What the process is doing right now, plus today's spend."""
    require_admin("view system stats")
    from middleware.rate_limit import rate_limiter
    from middleware.request_meta import stats as request_stats
    from services.app_database import app_db
    from services.upload_service import upload_service

    today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    try:
        usage_today_rows = app_db.get_usage_summary(today, group_by="day")
        usage_today = usage_today_rows[0] if usage_today_rows else {
            "turns": 0, "input_tokens": 0, "output_tokens": 0,
            "tool_calls": 0, "cache_hits": 0,
        }
    except Exception:
        usage_today = None

    try:
        index_jobs_active = upload_service.active_job_count()
    except Exception:
        index_jobs_active = None

    return {
        **request_stats(),
        "rate_limit": {
            "enabled": settings.rate_limit_enabled,
            "classes": rate_limiter.stats(),
        },
        "index_jobs_active": index_jobs_active,
        "max_concurrent_index_jobs": settings.max_concurrent_index_jobs,
        "usage_today": usage_today,
        "daily_token_budget": settings.chat_daily_token_budget,
    }
