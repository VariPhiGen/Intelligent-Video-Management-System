"""ONVIF device settings: credentials, encoder, imaging, OSD, reboot and
clock sync.

Split out of routers/cameras.py, whose helpers it shares; mounted beside it
in main.py under the same prefix and authentication.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..crypto import decrypt, encrypt
from ..db import get_db
from ..models import (
    Camera,
    EncoderUpdateBody,
    ImagingUpdateBody,
    OnvifCredentialsBody,
    OsdUpdateBody,
    onvif_host,
)
from ..security import get_principal
from backend.services import audit as audit_svc, health as health_svc, relay
from backend.services.onvif import onvif_device, onvif_media, onvif_ptz
from .cameras import _can_manage, _get_camera_or_404, _onvif_verified

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/cameras", tags=["cameras"])


# ── ONVIF stream settings (bitrate / fps / resolution / GOP) ─────────────────

def _onvif_target_or_409(camera: Camera) -> tuple[str, int, str, str]:
    if not _onvif_verified(camera):
        raise HTTPException(
            status_code=409,
            detail="No ONVIF connection details for this camera — enter its "
                   "credentials, and the camera's own IP, in the Maintenance tab "
                   "(ONVIF credentials)",
        )
    user = decrypt(camera.enc_username)
    password = decrypt(camera.enc_password)
    if not user or password is None:
        raise HTTPException(
            status_code=409,
            detail="Stored camera credentials cannot be decrypted "
                   "(DISCOVERY_SECRET_KEY changed?) — re-enter them in the "
                   "Maintenance tab (ONVIF credentials)",
        )
    return onvif_host(camera.ip, camera.onvif_use_https), camera.onvif_port, user, password


@router.put("/{camera_id}/onvif-credentials", dependencies=_can_manage)
async def set_onvif_credentials(
    camera_id: uuid.UUID,
    body: OnvifCredentialsBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """(Re-)enter a registered camera's ONVIF credentials in place.

    This is the recovery path when stored credentials are missing or no longer
    decrypt (e.g. DISCOVERY_SECRET_KEY rotated), and the bootstrap for cameras
    added manually/by bulk import that never had ONVIF details. It also repairs
    the device ADDRESS (`ip`), which is the other half of the same failure: a
    camera registered by a re-published URL carries the re-publisher's host, so
    there is nothing to authenticate against until the address is corrected.
    Both are verified against the device (GetDeviceInformation) BEFORE being
    stored, so a typo can't clobber working state.
    """
    camera = await _get_camera_or_404(camera_id, db)
    # `body.ip` is how a wrong or missing address is repaired: a camera
    # registered by a relay's re-published URL carries the RELAY's host here, and
    # no credential will ever verify against it. Whatever address we end up
    # dialling is the one stored — but only after the device answers on it.
    ip = body.ip or camera.ip
    if not ip:
        raise HTTPException(
            status_code=409,
            detail="Camera has no device address on record — enter the camera's "
                   "own IP here (its ONVIF address), or fix its RTSP URL",
        )
    port = body.onvif_port or camera.onvif_port
    if not port:
        raise HTTPException(
            status_code=422,
            detail="No ONVIF port known for this camera — specify one (80 is the most common)",
        )
    use_https = body.onvif_use_https if body.onvif_use_https is not None else bool(camera.onvif_use_https)
    # The address being VERIFIED is the repaired one (`ip`), wrapped for ONVIF-over-HTTPS when asked —
    # not camera.ip, or an IP repair would be verified against the old, wrong address.
    host = onvif_host(ip, use_https)

    try:
        info = await onvif_device.verify_device(host, port, body.username, body.password)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))

    # What the save changes besides the credentials, for the audit row. The
    # credentials themselves are always re-entered and never recorded.
    changed = ["credentials"] + [
        name for name, before, after in (
            ("ip", camera.ip, ip),
            ("onvif_port", camera.onvif_port, port),
            ("onvif_use_https", bool(camera.onvif_use_https), use_https),
        ) if before != after
    ]

    camera.enc_username = encrypt(body.username)
    camera.enc_password = encrypt(body.password)
    camera.ip = ip
    camera.onvif_port = port
    camera.onvif_use_https = use_https
    camera.vendor = info.get("vendor") or camera.vendor
    camera.model = info.get("model") or camera.model
    camera.firmware = info.get("firmware") or camera.firmware

    # We are already authenticated against the device on a round trip the
    # operator is waiting out — the cheapest honest moment to learn whether this
    # camera pans. Best-effort: a camera that answers GetDeviceInformation but
    # not GetCapabilities is still a working camera, and failing the credential
    # save over a PTZ probe would be absurd. NULL just means "ask again later",
    # which routers/ptz.py does on first use.
    try:
        caps = await onvif_ptz.probe(host, port, body.username, body.password)
        caps["probed_at"] = datetime.now(timezone.utc).isoformat()
        camera.ptz_capabilities = caps
    except onvif_media.OnvifError as exc:
        log.info("onvif_credentials.ptz_probe_skipped", slug=camera.slug, error=str(exc))

    await db.commit()

    log.info("onvif_credentials.updated", slug=camera.slug, ip=ip, port=port, use_https=use_https,
             vendor=info.get("vendor"), model=info.get("model"),
             ptz=(camera.ptz_capabilities or {}).get("supported"))
    await audit_svc.record(
        request, await get_principal(request), "camera.config_changed",
        target=camera.slug,
        detail={"section": "onvif_credentials", "changed": changed, "ip": ip,
                "onvif_port": port, "onvif_use_https": use_https},
    )
    return {
        "status": "verified", **info, "ip": ip, "onvif_port": port, "onvif_use_https": use_https,
        "ptz_capable": (camera.ptz_capabilities or {}).get("supported") is True,
    }


@router.get("/{camera_id}/encoder")
async def get_encoder_settings(
    camera_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Current video encoder configuration per media profile (Main/Sub stream),
    plus the camera-reported option ranges to build the edit form from."""
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    try:
        profiles = await onvif_media.get_encoder_settings(ip, port, user, password)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    return {"camera_id": str(camera.id), "slug": camera.slug, "profiles": profiles}


