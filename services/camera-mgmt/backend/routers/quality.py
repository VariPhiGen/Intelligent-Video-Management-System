"""quality.py — the Quality page's API. HTTP only; services/quality/quality_review.py has the logic.

Mounted at /api behind require_authenticated (main.py).

    GET  /quality/config                 the switches (qa_review)
    PUT  /quality/config                 change them, and what a decision sends (admin)
    GET  /quality/activities             activity types configured on cameras (admin)
    GET  /quality/reviews                the queue, filtered and paged (qa_review)
    GET  /quality/reviews/export.csv     the history as CSV (qa_review + qa_review_export)
    POST /quality/reviews/bulk-reject    reject several at once (qa_review)
    GET  /quality/reviews/{id}           one item (qa_review)
    GET  /quality/reviews/{id}/image     its frame (qa_review)
    POST /quality/reviews/{id}/decision  approve or reject (qa_review)

EVERY ROUTE CHECKS `qa_review` ITSELF, the image included. The items are frames
of identifiable people and a decision can send one off the appliance, so hiding
the nav entry would be a false promise. Changing the switches is admin-only:
it decides what the appliance holds back and for how long. The CSV export needs
`qa_review_export` as well: it takes the reviewers' names and reasons off the
appliance in one file, which is a different authority from deciding items.
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import QualityBulkRejectBody, QualityConfigBody, QualityDecisionBody
from ..security import Principal, require_role
from ..services import audit as audit_svc
from backend.services.quality import quality_review as svc
from backend.services.quality import quality_outputs
from ..services import policy as policy_svc
from ..services.policy import require_capability

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/quality", tags=["quality-review"])

_REVIEW = require_capability("qa_review")
_ADMIN = require_role("admin")

#: The NVR's reasons for "no frame", as the page should say them.
_NO_FRAME = {
    "missing": "The stored frame for this label is gone",
    "gap": "No recording exists at the moment this event started",
    "timeout": "The recorder took too long to return the frame",
    "unreachable": "The recorder could not be reached",
    "refused": "The recorder refused the frame request",
    "empty": "The recorder returned an empty frame",
    "erased": "This frame was deleted by a data-subject erasure request",
    "limit": ("This frame was removed by the kept-frames storage limit, and the "
              "recording no longer has it"),
}


@router.get("/config")
async def read_config(_: Principal = Depends(_REVIEW),
                      db: AsyncSession = Depends(get_db)) -> dict:
    return {**svc.config_out(await svc.get_config(db)),
            "storage": await svc.storage_usage(db)}


@router.put("/config")
async def write_config(body: QualityConfigBody, request: Request,
                       principal: Principal = Depends(_ADMIN),
                       db: AsyncSession = Depends(get_db)) -> dict:
    values = body.model_dump(mode="json")
    try:
        await quality_outputs.validate(db, values.get("on_approve"), values.get("on_reject"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    row = await svc.save_config(db, values, actor=principal.subject)
    out = svc.config_out(row)
    await audit_svc.record(request, principal, "quality_review.config_updated",
                           detail={k: out[k] for k in (
                               "review_annotations", "review_ai_events",
                               "ai_activities", "review_window_minutes",
                               "ai_dedupe_minutes", "ai_hourly_cap", "evidence_max_mb",
                               "on_approve", "on_reject")})
    return {**out, "storage": await svc.storage_usage(db)}


@router.get("/activities")
async def configured_activities(_: Principal = Depends(_ADMIN),
                                db: AsyncSession = Depends(get_db)) -> list[dict]:
    """What the settings' "only these activities" checklist offers: the types
    configured on cameras, not the CPU engine's catalog. Admin, like the
    settings it serves."""
    return await svc.configured_activities(db)


def _window(since: Optional[datetime], until: Optional[datetime]):
    """Naive times are taken as UTC; an inverted window is the caller's mistake."""
    def utc(v):
        return v.replace(tzinfo=timezone.utc) if v is not None and v.tzinfo is None else v
    since, until = utc(since), utc(until)
    if since and until and until <= since:
        raise HTTPException(422, "'until' must be after 'since'")
    return since, until


@router.get("/reviews")
async def list_reviews(
    state: Optional[Literal["pending", "approved", "rejected"]] = None,
    kind: Optional[Literal["annotation", "ai_event"]] = None,
    camera: Optional[str] = Query(default=None, max_length=255),
    label: Optional[str] = Query(default=None, max_length=64),
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    _: Principal = Depends(_REVIEW),
    db: AsyncSession = Depends(get_db),
) -> dict:
    since, until = _window(since, until)
    return await svc.list_reviews(db, state=state, kind=kind, camera=camera,
                                  label=label, limit=limit, offset=offset,
                                  since=since, until=until)


