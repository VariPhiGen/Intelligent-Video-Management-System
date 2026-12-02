"""events.py — AI activity events: pipeline ingest and the Events tab's reads.

Mounted at /api/analytics/events behind require_authenticated (main.py).

    POST /                  the pipeline reports events (X-Internal-Key only)
    GET  /overview          live ticker (latest 10) + one card per configured camera
    GET  /                  one camera's events, filtered and paginated
    GET  /entry-exit        one camera's Entry / Exit crossings, counted per time bucket

Reads need the `ai_analytics` capability. Events are records about people at
places and times, so this gate is enforced here, by the API, and not only by the
SPA hiding the tab.

The logic lives in services/events/ai_events.py; this module is HTTP only.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..security import get_principal
from backend.services.events import ai_events, entry_exit
from backend.services import retention_units
from backend.services.rules import rules_engine
from ..services.policy import require_capability
from backend.services.events import event_summary
from ..services import camera_store

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/analytics/events", tags=["analytics-events"])

_can_view = [Depends(require_capability("ai_analytics"))]


@router.post("")
async def ingest_events(
    body: ai_events.IngestBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The pipeline reports what its activities decided happened.

    Not for browser users: an operator cannot assert that an activity fired.
    Per-event rejections come back in the body with a reason, so one bad event
    never costs the rest of its batch.
    """
    principal = await get_principal(request)
    if principal.kind != "service":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Event ingest is for the analytics pipeline (X-Internal-Key) only",
        )

    slugs = {e.sensor_id for e in body.events}
    cameras = await camera_store.registered_by_slugs(db, slugs)

    from backend.services.ptz import ptz_views
    rows, rejected = ai_events.prepare(
        body.events, {c.slug: c for c in cameras},
        now=datetime.now(timezone.utc),
        default_retention_minutes=retention_units.default_retention_minutes(),
        resolve=await ptz_views.event_resolver(db, list(cameras)),
    )
    from ..services.event_delivery.envelope import CameraRef
    refs = {c.id: CameraRef(c.id, c.slug, c.name or c.slug) for c in cameras}
    catalog = await ai_events.load_catalog(db) if rows else {}
    from backend.services.quality import quality_review
    review = await quality_review.get_config(db) if rows else None
    result = await ai_events.record(db, rows, cameras=refs,
        labels={k:v['label'] for k,v in catalog.items()},
        review=review if review is not None and review.review_ai_events else None) if rows else \
        ai_events.RecordResult({"inserted": 0, "closed": 0, "duplicates": 0}, [])
    if rejected:
        log.info("ai_events.ingest.rejected", count=len(rejected),
                 reasons=sorted({r["reason"] for r in rejected}))
    # Evaluate only what was genuinely NEW. A producer replaying its buffer
    # after a restart is routine, and firing a gate rule for each replay would
    # not be. `evaluate` never raises — a bad rule must cost its own alert, not
    # the rest of this batch's events.
    if result.inserted:
        slug_of = {c.id: c.slug for c in cameras}
        await rules_engine.evaluate(
            db,
            [{**row, "camera_slug": slug_of.get(row["camera_id"]),
              "camera_name": refs[row["camera_id"]].name}
             for row in result.inserted],
            now=datetime.now(timezone.utc),
        )

    # The response shape is unchanged: the pipeline is told what was stored,
    # not what it triggered.
    return {"received": len(body.events), **result.counts, "rejected": rejected}


