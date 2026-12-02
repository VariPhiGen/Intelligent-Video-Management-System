"""Camera lookups shared by the routers.

Routers do not build SQL (tests/test_router_data_access.py); the queries more
than one of them needs live here. Each keeps the exact statement and result
accessor its callers used, so behaviour — and the test fakes that answer by
statement — are unchanged.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Camera, CameraStage

_REGISTERED = CameraStage.REGISTERED.value


async def registered_by_slug(db: AsyncSession, slug: str) -> Optional[Camera]:
    """The registered camera with this slug, or None."""
    return (await db.execute(
        select(Camera).where(Camera.slug == slug, Camera.stage == _REGISTERED)
    )).scalars().first()


async def by_slug(db: AsyncSession, slug: str) -> Optional[Camera]:
    """The camera with this slug at any stage, or None."""
    return (await db.execute(select(Camera).where(Camera.slug == slug))).scalars().first()


async def registered_by_slugs(db: AsyncSession, slugs: Iterable[str]) -> list[Camera]:
    """Registered cameras among these slugs (unknown slugs are simply absent)."""
    return list((await db.execute(
        select(Camera).where(Camera.slug.in_(slugs), Camera.stage == _REGISTERED)
    )).scalars().all())


async def registered_by_id(db: AsyncSession, camera_id: uuid.UUID) -> Optional[Camera]:
    """The registered camera with this id, or None."""
    return (await db.execute(
        select(Camera).where(Camera.id == camera_id, Camera.stage == _REGISTERED)
    )).scalars().first()


async def by_id(db: AsyncSession, camera_id: uuid.UUID) -> Optional[Camera]:
    """The camera with this id at any stage, or None."""
    return (await db.execute(select(Camera).where(Camera.id == camera_id))).scalars().first()


async def every(db: AsyncSession) -> list[Camera]:
    """Every camera row, whatever its stage."""
    return list((await db.execute(select(Camera))).scalars().all())


async def all_registered(db: AsyncSession, *, order_by_name: bool = False) -> list[Camera]:
    """Every registered camera, optionally ordered by name."""
    q = select(Camera).where(Camera.stage == _REGISTERED)
    if order_by_name:
        q = q.order_by(Camera.name)
    return list((await db.execute(q)).scalars().all())


# ── routers/cameras.py ───────────────────────────────────────────────────────

async def get_registered(db: AsyncSession, camera_id: uuid.UUID) -> Optional[Camera]:
    """The camera API's own lookup. Registered rows only: discovery staging rows
    share the table but are not cameras yet (they live under /api/discovery)."""
    result = await db.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.stage == CameraStage.REGISTERED.value,
        )
    )
    return result.scalar_one_or_none()


async def lock_row(db: AsyncSession, camera_id: uuid.UUID) -> None:
    """Hold this camera's row until the transaction ends (SELECT … FOR UPDATE).

    Taken BEFORE the camera is loaded, so the load sees the latest committed
    row and two saves that each check the other's field (recording vs. AI
    activities, services/recording_guard.py) run one after the other instead
    of both passing their check. A missing camera locks nothing; the lookup
    that follows answers 404.
    """
    await db.execute(select(Camera.id).where(Camera.id == camera_id).with_for_update())


async def preset_activity_count(db: AsyncSession, camera_id: uuid.UUID) -> int:
    """How many activities this camera's PTZ presets hold, all presets together."""
    from ..models import PtzPreset
    from .recording_guard import activity_count

    configs = (await db.execute(
        select(PtzPreset.analytics_config).where(
            PtzPreset.camera_id == camera_id,
            PtzPreset.analytics_config.isnot(None)))).scalars().all()
    return sum(activity_count(c) for c in configs)


async def try_slug_lock(db: AsyncSession, slug: str) -> bool:
    """Take a transaction-scoped advisory lock on this slug, without waiting."""
    lock_key = hash(slug) & 0x7FFFFFFF  # positive 32-bit int
    row = await db.execute(text(f"SELECT pg_try_advisory_xact_lock({lock_key})"))
    return bool(row.scalar())


async def slug_taken(db: AsyncSession, slug: str) -> bool:
    """Whether any camera row (at any stage) already has this slug."""
    exists = await db.execute(select(Camera.id).where(Camera.slug == slug))
    return exists.scalar_one_or_none() is not None


async def page(db: AsyncSession, *, enabled: Optional[bool], skip: int, limit: int) -> list[Camera]:
    """Registered cameras, newest first, optionally only enabled / disabled ones."""
    stmt = (
        select(Camera)
        .where(Camera.stage == CameraStage.REGISTERED.value)
        .order_by(Camera.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    if enabled is not None:
        stmt = stmt.where(Camera.enabled.is_(enabled))
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def for_export(db: AsyncSession, ids: Optional[list[uuid.UUID]]) -> list[Camera]:
    """Registered cameras by name (nulls last); only `ids` when given."""
    stmt = select(Camera).where(Camera.stage == CameraStage.REGISTERED.value)
    if ids is not None:
        stmt = stmt.where(Camera.id.in_(ids))
    return list((await db.execute(stmt.order_by(Camera.name.asc().nulls_last()))).scalars().all())


async def enabled_registered(db: AsyncSession) -> list[Camera]:
    """Registered, enabled cameras — what an analytics pipeline should hold."""
    result = await db.execute(
        select(Camera).where(
            Camera.stage == CameraStage.REGISTERED.value,
            Camera.enabled.is_(True),
        )
    )
    return list(result.scalars())

