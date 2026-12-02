"""Data access for the event feed (routers/event_feed.py)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select

from ...models import EventIntegrationSettings, EventOutbox


async def settings_row(db) -> Optional[EventIntegrationSettings]:
    return await db.get(EventIntegrationSettings, 1)


async def oldest_seq(db) -> Optional[int]:
    """The lowest feed_seq still retained, or None when the outbox is empty."""
    return (await db.execute(select(func.min(EventOutbox.feed_seq)))).scalar()


async def window(db, after: int, limit: int) -> list[EventOutbox]:
    """Up to `limit` outbox rows after the cursor, in commit (feed_seq) order."""
    return list((await db.execute(
        select(EventOutbox).where(EventOutbox.feed_seq > after)
        .order_by(EventOutbox.feed_seq).limit(limit))).scalars().all())
