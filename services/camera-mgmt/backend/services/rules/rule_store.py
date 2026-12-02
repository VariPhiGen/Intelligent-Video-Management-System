"""Automation-rule queries (routers/rules.py). Evaluation is services/rules/rules.py."""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import func, select

from backend.models import AlertRule


async def get(db, rule_id: uuid.UUID) -> Optional[AlertRule]:
    return await db.get(AlertRule, rule_id)


async def named(db, name: str, exclude: uuid.UUID | None = None) -> Optional[AlertRule]:
    """A rule with this name, case-insensitively (optionally not `exclude`)."""
    q = select(AlertRule).where(func.lower(AlertRule.name) == name.strip().lower())
    if exclude is not None:
        q = q.where(AlertRule.id != exclude)
    return (await db.execute(q)).scalars().first()


async def all_by_name(db) -> list[AlertRule]:
    return list((await db.execute(
        select(AlertRule).order_by(AlertRule.name.asc())
    )).scalars().all())
