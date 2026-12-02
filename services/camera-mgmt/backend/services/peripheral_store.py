"""Peripheral, binding and map-placement queries (routers/peripherals.py,
routers/homeassistant.py)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select

from ..models import Peripheral, PeripheralBinding, SitemapHaPlacement


async def all_bindings(db) -> list[PeripheralBinding]:
    return list((await db.execute(select(PeripheralBinding))).scalars().all())


async def binding_for(db, peripheral_id: int) -> Optional[PeripheralBinding]:
    return (await db.execute(
        select(PeripheralBinding)
        .where(PeripheralBinding.peripheral_id == peripheral_id)
    )).scalars().first()


async def ha_bound(db) -> list[tuple[str, str]]:
    """(entity_id, peripheral slug) for every Home Assistant binding."""
    return list((await db.execute(
        select(PeripheralBinding.address, Peripheral.slug)
        .join(Peripheral, Peripheral.id == PeripheralBinding.peripheral_id)
        .where(PeripheralBinding.driver == "homeassistant"))).all())


async def placement_counts(db) -> list[tuple[int, int]]:
    """(peripheral_id, number of map pins) for every placed peripheral."""
    return list((await db.execute(
        select(SitemapHaPlacement.peripheral_id, func.count())
        .group_by(SitemapHaPlacement.peripheral_id)
    )).all())


async def placement_count(db, peripheral_id: int) -> int:
    return (await db.execute(
        select(func.count()).select_from(SitemapHaPlacement)
        .where(SitemapHaPlacement.peripheral_id == peripheral_id)
    )).scalar_one()


async def by_slug(db, slug: str) -> Optional[Peripheral]:
    return (await db.execute(
        select(Peripheral).where(Peripheral.slug == slug)
    )).scalars().first()


async def named(db, name: str, exclude_id: int | None = None) -> Optional[Peripheral]:
    """A peripheral with this name, case-insensitively (optionally not `exclude_id`)."""
    q = select(Peripheral).where(func.lower(Peripheral.name) == name.strip().lower())
    if exclude_id is not None:
        q = q.where(Peripheral.id != exclude_id)
    return (await db.execute(q)).scalars().first()


async def name_taken(db, name: str) -> bool:
    """Whether any peripheral already has this name, case-insensitively."""
    return (await db.execute(select(Peripheral.id).where(
        func.lower(Peripheral.name) == name.lower()))).first() is not None


async def all_by_category(db) -> list[Peripheral]:
    return list((await db.execute(
        select(Peripheral).order_by(Peripheral.category.asc(), Peripheral.name.asc())
    )).scalars().all())
