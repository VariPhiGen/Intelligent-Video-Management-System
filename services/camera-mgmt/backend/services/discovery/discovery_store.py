"""Camera-row queries behind device discovery (routers/discovery.py)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import select

from backend.models import Camera


async def device(db, device_id: uuid.UUID) -> Optional[Camera]:
    row = await db.execute(select(Camera).where(Camera.id == device_id))
    return row.scalar_one_or_none()


async def scanned_since(db, since: datetime, *, stage: Optional[str]) -> list[Camera]:
    """Rows the current scan touched (at/after `since`), by IP, optionally one stage."""
    stmt = (
        select(Camera)
        .where(Camera.ip.is_not(None), Camera.last_scanned_at >= since)
        .order_by(Camera.ip)
    )
    if stage:
        stmt = stmt.where(Camera.stage == stage)
    return list((await db.execute(stmt)).scalars().all())


async def stream_owner_name(db, rtsp_url: str) -> Optional[str]:
    """The name of the camera already using this RTSP URL, if any."""
    return (await db.execute(
        select(Camera.name).where(Camera.rtsp_url == rtsp_url)
    )).scalar_one_or_none()


async def on_host(db, host: str) -> list[Camera]:
    return list((await db.execute(select(Camera).where(Camera.ip == host))).scalars().all())
