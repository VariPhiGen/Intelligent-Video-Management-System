"""Queries behind the event-integrations admin API (routers/event_integrations.py)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select

from ...models import (
    AlertRule,
    AnalyticsActivityType,
    Camera,
    EventDelivery,
    EventDestination,
    EventIntegrationSettings,
    EventOutbox,
    EventSubscription,
)


async def get(db, cls, ident):
    """One row of `cls` by primary key, or None."""
    return await db.get(cls, ident)


async def settings_row(db) -> Optional[EventIntegrationSettings]:
    return await db.get(EventIntegrationSettings, 1)


async def options(db):
    """(cameras with a slug, every rule, every activity type) for the pickers."""
    cameras = (await db.execute(select(Camera).where(Camera.slug.isnot(None)))).scalars().all()
    rules = (await db.execute(select(AlertRule))).scalars().all()
    acts = (await db.execute(select(AnalyticsActivityType))).scalars().all()
    return cameras, rules, acts


async def destinations(db) -> list[EventDestination]:
    return list((await db.execute(select(EventDestination).order_by(EventDestination.created_at))).scalars())


async def subscriptions(db) -> list[EventSubscription]:
    return list((await db.execute(select(EventSubscription).order_by(EventSubscription.created_at))).scalars())


async def delivery_counts_since(db, destination_id: uuid.UUID, since: datetime) -> list[tuple[str, int]]:
    """(state, deliveries) to one destination created at/after `since`."""
    return list((await db.execute(select(EventDelivery.state, func.count()).where(
        EventDelivery.destination_id == destination_id,
        EventDelivery.created_at >= since).group_by(EventDelivery.state))).all())


async def queued_count(db, destination_id: uuid.UUID) -> int:
    return (await db.execute(select(func.count()).select_from(EventDelivery).where(
        EventDelivery.destination_id == destination_id,
        EventDelivery.state.in_(['pending', 'sending', 'retrying'])))).scalar()


async def deliveries(db, *, destination: Optional[uuid.UUID], state: Optional[str],
                     before: Optional[int], limit: int):
    """(delivery, outbox row, destination name), newest first, up to `limit` rows."""
    q = (select(EventDelivery, EventOutbox, EventDestination.name)
         .join(EventOutbox, EventDelivery.outbox_seq == EventOutbox.seq)
         .join(EventDestination, EventDelivery.destination_id == EventDestination.id))
    if destination:
        q = q.where(EventDelivery.destination_id == destination)
    if state:
        q = q.where(EventDelivery.state == state)
    if before is not None:
        q = q.where(EventDelivery.id < before)
    return list((await db.execute(q.order_by(EventDelivery.id.desc()).limit(limit))).all())


async def delivery_for_update(db, delivery_id: int) -> Optional[EventDelivery]:
    """The delivery row, locked for this transaction."""
    return (await db.execute(
        select(EventDelivery).where(EventDelivery.id == delivery_id).with_for_update())).scalar_one_or_none()
