"""Sitemap, map-pin and camera-registration queries (routers/sitemaps.py,
routers/registration.py)."""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Optional

from sqlalchemy import delete, func, select

from ..models import CameraRegistration, Peripheral, Sitemap, SitemapHaPlacement


# ── Sitemaps ─────────────────────────────────────────────────────────────────

async def get(db, sitemap_id: int) -> Optional[Sitemap]:
    return (await db.execute(select(Sitemap).where(Sitemap.id == sitemap_id))).scalars().first()


async def all_by_name(db) -> list[Sitemap]:
    return list((await db.execute(select(Sitemap).order_by(Sitemap.name.asc()))).scalars().all())


async def named(db, name: str, exclude_id: int | None = None) -> Optional[Sitemap]:
    """A sitemap with this name, case-insensitively (optionally not `exclude_id`)."""
    q = select(Sitemap).where(func.lower(Sitemap.name) == name.strip().lower())
    if exclude_id is not None:
        q = q.where(Sitemap.id != exclude_id)
    return (await db.execute(q)).scalars().first()


# ── Home Assistant pins ──────────────────────────────────────────────────────

async def ha_pins(db, sitemap_ids: list[int]) -> list[tuple[int, str, float, float]]:
    """(sitemap_id, peripheral slug, x, y) for every pin on these sitemaps."""
    return list((await db.execute(
        select(SitemapHaPlacement.sitemap_id, Peripheral.slug,
               SitemapHaPlacement.x, SitemapHaPlacement.y)
        .join(Peripheral, Peripheral.id == SitemapHaPlacement.peripheral_id)
        .where(SitemapHaPlacement.sitemap_id.in_(sitemap_ids))
        .order_by(Peripheral.name.asc())
    )).all())


async def peripheral_ids(db, slugs: Iterable[str]) -> list[tuple[str, int]]:
    """(slug, id) for whichever of these peripheral slugs exist."""
    return list((await db.execute(
        select(Peripheral.slug, Peripheral.id).where(Peripheral.slug.in_(list(slugs)))
    )).all())


async def ha_pin_count(db, sitemap_id: int) -> int:
    return (await db.execute(
        select(func.count()).select_from(SitemapHaPlacement)
        .where(SitemapHaPlacement.sitemap_id == sitemap_id)
    )).scalar_one()


async def clear_ha_pins(db, sitemap_id: int) -> None:
    """Delete every pin on the sitemap (in the caller's transaction)."""
    await db.execute(
        delete(SitemapHaPlacement).where(SitemapHaPlacement.sitemap_id == sitemap_id)
    )


# ── Camera registrations ─────────────────────────────────────────────────────

async def registrations_for_camera(db, camera_id: uuid.UUID) -> list[CameraRegistration]:
    return list((await db.execute(
        select(CameraRegistration)
        .where(CameraRegistration.camera_id == camera_id)
        .order_by(CameraRegistration.sitemap_id, CameraRegistration.preset_token)
    )).scalars().all())


async def registrations_on_plan(db, sitemap_id: int) -> list[CameraRegistration]:
    return list((await db.execute(
        select(CameraRegistration)
        .where(CameraRegistration.sitemap_id == sitemap_id)
        .order_by(CameraRegistration.camera_id, CameraRegistration.preset_token)
    )).scalars().all())


async def registration(db, camera_id: uuid.UUID, sitemap_id: int,
                       preset_token: Optional[str]) -> Optional[CameraRegistration]:
    """The registration for this camera, plan and view, if one exists."""
    return (await db.execute(
        select(CameraRegistration).where(
            CameraRegistration.camera_id == camera_id,
            CameraRegistration.sitemap_id == sitemap_id,
            CameraRegistration.preset_token == preset_token,
        )
    )).scalars().first()


async def camera_registration(db, registration_id, camera_id: uuid.UUID) -> Optional[CameraRegistration]:
    """A registration by id, only if it belongs to this camera."""
    return (await db.execute(
        select(CameraRegistration).where(
            CameraRegistration.id == registration_id,
            CameraRegistration.camera_id == camera_id,
        )
    )).scalars().first()


async def delete_registration(db, registration_id) -> None:
    await db.execute(delete(CameraRegistration).where(CameraRegistration.id == registration_id))
