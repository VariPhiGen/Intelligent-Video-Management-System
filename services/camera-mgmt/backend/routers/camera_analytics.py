"""Per-camera analytics config, the activity-type catalogue, and the
DeepStream adapter views of both.

Split out of routers/cameras.py, whose helpers it shares; mounted beside it
in main.py under the same prefix and authentication.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Literal, Optional

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..models import (
    ActivityTypesBody,
    AnalyticsActivityType,
    AnalyticsConfigBody,
    Camera,
    CameraResponse,
)
from ..security import get_principal
from backend.services.analytics import activity_catalog, analytics_client, analytics_revision
from backend.services import audit as audit_svc, recording_guard
from backend.services.analytics.deepstream import deepstream_config
from backend.services.analytics.deepstream_client import ptz_context, sync_camera
from .cameras import _admin_only, _build_response, _can_manage, _get_camera_or_404
from ..services import camera_store

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/cameras", tags=["cameras"])


# ── CMM analytics config (authored here; pulled by the DeepStream pipeline) ──

def _analytics_contract(camera: Camera) -> dict:
    """The canonical JSON the external pipeline consumes. Camera identity is
    joined in fresh (not stored) so it always tracks the registry; zones and
    activities come straight from the stored analytics_config."""
    cfg = camera.analytics_config or {}
    return {
        "sensor_id": camera.slug,
        "name": camera.name,
        "uri": settings.local_rtsp_url(camera.slug),  # relay URL — pull once from the relay
        "enabled": camera.enabled,
        "regions": cfg.get("regions", {}),
        "activities": cfg.get("activities", []),
    }


@router.put("/{camera_id}/analytics", response_model=CameraResponse, dependencies=_can_manage)
async def update_analytics_config(
    camera_id: uuid.UUID,
    body: AnalyticsConfigBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
    # Annotated, so a direct call (the logic tests) gets a real None rather than FastAPI's Header marker.
    if_match: Annotated[Optional[str], Header()] = None,
) -> CameraResponse:
    """Replace the camera's CMM analytics config (zones + activity mapping).

    Validated and stored here; EXECUTED by the CPU Activity Engine in the
    analytics service, which receives this stored config verbatim (pushed
    below and re-asserted by analytics_client's reconcile loop). DeepStream is
    no longer the execution path: it is pushed to only when
    DEEPSTREAM_SYNC_ENABLED is set, and the GET endpoints below remain for it. No NVR/motion-service involvement.
    """
    # Locked first: a recording-off save racing this one must wait, or both
    # would pass their check and leave activities on a camera not recording.
    await camera_store.lock_row(db, camera_id)
    camera = await _get_camera_or_404(camera_id, db)
    # The revision the editor opened (`analytics_revision` on GET /cameras/{id}). Checked under the lock, so a save
    # that committed a moment ago is seen, and before validation, so a stale draft is refused rather than judged.
    analytics_revision.check(if_match, analytics_revision.camera_revision(camera.analytics_config), slug=camera.slug)
    # Every activity's type must be a key in the admin-managed catalog (validated
    # here, not in the pydantic model, because the catalog lives in the DB).
    catalog = {t.key: t for t in await activity_catalog.catalog_rows(db)}
    unknown = sorted({a.type for a in body.activities if a.type not in catalog})
    if unknown:
        raise HTTPException(422, f"Unknown activity type(s): {', '.join(unknown)}")
    # The registry's rules: only a runnable activity can be added, each takes
    # the zones its definition allows, and every setting must be a value its
    # code accepts.
    problems = activity_catalog.validate_activities(
        catalog, camera.analytics_config or {}, body.activities, body.regions)
    if problems:
        raise HTTPException(422, "; ".join(problems))
    # After validation, so a malformed request still gets its 422. Removing
    # every activity is always allowed: that is the way out of the bad state.
    refusal = recording_guard.save_refusal(bool(camera.recording), body.activities)
    if refusal:
        raise HTTPException(409, refusal)
    camera.analytics_config = body.model_dump()
    await db.commit()
    await db.refresh(camera)
    log.info("analytics.updated", slug=camera.slug,
             regions=len(body.regions), activities=len(body.activities))
    # Hand the saved config to the CPU Activity Engine now, so the change is
    # live while the operator is still on the page rather than at the next
    # reconcile pass. Best-effort: the save above already succeeded either way.
    await analytics_client.push_camera(
        camera.slug, camera.enabled, camera.search_indexing,
        camera.search_domains, camera.analytics_config)
    # DeepStream push — a no-op unless DEEPSTREAM_SYNC_ENABLED is set. Kept so
    # that integration can be switched back on without code.
    await sync_camera(camera, f"analytics.updated:{camera.slug}")
    await audit_svc.record(
        request, await get_principal(request), "camera.config_changed",
        target=camera.slug,
        detail={"section": "analytics", "regions": len(body.regions), "activities": len(body.activities)},
    )
    return _build_response(camera)


@router.get("/analytics/types")
async def list_activity_types(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """The activity-type catalog: the CPU registry's definitions (status, zone
    rule, settings) with the administrator's label, colour and order."""
    return [_type_out(t) for t in await activity_catalog.catalog_rows(db, ordered=True)]