@router.get("/reviews/export.csv")
async def export_reviews(
    request: Request,
    state: Optional[Literal["pending", "approved", "rejected"]] = None,
    kind: Optional[Literal["annotation", "ai_event"]] = None,
    camera: Optional[str] = Query(default=None, max_length=255),
    label: Optional[str] = Query(default=None, max_length=64),
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
    principal: Principal = Depends(_REVIEW),
    db: AsyncSession = Depends(get_db),
):
    await policy_svc.require(principal, "qa_review_export")
    since, until = _window(since, until)
    # Audited before the first byte: a download that is cut off still happened.
    await audit_svc.record(request, principal, "quality_review.exported",
                           detail={"state": state, "kind": kind, "camera": camera,
                                   "label": label,
                                   "since": since.isoformat() if since else None,
                                   "until": until.isoformat() if until else None})

    # Read in full BEFORE responding. Since FastAPI 0.106 a yield dependency
    # (the db session) is closed before a streaming body runs, so a generator
    # reading from `db` would fail mid-file. 50,000 rows is a few MB.
    rows = [row async for row in svc.export_rows(
        db, state=state, kind=kind, camera=camera, label=label, since=since, until=until)]

    def body():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(svc.EXPORT_COLUMNS)
        for row in rows:
            writer.writerow(row)
            if buf.tell() > 64_000:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return StreamingResponse(body(), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="quality-reviews-{stamp}.csv"',
        "Cache-Control": "private, no-store"})


@router.post("/reviews/bulk-reject")
async def bulk_reject(body: QualityBulkRejectBody, request: Request,
                      principal: Principal = Depends(_REVIEW),
                      db: AsyncSession = Depends(get_db)) -> dict:
    result = await svc.bulk_reject(
        db, [(i.id, i.revision) for i in body.items],
        reason=body.reason, actor=principal.subject)
    # One audit entry per item, exactly as a single rejection writes, so the
    # trail does not depend on which button was used.
    for review in result["rejected"]:
        await audit_svc.record(
            request, principal, "quality_review.rejected", target=review["camera_slug"],
            detail={"review_id": str(review["id"]), "kind": review["kind"],
                    "label": review["label"], "published": False, "bulk": True,
                    **({"annotation_id": review["annotation_id"].hex}
                       if review["annotation_id"] else
                       {"event_id": str(review["event_id"])})})
    return {"rejected": [str(r["id"]) for r in result["rejected"]],
            "conflicts": result["conflicts"], "missing": result["missing"]}


@router.get("/reviews/{review_id}")
async def read_review(review_id: uuid.UUID, _: Principal = Depends(_REVIEW),
                      db: AsyncSession = Depends(get_db)) -> dict:
    item = await svc.get_one(db, review_id)
    if item is None:
        raise HTTPException(404, "No such review")
    return item


@router.get("/reviews/{review_id}/image")
async def review_image(review_id: uuid.UUID, _: Principal = Depends(_REVIEW),
                       db: AsyncSession = Depends(get_db)):
    blob, reason = await svc.evidence(db, review_id)
    if reason == "not_found":
        raise HTTPException(404, "No such review")
    if blob is None:
        # 404 for "there is no frame", 502 for "the recorder failed": the page
        # says which, because "missing" and "try again" are different advice.
        code = 404 if reason in ("missing", "gap", "erased", "limit") else 502
        raise HTTPException(code, _NO_FRAME.get(reason, "No frame is available"))
    return Response(content=blob, media_type="image/jpeg",
                    headers={"Cache-Control": "private, no-store"})


@router.post("/reviews/{review_id}/decision")
async def decide(review_id: uuid.UUID, body: QualityDecisionBody, request: Request,
                 principal: Principal = Depends(_REVIEW),
                 db: AsyncSession = Depends(get_db)) -> dict:
    try:
        review, published = await svc.decide(
            db, review_id, decision=body.decision, revision=body.revision,
            reason=body.reason, actor=principal.subject)
    except svc.NotFound:
        raise HTTPException(404, "No such review")
    except svc.Unpublishable:
        raise HTTPException(
            409, "This label's frame has expired, so there is nothing left to "
                 "approve. You can still reject it.")
    except svc.Conflict as exc:
        fresh = exc.review
        if fresh.state != "pending":
            who = fresh.decided_by or "someone else"
            message = f"Already {fresh.state} by {who}. The item has been reloaded."
        else:
            message = "This item changed after you opened it. Check it again before deciding."
        raise HTTPException(409, {"error": message, "review": svc.shape(fresh)})

    # The reason is free text a reviewer typed; it is stored, never logged.
    await audit_svc.record(
        request, principal, f"quality_review.{review.state}",
        target=review.camera_slug,
        detail={"review_id": str(review.id), "kind": review.kind,
                "label": review.label, "published": published,
                **({"annotation_id": review.annotation_id.hex}
                   if review.annotation_id else
                   {"event_id": str(review.event_id)})})
    item = await svc.get_one(db, review.id)
    return item
