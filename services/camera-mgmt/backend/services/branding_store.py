"""The branding singleton (id=1). Data access for routers/branding.py."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Branding


async def row(db: AsyncSession) -> Optional[Branding]:
    """The saved branding row, or None while the defaults apply."""
    return (await db.execute(select(Branding).where(Branding.id == 1))).scalars().first()
