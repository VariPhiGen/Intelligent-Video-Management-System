"""Alert queries for routers/alerts.py."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import select

from backend.models import Alert


async def get(db, alert_id: uuid.UUID) -> Optional[Alert]:
    return await db.get(Alert, alert_id)


async def recent(db, *, state: Optional[str], since: Optional[datetime],
                 camera_id: Optional[uuid.UUID], limit: int) -> list[Alert]:
    """Newest first, narrowed by whichever filters are given."""
    q = select(Alert).order_by(Alert.triggered_at.desc()).limit(limit)
    if state:
        q = q.where(Alert.state == state)
    if since:
        q = q.where(Alert.triggered_at >= since)
    if camera_id is not None:
        q = q.where(Alert.camera_id == camera_id)
    return list((await db.execute(q)).scalars().all())
