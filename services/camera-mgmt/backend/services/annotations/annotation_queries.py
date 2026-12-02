"""Annotation index queries for routers/annotations.py.

(services/annotations/annotation_store.py is the reconcile pass against the NVR's files;
this is just reading and looking up rows.)
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select

from ...models import Annotation, LabelClass


async def get(db, annotation_id: uuid.UUID) -> Optional[Annotation]:
    return await db.get(Annotation, annotation_id)


async def label_class(db, key: str) -> Optional[LabelClass]:
    return await db.get(LabelClass, key)


async def facets(db) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """(per-class counts, per-camera counts ordered by slug)."""
    by_class_rows = await db.execute(
        select(Annotation.class_key, func.count())
        .group_by(Annotation.class_key))
    by_class = list(by_class_rows.all())
    by_camera_rows = await db.execute(
        select(Annotation.camera_slug, func.count())
        .group_by(Annotation.camera_slug)
        .order_by(Annotation.camera_slug))
    return by_class, list(by_camera_rows.all())


async def search(db, *, camera: Optional[str], class_key: Optional[str],
                 dataset_id: Optional[int], from_: Optional[datetime],
                 to: Optional[datetime], limit: int, offset: int):
    """(total matching, one newest-first page)."""
    where = []
    if camera:
        where.append(Annotation.camera_slug == camera)
    if class_key:
        where.append(Annotation.class_key == class_key)
    if dataset_id is not None:
        where.append(Annotation.dataset_id == dataset_id)
    if from_:
        where.append(Annotation.captured_at >= from_)
    if to:
        where.append(Annotation.captured_at <= to)

    total = await db.scalar(
        select(func.count()).select_from(Annotation).where(*where))
    rows = (await db.execute(
        select(Annotation).where(*where)
        .order_by(Annotation.captured_at.desc())
        .limit(limit).offset(offset))).scalars().all()
    return total, rows
