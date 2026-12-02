"""Playback bookmark queries (routers/bookmarks.py)."""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import select

from ..models import PlaybackBookmark


async def for_owner(db, owner: str, camera_slug: str, *, limit: int) -> list[PlaybackBookmark]:
    """One user's bookmarks on one camera, in timeline order."""
    return list((await db.execute(select(PlaybackBookmark).where(
        PlaybackBookmark.owner == owner, PlaybackBookmark.camera_slug == camera_slug
    ).order_by(PlaybackBookmark.at_epoch).limit(limit))).scalars().all())


async def get(db, bookmark_id: uuid.UUID) -> Optional[PlaybackBookmark]:
    return await db.get(PlaybackBookmark, bookmark_id)
