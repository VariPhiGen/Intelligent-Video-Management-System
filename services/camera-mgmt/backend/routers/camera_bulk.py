"""Bulk camera registration from JSON rows or a CSV upload.

Split out of routers/cameras.py, whose helpers it shares; mounted beside it
in main.py under the same prefix and authentication.
"""
from __future__ import annotations

import csv
import io
from typing import Any, Optional

import structlog
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..models import (
    BulkRowResult,
    BulkUploadResponse,
    Camera,
    CameraCreate,
    CameraStage,
    generate_slug,
    validate_lawful_basis,
)
from ..services import nvr_client, relay
from ..urlutil import host_of
from .cameras import _can_manage

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/cameras", tags=["cameras"])


# ── Bulk upload shared logic ──────────────────────────────────────────────────

async def _process_bulk(
    raw_rows: list[dict[str, Any]],
    dry_run: bool,
    db: AsyncSession,
    default_lawful_basis: Optional[str] = None,
    default_purpose: Optional[str] = None,
    default_notice_posted: bool = False,
) -> BulkUploadResponse:
    """
    Shared implementation for both bulk upload endpoints.

    Flow:
      1. Validate every row via Pydantic AND the DPDP lawful-basis rule — a
         bulk-registered camera is a registered camera, so it carries the same
         "lawful basis + purpose required" invariant as POST /cameras. A row may
         supply its own values; otherwise the batch-level defaults
         (default_lawful_basis / default_purpose) apply. A row with neither is a
         per-row error, not a silently non-compliant registration.
      2. If dry_run=True, return the validation report without touching the DB
      3. If any row has a validation error, return all errors without any insertion
      4. Otherwise insert all rows atomically and register them in MediaMTX
    """

    if not raw_rows:
        raise HTTPException(status_code=422, detail="No rows provided")

    if len(raw_rows) > 5000:
        raise HTTPException(status_code=422, detail="Maximum 5000 cameras per bulk upload")

    # ── Step 1: Validate all rows ─────────────────────────────────────────────
    results: list[BulkRowResult] = []
    validated: list[CameraCreate] = []
    seen_slugs: set[str] = set()
    has_errors = False

    for i, row in enumerate(raw_rows, start=1):
        try:
            item = CameraCreate(**row)
            slug = item.slug or generate_slug(item.name)
            # Check for within-batch slug duplicate
            if slug in seen_slugs:
                slug = generate_slug(item.name)  # re-roll once
            seen_slugs.add(slug)
            item.slug = slug
            # DPDP: a bulk-registered camera must carry a valid lawful basis +
            # purpose, exactly like POST /cameras. The row's own values win;
            # otherwise the batch-level defaults for this import apply. Neither
            # present → a clear per-row error (validate_lawful_basis raises 422),
            # never a silently non-compliant registered camera.
            item.lawful_basis, item.purpose = validate_lawful_basis(
                item.lawful_basis or default_lawful_basis,
                item.purpose or default_purpose,
            )
            item.notice_posted = item.notice_posted or default_notice_posted
            validated.append(item)
            results.append(BulkRowResult(row=i, name=item.name, success=True, slug=slug))
        except HTTPException as exc:
            has_errors = True
            name = row.get("name") if isinstance(row, dict) else None
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            results.append(BulkRowResult(row=i, name=name, success=False, error=detail))
        except Exception as exc:
            has_errors = True
            name = row.get("name") if isinstance(row, dict) else None
            results.append(BulkRowResult(row=i, name=name, success=False, error=str(exc)))

    total = len(raw_rows)
    error_count = sum(1 for r in results if not r.success)
    success_count = total - error_count

    if dry_run or has_errors:
        return BulkUploadResponse(
            total=total,
            success_count=success_count if not has_errors else 0,
            error_count=error_count,
            dry_run=dry_run or has_errors,
            results=results,
        )

    # ── Step 2: Atomic insert ─────────────────────────────────────────────────
    inserted_cameras: list[Camera] = []
    try:
        async with db.begin():
            for item in validated:
                cam = Camera(
                    name=item.name,
                    slug=item.slug,
                    rtsp_url=item.rtsp_url,
                    sensor_id=item.sensor_id,
                    enabled=item.enabled,
                    recording=item.recording,
                    stage=CameraStage.REGISTERED.value,
                    ip=item.ip or host_of(item.rtsp_url),
                    camera_metadata=item.metadata,
                    # Persist the (now-validated) compliance fields — previously
                    # dropped entirely, which is how bulk-imported cameras ended
                    # up registered with no lawful basis or purpose.
                    lawful_basis=item.lawful_basis,
                    purpose=item.purpose,
                    notice_posted=item.notice_posted,
                )
                db.add(cam)
                inserted_cameras.append(cam)
            await db.flush()
            for cam in inserted_cameras:
                await db.refresh(cam)
    except IntegrityError as exc:
        log.error("bulk_upload.integrity_error", error=str(exc))
        raise HTTPException(
            status_code=409,
            detail="One or more slugs conflicted with existing records; retry — slugs are auto-generated with random suffixes so this is transient",
        )

    # ── Step 3: Register in MediaMTX ─────────────────────────────────────────
    enabled_cams = [c for c in inserted_cameras if c.enabled]
    if enabled_cams:
        await relay.register_cameras_bulk([
            {"slug": c.slug, "rtsp_url": c.rtsp_url, "sub_track": c.sub_track}
            for c in enabled_cams
        ])
        # Start recording each (best-effort; reconcile loop heals misses).
        if settings.nvr_sync_enabled:
            for c in enabled_cams:
                if c.recording:
                    await nvr_client.add_camera(c.slug, masks=c.privacy_masks)

    log.info("bulk_upload.ok", inserted=len(inserted_cameras))
    for i, cam in enumerate(inserted_cameras):
        results[i].slug = cam.slug

    return BulkUploadResponse(
        total=total,
        success_count=success_count,
        error_count=0,
        dry_run=False,
        results=results,
    )


