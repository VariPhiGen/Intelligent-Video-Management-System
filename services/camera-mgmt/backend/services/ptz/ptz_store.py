"""PTZ queries for routers/ptz.py: presets, archived views, the fleet page,
settings, and the calibration queue's camera lookups.

Several of the router's background steps open their own session
(AsyncSessionLocal) and pass it in; nothing here commits.
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Camera, PtzPreset, PtzSettings, PtzViewArchive


# ── Cameras ──────────────────────────────────────────────────────────────────

async def camera(db: AsyncSession, camera_id: uuid.UUID) -> Camera:
    """The camera row; raises if it is gone (callers hold an id they just read)."""
    return (await db.execute(select(Camera).where(Camera.id == camera_id))).scalar_one()


async def camera_or_none(db: AsyncSession, camera_id: uuid.UUID) -> Optional[Camera]:
    return (await db.execute(select(Camera).where(Camera.id == camera_id))).scalar_one_or_none()


async def capabilities(db: AsyncSession, camera_id: uuid.UUID) -> Optional[dict]:
    return (await db.execute(select(Camera.ptz_capabilities).where(Camera.id == camera_id))).scalar_one()


async def cameras_by_name(db: AsyncSession) -> list[Camera]:
    """Every camera row, by name (the PTZ fleet page filters to PTZ-capable)."""
    return list((await db.execute(select(Camera).order_by(Camera.name))).scalars().all())


async def cameras_in(db: AsyncSession, ids: list[uuid.UUID]) -> list[Camera]:
    return list((await db.execute(select(Camera).where(Camera.id.in_(ids)))).scalars().all())


async def slugs_for(db: AsyncSession, ids: list[uuid.UUID]) -> list[tuple[uuid.UUID, str]]:
    return list((await db.execute(select(Camera.id, Camera.slug).where(Camera.id.in_(ids)))).all())


async def camera_names(db: AsyncSession, ids: Optional[list] = None) -> list[tuple[uuid.UUID, str]]:
    """(id, name) for these cameras, or for every camera when `ids` is empty."""
    q = select(Camera.id, Camera.name)
    if ids:
        q = q.where(Camera.id.in_(ids))
    return list((await db.execute(q)).all())


# ── Presets ──────────────────────────────────────────────────────────────────

async def preset(db: AsyncSession, camera_id: uuid.UUID, token: str) -> Optional[PtzPreset]:
    return (await db.execute(select(PtzPreset).where(PtzPreset.camera_id == camera_id,
                                                     PtzPreset.token == token))).scalar_one_or_none()


async def home_preset(db: AsyncSession, camera_id: uuid.UUID) -> Optional[PtzPreset]:
    return (await db.execute(select(PtzPreset).where(PtzPreset.camera_id == camera_id, PtzPreset.is_home.is_(True))
                             .limit(1))).scalar_one_or_none()


async def clear_home_except(db: AsyncSession, camera_id: uuid.UUID, token: str) -> None:
    """Unmark Home on every other preset of the camera (one Home per camera)."""
    await db.execute(update(PtzPreset).where(PtzPreset.camera_id == camera_id, PtzPreset.token != token)
                     .values(is_home=False))


async def preset_counts(db: AsyncSession, camera_ids: list[uuid.UUID], *, missing: bool) -> dict:
    """camera_id -> number of presets that are (missing=True) / are not missing on the camera."""
    return dict((await db.execute(select(PtzPreset.camera_id, func.count()).where(
        PtzPreset.camera_id.in_(camera_ids), PtzPreset.missing_on_camera.is_(missing))
        .group_by(PtzPreset.camera_id))).all())


# ── Archived views ───────────────────────────────────────────────────────────

async def archive(db: AsyncSession, archive_id: uuid.UUID) -> Optional[PtzViewArchive]:
    return await db.get(PtzViewArchive, archive_id)


async def archives_for(db: AsyncSession, camera_id: uuid.UUID) -> list[PtzViewArchive]:
    """A camera's deleted presets' views, newest first."""
    return list((await db.execute(select(PtzViewArchive).where(PtzViewArchive.camera_id == camera_id)
                                  .order_by(PtzViewArchive.archived_at.desc()))).scalars().all())


# ── Settings ─────────────────────────────────────────────────────────────────

async def settings_row(db: AsyncSession) -> Optional[PtzSettings]:
    return await db.get(PtzSettings, 1)


async def relation_size(db: AsyncSession, table: str) -> int:
    """On-disk size of a table in bytes. Raises if the table does not exist."""
    params: dict[str, Any] = {"t": table}
    return int((await db.execute(text("SELECT pg_total_relation_size(CAST(:t AS regclass))"),
                                 params)).scalar() or 0)
