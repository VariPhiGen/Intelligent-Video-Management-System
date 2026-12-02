"""Label-class queries (routers/label_classes.py)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select

from ..models import Annotation, LabelClass


async def get(db, key: str) -> Optional[LabelClass]:
    return await db.get(LabelClass, key)


async def usage_counts(db) -> list[tuple[str, int]]:
    """(class key, annotations naming it) for every key in use."""
    rows = await db.execute(
        select(Annotation.class_key, func.count())
        .group_by(Annotation.class_key))
    return list(rows.all())


async def usage(db, key: str) -> int:
    """How many annotations name this class."""
    return await db.scalar(
        select(func.count()).select_from(Annotation)
        .where(Annotation.class_key == key))


async def all_ordered(db) -> list[LabelClass]:
    return list((await db.execute(
        select(LabelClass).order_by(LabelClass.sort_order, LabelClass.key))
    ).scalars().all())


async def active_ordered(db) -> list[LabelClass]:
    return list((await db.execute(
        select(LabelClass).where(LabelClass.active.is_(True))
        .order_by(LabelClass.sort_order, LabelClass.key))).scalars().all())