@router.get("/overview", dependencies=_can_view)
async def events_overview(
    per_camera: int = Query(default=5, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The Events tab's main view: the live ticker and the camera cards."""
    return await ai_events.overview(db, per_camera=per_camera)


@router.get("/entry-exit", dependencies=_can_view)
async def entry_exit_analytics(
    camera: str = Query(..., max_length=255, description="Camera slug"),
    minutes: int = Query(default=entry_exit.DEFAULT_MINUTES,
                         description="Range: 5, 15, 30, 60, 120, 360, 720 or 1440 minutes"),
    tripwire: Optional[str] = Query(default=None, max_length=64,
                                    description="One tripwire's region id; omit for all"),
    tz_offset: int = Query(default=0, ge=-entry_exit.MAX_OFFSET_MINUTES,
                           le=entry_exit.MAX_OFFSET_MINUTES,
                           description="Minutes east of UTC; buckets start on round times of that clock"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The Events page's Entry / Exit graph: one camera's crossings per time bucket.

    Counted from the stored Entry and Exit records; the individual records stay
    in analytics_events. Totals are the sum of the buckets.
    """
    if minutes not in entry_exit.RANGES:
        raise HTTPException(422, "'minutes' must be one of "
                                 + ", ".join(str(m) for m in entry_exit.RANGES))
    cam = await camera_store.registered_by_slug(db, camera)
    if cam is None:
        raise HTTPException(404, f"Camera '{camera}' not found")
    wires = entry_exit.tripwires(cam)
    if tripwire is not None and tripwire not in {w["id"] for w in wires}:
        raise HTTPException(404, f"'{tripwire}' is not a tripwire Entry / Exit watches on this camera")

    win = entry_exit.window(minutes, datetime.now(timezone.utc), tz_offset)
    rows = await entry_exit.counts(db, cam.id, win, tripwire)
    return {
        "camera": {"id": str(cam.id), "slug": cam.slug, "name": cam.name or cam.slug},
        "configured": entry_exit.ACTIVITY in ai_events.configured_activities(cam),
        "tripwires": wires,
        "tripwire": tripwire,
        **entry_exit.series(rows, win),
    }


def _aware(value: Optional[datetime], name: str) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        raise HTTPException(400, f"'{name}' needs a timezone (e.g. 2026-09-13T14:00:00Z)")
    return value


@router.get("/summary", dependencies=_can_view)
async def events_summary(
    camera: Optional[str] = Query(default=None, max_length=255),
    activity: Optional[str] = Query(default=None, max_length=64),
    frm: Optional[datetime] = Query(default=None, alias="from"),
    to: Optional[datetime] = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Counts and charts across ALL matching retained events, never just one page."""
    frm, to = _aware(frm, "from"), _aware(to, "to")
    if frm is not None and to is not None and frm > to:
        raise HTTPException(400, "'from' is after 'to'")
    camera_ids = None
    if camera:
        cam = await camera_store.registered_by_slug(db, camera)
        if cam is None:
            raise HTTPException(404, f"Camera '{camera}' not found")
        camera_ids = [cam.id]
    return await event_summary.summarize(db, ai_events.EventFilter(
        camera_ids=camera_ids, activity=activity or None, frm=frm, to=to))


@router.get("", dependencies=_can_view)
async def list_events(
    camera: Optional[str] = Query(default=None, max_length=255,
                                  description="Camera slug; omit for every camera"),
    activity: Optional[str] = Query(default=None, max_length=64),
    frm: Optional[datetime] = Query(default=None, alias="from"),
    to: Optional[datetime] = Query(default=None),
    before: Optional[str] = Query(default=None, max_length=200,
                                  description="`next_before` from the previous page"),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Events newest first, narrowed by camera, activity and a start-time range."""
    frm, to = _aware(frm, "from"), _aware(to, "to")
    if frm is not None and to is not None and frm > to:
        raise HTTPException(400, "'from' is after 'to'")
    try:
        cursor = ai_events.Cursor.decode(before) if before else None
    except ValueError:
        raise HTTPException(400, "Invalid 'before' cursor") from None

    camera_ids = None
    if camera:
        cam = await camera_store.registered_by_slug(db, camera)
        if cam is None:
            raise HTTPException(404, f"Camera '{camera}' not found")
        camera_ids = [cam.id]

    catalog = await ai_events.load_catalog(db)
    events, next_before = await ai_events.list_events(
        db,
        ai_events.EventFilter(camera_ids=camera_ids, activity=activity or None,
                              frm=frm, to=to, before=cursor, limit=limit),
        catalog,
    )
    return {"events": events, "next_before": next_before}
