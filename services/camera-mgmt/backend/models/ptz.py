"""PTZ tables and request bodies."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class PtzPreset(Base):
    """VMS's record of one preset stored on a PTZ camera (migration 063).

    The CAMERA is still what moves — GotoPreset by `token` — but VMS keeps the name, the stored position, a
    thumbnail and Home, so presets have names and pictures even on cameras whose factory presets have none,
    the rest of the system (patrols, per-preset AI zones, coverage) has a stable row to point at, and a camera
    reset that wipes its presets shows up as `missing_on_camera` instead of silently. Synced from the camera on
    every presets read (services/ptz_presets.sync)."""

    __tablename__ = "ptz_presets"
    __table_args__ = (UniqueConstraint("camera_id", "token", name="ux_ptz_presets_camera_token"),)

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    token: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    pan: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tilt: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    zoom: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_home: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thumbnail: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    thumbnail_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    missing_on_camera: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Per-preset AI (migration 066): this view's {regions, activities} — the same shape as
    # cameras.analytics_config. Once ANY preset of a camera has activities, the camera's AI follows its presets
    # (services/ptz_views): a preset's rules run only while the camera is confirmed there.
    analytics_config: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Full-size pictures of the view, day and night (IR) apart — what zones are drawn on and arrivals are checked
    # against; refreshed from confident matches (services/ptz_track).
    reference: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    reference_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reference_night: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    reference_night_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The view changed under the zones (migration 067; services/ptz_view_changes): {state, reason, at, by, offset,
    # zoom_changed, previous_config}. "shifted" runs; "review" / "awaiting_picture" pause this preset's rules.
    analytics_review: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    previous_reference: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(),
                                                 onupdate=func.now())


class PtzViewArchive(Base):
    """A deleted preset's zones + rules + picture (migration 067) — kept so they can be copied onto another preset
    rather than lost with the preset. No link to ptz_presets: the preset is gone, and its token may already belong
    to a new one. Kept until "Forget"; goes with the camera."""

    __tablename__ = "ptz_view_archive"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    preset_id: Mapped[Optional[uuid.UUID]] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    token: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    pan: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tilt: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    zoom: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    analytics_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    picture: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    archived_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PtzPositionLog(Base):
    """One CHANGE of where a PTZ camera points (services/ptz_track). `state` is at_preset / off_preset / moving /
    unknown; `cause` is operator / patrol / preset / home / calibration / camera (moved with no command from
    VMS — the camera's own web UI, its own tour, a reboot) or NULL when it can't be told."""

    __tablename__ = "ptz_position_log"
    __table_args__ = (
        Index("ix_ptz_position_log_camera_at", "camera_id", "at"),
        Index("ix_ptz_position_log_at", "at"),
        Index("ix_ptz_position_log_cause_at", "cause", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    preset_token: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # The preset's VMS id (ptz_presets.id; migration 065). The token is only the camera's slot number — cameras hand
    # a deleted preset's number to the next one saved — so history and everything else point at the id. No FK: the
    # history outlives a deleted preset.
    preset_id: Mapped[Optional[uuid.UUID]] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    preset_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pan: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tilt: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    zoom: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cause: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    actor: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class PtzViewHistory(Base):
    """One change of a PTZ camera's CONFIRMED view (services/ptz_track → ptz_views.on_view_change): `state` "preset"
    (arrived and the picture matched — `verified_by` picture / position) or "none" (moving, off preset, not confirmed).
    A dataset that samples only at presets reads this for its window (migration 068). Kept as long as the camera's
    position history."""

    __tablename__ = "ptz_view_history"
    __table_args__ = (
        Index("ix_ptz_view_history_camera_at", "camera_id", "at"),
        Index("ix_ptz_view_history_at", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    preset_id: Mapped[Optional[uuid.UUID]] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    preset_token: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    preset_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    verified_by: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)


# ── PTZ ───────────────────────────────────────────────────────────────────────
#
# Every axis is the ONVIF normalised range -1..1 with the ONVIF sign convention:
# pan +1 = right, tilt +1 = UP, zoom +1 = tele. Bounds are enforced here rather
# than trusted from the browser — a velocity outside the generic space is a
# fault on some firmwares and an undefined-but-obeyed slew on others, and the
# second outcome is a camera that runs away on a typo'd client.
#
# `None` on an axis means "this axis is not part of the command" and is NOT the
# same as 0.0: onvif_ptz omits absent axes from the SOAP body entirely, because
# sending Zoom:{x:0} to a pan-only head is a fault on several vendors.

_AXIS = dict(default=None, ge=-1.0, le=1.0)


class PtzMoveBody(BaseModel):
    """Continuous move — the camera keeps going until Stop, the ONVIF Timeout,
    or the server-side watchdog (services/ptz_control). Held buttons re-issue
    this; they do not hold one request open."""

    pan: Optional[float] = Field(**_AXIS, description="Velocity, +1 = right")
    tilt: Optional[float] = Field(**_AXIS, description="Velocity, +1 = up")
    zoom: Optional[float] = Field(**_AXIS, description="Velocity, +1 = tele")


class PtzStepBody(BaseModel):
    """Relative move — a bounded nudge, used by the arrow steps and by
    click-to-centre (which converts a click offset into a pan/tilt fraction)."""

    pan: Optional[float] = Field(**_AXIS, description="Translation, +1 = full swing right")
    tilt: Optional[float] = Field(**_AXIS, description="Translation, +1 = full swing up")
    zoom: Optional[float] = Field(**_AXIS)
    speed: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class PtzAbsoluteBody(BaseModel):
    """Absolute move to a normalised position. Only offered when the camera
    advertises the absolute spaces — see Camera.ptz_capabilities."""

    pan: Optional[float] = Field(**_AXIS)
    tilt: Optional[float] = Field(**_AXIS)
    zoom: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    speed: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class PtzPresetBody(BaseModel):
    """Store the camera's CURRENT position as a preset. The camera holds the position (GotoPreset by token);
    VMS keeps a record of it (PtzPreset) that is re-synced from the camera on every read, so a change made in
    the camera's own web UI still shows. Omit `token` to create; pass one to overwrite in place."""

    name: str = Field(min_length=1, max_length=64)
    token: Optional[str] = Field(default=None, max_length=128)


class PtzGotoBody(BaseModel):
    speed: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class PtzAimBody(BaseModel):
    """Aim by degrees (services/ptz_calibrate.aim_target): `right`° right and `up`° up (negative = left / down)
    from `origin` — "current" (a step) or "home" (a view relative to Home). `up_from_level`: `up` is the
    elevation above level instead. Needs a calibration with measured angles."""

    right: float = Field(default=0.0, ge=-360.0, le=360.0)
    up: float = Field(default=0.0, ge=-180.0, le=180.0)
    origin: Literal["current", "home"] = "current"
    up_from_level: bool = False
    speed: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class PtzPresetPatch(BaseModel):
    """VMS-side preset details. A rename is VMS-only on purpose: renaming on the camera is ONVIF SetPreset,
    which ALSO re-stores the current position — a typo fix must never re-aim the preset."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    is_home: Optional[bool] = None
    sort_order: Optional[int] = Field(default=None, ge=0, le=10000)


class PtzCentreBody(BaseModel):
    """Click-to-centre / drag-to-zoom, as a point in the RENDERED frame: x, y in -1..1 from the centre
    (+x right, +y UP), and an optional zoom factor for a drawn box (2 = the box is half the frame). The server
    turns it into a move using the camera's calibration and its current position (services/ptz_calibrate)."""

    x: float = Field(ge=-1.0, le=1.0)
    y: float = Field(ge=-1.0, le=1.0)
    zoom_factor: Optional[float] = Field(default=None, ge=0.02, le=50.0)   # < 1 = zoom out (right-click)
    speed: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    # The picture the operator clicked on (JPEG, base64, ~480 px wide) — lets the server check where the spot
    # actually landed and correct once (services/ptz_calibrate.verify_centre). Optional: no frame, no check.
    frame: Optional[str] = Field(default=None, max_length=800_000)