@router.put("/{camera_id}/encoder/{config_token}", dependencies=_can_manage)
async def update_encoder_settings(
    camera_id: uuid.UUID,
    config_token: str,
    body: EncoderUpdateBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Apply stream-setting changes to one encoder configuration on the camera.

    Most cameras restart the affected RTSP stream when settings change, so the
    relay path is force-reconnected afterwards and a fast health check follows.
    """
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="No changes provided")

    try:
        await onvif_media.set_encoder_settings(ip, port, user, password, config_token, changes)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    log.info("encoder.update.ok", slug=camera.slug, token=config_token, changes=changes)

    # The camera usually drops the stream to apply encoder changes — cycle the
    # relay path now instead of waiting out a health-monitor backoff window.
    if camera.enabled:
        try:
            await relay.force_reconnect(camera.slug, camera.rtsp_url)
        except Exception as exc:  # noqa: BLE001 — monitor heals it on next poll
            log.warning("encoder.update.reconnect_failed", slug=camera.slug, error=str(exc))
        asyncio.create_task(health_svc.check_camera_soon(camera.id))

    # Best-effort read-back so the UI can show what the camera actually kept
    # (vendors clamp out-of-range values silently instead of erroring).
    profile = None
    try:
        for p in await onvif_media.get_encoder_settings(ip, port, user, password):
            if p.get("config_token") == config_token:
                profile = p
                break
    except onvif_media.OnvifError:
        pass
    await audit_svc.record(
        request, await get_principal(request), "camera.config_changed",
        target=camera.slug, detail={"section": "encoder", "token": config_token, "changes": changes},
    )
    return {"status": "applied", "profile": profile}


# ── ONVIF imaging (brightness / day-night / WDR / exposure / WB) ─────────────

@router.get("/{camera_id}/imaging")
async def get_imaging_settings(
    camera_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Current imaging settings + camera-reported option ranges, one block per
    video source (almost always exactly one)."""
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    try:
        sources = await onvif_device.get_imaging(ip, port, user, password)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    return {"camera_id": str(camera.id), "sources": sources}


@router.put("/{camera_id}/imaging/{source_token}", dependencies=_can_manage)
async def update_imaging_settings(
    camera_id: uuid.UUID,
    source_token: str,
    body: ImagingUpdateBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Apply imaging changes. Unlike encoder changes the stream keeps running —
    no relay reconnect needed; the picture just updates."""
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="No changes provided")
    try:
        await onvif_device.set_imaging(ip, port, user, password, source_token, changes)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    log.info("imaging.update.ok", slug=camera.slug, source=source_token, changes=changes)

    source = None
    try:  # read-back: cameras clamp silently
        for s in await onvif_device.get_imaging(ip, port, user, password):
            if s.get("source_token") == source_token:
                source = s
                break
    except onvif_media.OnvifError:
        pass
    await audit_svc.record(
        request, await get_principal(request), "camera.config_changed",
        target=camera.slug, detail={"section": "imaging", "source": source_token, "changes": changes},
    )
    return {"status": "applied", "source": source}


# ── ONVIF OSD (burned-in text / timestamp overlays) ──────────────────────────

@router.get("/{camera_id}/osd")
async def get_osd_settings(
    camera_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    try:
        osds = await onvif_device.get_osds(ip, port, user, password)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    return {"camera_id": str(camera.id), "osds": osds}


@router.put("/{camera_id}/osd/{osd_token}", dependencies=_can_manage)
async def update_osd_settings(
    camera_id: uuid.UUID,
    osd_token: str,
    body: OsdUpdateBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="No changes provided")
    try:
        await onvif_device.set_osd(ip, port, user, password, osd_token, changes)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    log.info("osd.update.ok", slug=camera.slug, token=osd_token, changes=changes)

    osd = None
    try:
        for o in await onvif_device.get_osds(ip, port, user, password):
            if o.get("token") == osd_token:
                osd = o
                break
    except onvif_media.OnvifError:
        pass
    await audit_svc.record(
        request, await get_principal(request), "camera.config_changed",
        target=camera.slug, detail={"section": "osd", "token": osd_token, "changes": changes},
    )
    return {"status": "applied", "osd": osd}


# ── ONVIF maintenance: reboot + clock sync ────────────────────────────────────

@router.post("/{camera_id}/onvif-reboot", dependencies=_can_manage)
async def reboot_camera(
    camera_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Remote power-cycle via ONVIF SystemReboot. The stream drops for the
    camera's boot time (typically 30–90 s); the health monitor's backoff
    reconnect brings the relay back automatically."""
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    try:
        result = await onvif_device.reboot(ip, port, user, password)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    log.warning("camera.reboot.requested", slug=camera.slug, ip=ip)
    # It power-cycles a real device and drops its recording for a minute or
    # two, so who asked is evidence. "Requested": the camera accepted the
    # command; whether it came back is the health monitor's to report.
    await audit_svc.record(
        request, await get_principal(request), "camera.reboot_requested",
        target=camera.slug,
    )
    return result


@router.post("/{camera_id}/sync-time", dependencies=_can_manage)
async def sync_camera_time(
    camera_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Set the camera's UTC clock to this server's time (timezone/DST on the
    camera are preserved). Fixes OSD timestamp drift and the WS-Security
    clock-skew auth failures that plague ONVIF."""
    camera = await _get_camera_or_404(camera_id, db)
    ip, port, user, password = _onvif_target_or_409(camera)
    try:
        result = await onvif_device.sync_time(ip, port, user, password)
    except onvif_media.OnvifError as exc:
        raise HTTPException(status_code=409 if exc.auth else 502, detail=str(exc))
    log.info("camera.time_synced", slug=camera.slug,
             skew_before=result.get("skew_before_seconds"))
    # Moving a camera's clock moves the timestamps burned into its footage, so
    # the skew it had is recorded alongside who corrected it.
    await audit_svc.record(
        request, await get_principal(request), "camera.time_synced",
        target=camera.slug,
        detail={"skew_before_seconds": result.get("skew_before_seconds")},
    )
    return result