def _type_out(t: AnalyticsActivityType) -> dict:
    return {"key": t.key, "label": t.label, "color": t.color,
            "search_aliases": getattr(t, "search_aliases", None) or [],
            "suggested_aliases": getattr(t, "suggested_aliases", None) or [],
            "params_schema": t.params_schema or [], "status": t.status,
            "zone_rule": t.zone_rule, "description": t.description,
            "definition_version": t.definition_version}


@router.put("/analytics/types", dependencies=_admin_only)
async def replace_activity_types(
    body: ActivityTypesBody,
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """Relabel, recolour and reorder the catalog (admin).

    Which activity types exist, and their settings, come from the CPU activity
    registry (services/analytics/activity_catalog.py) — so this cannot add a type, cannot
    delete one, and ignores any `params_schema` it is sent. A key that is not
    already in the catalog is refused rather than created. Types the payload
    omits keep their label and colour and follow the listed ones in their
    current order.
    """
    rows = {t.key: t for t in await activity_catalog.catalog_rows(db)}
    unknown = [t.key for t in body.types if t.key not in rows]
    if unknown:
        raise HTTPException(
            422, f"Activity types come from the analytics engine; not in the catalog: {', '.join(unknown)}")
    listed = {t.key for t in body.types}
    for i, t in enumerate(body.types):
        rows[t.key].label = t.label
        rows[t.key].color = t.color
        rows[t.key].sort_order = i
        if t.search_aliases is not None:
            rows[t.key].search_aliases = t.search_aliases
        if t.suggested_aliases is not None:
            rows[t.key].suggested_aliases = t.suggested_aliases
    rest = sorted((r for k, r in rows.items() if k not in listed), key=lambda r: r.sort_order)
    for j, r in enumerate(rest, start=len(body.types)):
        r.sort_order = j
    await db.commit()
    log.info("analytics.types.relabelled", count=len(body.types))
    return [_type_out(r) for r in sorted(rows.values(), key=lambda r: r.sort_order)]


@router.get("/{camera_id}/analytics/config")
async def get_analytics_config(
    camera_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The emitted pipeline contract for one camera (pull endpoint)."""
    camera = await _get_camera_or_404(camera_id, db)
    return _analytics_contract(camera)


@router.get("/analytics/config")
async def list_analytics_configs(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """Bulk pull: the contract for every enabled camera that has a non-empty
    analytics_config. The pipeline reads this on startup / periodic refresh."""
    enabled_cameras = await camera_store.enabled_registered(db)
    out: list[dict] = []
    for camera in enabled_cameras:
        cfg = camera.analytics_config or {}
        if cfg.get("regions") or cfg.get("activities"):
            out.append(_analytics_contract(camera))
    return out


# ── DeepStream adapter (translation only; /analytics/config stays the VMS's
# own authored contract and source of truth) ──

def _require_pixel_dims(coords: str, width: Optional[int], height: Optional[int]) -> None:
    if coords == "pixels" and (width is None or height is None):
        raise HTTPException(
            400,
            "coords=pixels needs width and height — the VMS does not store the pipeline's frame size",
        )
    # The inverse mistake is just as dangerous and silent: coords=normalized
    # (the default) with a width/height supplied anyway. Those dims are simply
    # ignored today, so a caller who sends them expecting pixel output instead
    # gets normalized floats with a 200 — and a pipeline that reads those as
    # pixels collapses every zone to the top-left corner. Reject it instead.
    if coords != "pixels" and (width is not None or height is not None):
        raise HTTPException(
            400,
            "width/height only apply with coords=pixels — normalized output was requested",
        )


@router.get("/{camera_id}/analytics/deepstream")
async def get_deepstream_analytics_config(
    camera_id: uuid.UUID,
    coords: Literal["normalized", "pixels"] = "normalized",
    width: Optional[int] = Query(default=None, gt=0, le=10000),
    height: Optional[int] = Query(default=None, gt=0, le=10000),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The DeepStream pipeline envelope for one camera (pull endpoint),
    translated from the VMS's own analytics config."""
    # Validate query params before touching the DB, so a bad `coords=pixels`
    # request on an unknown camera id 400s rather than 404s.
    _require_pixel_dims(coords, width, height)
    camera = await _get_camera_or_404(camera_id, db)
    # Use the same confirmed PTZ view as the push path.
    presets, view = (await ptz_context(db, [camera])).get(str(camera.id), ([], None))
    return deepstream_config(
        camera,
        width=width if coords == "pixels" else None,
        height=height if coords == "pixels" else None,
        presets=presets, view=view,
    )


@router.get("/analytics/deepstream")
async def list_deepstream_analytics_configs(
    coords: Literal["normalized", "pixels"] = "normalized",
    width: Optional[int] = Query(default=None, gt=0, le=10000),
    height: Optional[int] = Query(default=None, gt=0, le=10000),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """Bulk pull: the DeepStream envelope for every camera the pipeline should
    hold — the same predicate the push uses (deepstream_client.should_project)."""
    _require_pixel_dims(coords, width, height)
    enabled_cameras = await camera_store.enabled_registered(db)
    out: list[dict] = []
    from backend.services.analytics.deepstream_client import should_project

    ptz = await ptz_context(db, list(enabled_cameras))
    for camera in enabled_cameras:
        presets, view = ptz.get(str(camera.id), ([], None))
        if should_project(camera, presets):
            out.append(deepstream_config(
                camera,
                width=width if coords == "pixels" else None,
                height=height if coords == "pixels" else None,
                presets=presets, view=view,
            ))
    return out
