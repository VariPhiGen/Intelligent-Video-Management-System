"""Status-transition queries behind the uptime reports (routers/cameras.py
fleet summary, routers/camera_uptime.py per-camera report)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import select

from ..models import Camera, CameraStage, CameraStatusEvent


async def registered_ids(db) -> list[uuid.UUID]:
    return [r[0] for r in (await db.execute(
        select(Camera.id).where(Camera.stage == CameraStage.REGISTERED.value)
    )).all()]


async def fleet_seeds(db, camera_ids: list[uuid.UUID], at: datetime) -> dict:
    """camera_id -> its status as of `at` (its last transition at/before it)."""
    return dict(
        (
            await db.execute(
                select(CameraStatusEvent.camera_id, CameraStatusEvent.status)
                .where(
                    CameraStatusEvent.camera_id.in_(camera_ids),
                    CameraStatusEvent.changed_at <= at,
                )
                .order_by(
                    CameraStatusEvent.camera_id,
                    CameraStatusEvent.changed_at.desc(),
                )
                .distinct(CameraStatusEvent.camera_id)
            )
        ).all()
    )


async def fleet_events(db, camera_ids: list[uuid.UUID], from_dt: datetime, to_dt: datetime):
    """(camera_id, status, changed_at) inside (from_dt, to_dt], per camera in time order."""
    return (
        await db.execute(
            select(
                CameraStatusEvent.camera_id,
                CameraStatusEvent.status,
                CameraStatusEvent.changed_at,
            )
            .where(
                CameraStatusEvent.camera_id.in_(camera_ids),
                CameraStatusEvent.changed_at > from_dt,
                CameraStatusEvent.changed_at <= to_dt,
            )
            .order_by(CameraStatusEvent.camera_id, CameraStatusEvent.changed_at.asc())
        )
    ).all()


async def camera_seed(db, camera_id: uuid.UUID, at: datetime) -> Optional[str]:
    """One camera's status as of `at`, or None if it had none yet."""
    return (
        await db.execute(
            select(CameraStatusEvent.status)
            .where(
                CameraStatusEvent.camera_id == camera_id,
                CameraStatusEvent.changed_at <= at,
            )
            .order_by(CameraStatusEvent.changed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def camera_events(db, camera_id: uuid.UUID, from_dt: datetime, to_dt: datetime):
    """(status, changed_at) for one camera inside (from_dt, to_dt], in time order."""
    return (
        await db.execute(
            select(CameraStatusEvent.status, CameraStatusEvent.changed_at)
            .where(
                CameraStatusEvent.camera_id == camera_id,
                CameraStatusEvent.changed_at > from_dt,
                CameraStatusEvent.changed_at <= to_dt,
            )
            .order_by(CameraStatusEvent.changed_at.asc())
        )
    ).all()