# ─── POST /cameras/bulk  (JSON body) ──────────────────────────────────────────

class BulkJsonBody(BaseModel):
    cameras: list[dict[str, Any]]


@router.post("/bulk", response_model=BulkUploadResponse, status_code=200, dependencies=_can_manage)
async def bulk_upload_json(
    body: BulkJsonBody,
    dry_run: bool = Query(default=False, description="Validate without inserting"),
    lawful_basis: Optional[str] = Query(default=None, description="DPDP lawful basis applied to rows that omit their own"),
    purpose: Optional[str] = Query(default=None, description="DPDP purpose applied to rows that omit their own"),
    notice_posted: bool = Query(default=False, description="Mark notice/signage posted for the batch"),
    db: AsyncSession = Depends(get_db),
) -> BulkUploadResponse:
    """Bulk-register cameras from a JSON array body."""
    return await _process_bulk(body.cameras, dry_run, db, lawful_basis, purpose, notice_posted)


# ─── POST /cameras/bulk/csv  (CSV file upload OR parsed rows as JSON) ─────────
# The browser frontend parses CSV client-side and sends the rows as a JSON body;
# direct API callers may also POST a raw CSV file using multipart form-data.

@router.post("/bulk/csv", response_model=BulkUploadResponse, status_code=200, dependencies=_can_manage)
async def bulk_upload_csv(
    body: Optional[BulkJsonBody] = None,
    file: Optional[UploadFile] = File(default=None, description="CSV file: name,rtsp_url,slug"),
    dry_run: bool = Query(default=False, description="Validate without inserting"),
    lawful_basis: Optional[str] = Query(default=None, description="DPDP lawful basis applied to rows that omit their own"),
    purpose: Optional[str] = Query(default=None, description="DPDP purpose applied to rows that omit their own"),
    notice_posted: bool = Query(default=False, description="Mark notice/signage posted for the batch"),
    db: AsyncSession = Depends(get_db),
) -> BulkUploadResponse:
    """Bulk-register cameras from a CSV file upload or pre-parsed JSON rows."""
    if file is not None:
        content = await file.read()
        text_data = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text_data))
        raw_rows = [{k.strip(): v.strip() for k, v in row.items()} for row in reader]
    elif body is not None:
        raw_rows = body.cameras
    else:
        raise HTTPException(status_code=422, detail="Provide a CSV file or JSON body")
    return await _process_bulk(raw_rows, dry_run, db, lawful_basis, purpose, notice_posted)
