"""Dataset queries (routers/datasets.py)."""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import select

from ...models import Camera, Dataset, PtzPreset


async def get(db, dataset_id: int) -> Optional[Dataset]:
    return await db.get(Dataset, dataset_id)


async def newest_first(db) -> list[Dataset]:
    return list((await db.execute(
        select(Dataset).order_by(Dataset.created_at.desc())
    )).scalars().all())


async def model_in_use(db, model_id: str) -> bool:
    """Whether any dataset filters on this detection model."""
    return (await db.execute(
        select(Dataset.id).where(Dataset.model_id == model_id).limit(1))).first() is not None


async def camera(db, camera_slug: str) -> Optional[Camera]:
    """The camera with this slug at any stage (a dataset can outlive registration)."""
    return (await db.execute(select(Camera).where(Camera.slug == camera_slug))).scalar_one_or_none()


async def presets(db, camera_id: uuid.UUID, *, ordered: bool = False) -> list[PtzPreset]:
    q = select(PtzPreset).where(PtzPreset.camera_id == camera_id)
    if ordered:
        q = q.order_by(PtzPreset.sort_order, PtzPreset.name)
    return list((await db.execute(q)).scalars().all())
