"""Time-lapse tables and the PTZ / DeepStream settings singletons."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class TimelapseFrame(Base):
    """One time-lapse still: a privacy-masked, resized JPEG of the live relay.

    BYTES LIVE IN ONE OF TWO PLACES, exactly as HeatmapArtifact: `object_key`
    in the appliance's object store when one is configured (the normal case —
    compose ships MinIO), else `image` inline. The read path serves whichever is
    set. Rows carry their own `expires_at` (captured_at + the camera's
    time-lapse retention) so the sweep is an indexed DELETE, and the unique
    (camera_id, captured_at) index makes a retried insert a no-op.
    """

    __tablename__ = "timelapse_frames"
    __table_args__ = (
        Index("ux_timelapse_frames_capture", "camera_id", "captured_at", unique=True),
        Index("ix_timelapse_frames_camera_day", "camera_id", "local_day"),
        Index("ix_timelapse_frames_expires_at", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: The APPLIANCE-LOCAL calendar day, stored rather than derived: the page
    #: lists "days", the object key is filed by local day, and deriving it in SQL
    #: would need the appliance's zone inside every query.
    local_day: Mapped[date] = mapped_column(Date, nullable=False)
    object_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    image: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Mean luma 0-255 of the stored picture — what skip_dark decided on, kept so
    #: a render can drop dusk frames later without re-reading every JPEG.
    brightness: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now())


class TimelapseRender(Base):
    """A time-lapse VIDEO made from a range of stills — on demand or nightly.

    A queue row as much as a result: the render loop (one at a time, leader
    only) picks the oldest `queued` row, flips it to `running`, reports
    `progress`, and ends at `done` with the bytes in the store (or the row) or
    at `failed` with the reason an operator can act on.
    """

    __tablename__ = "timelapse_renders"
    __table_args__ = (
        Index("ix_timelapse_renders_camera_time", "camera_id", text("created_at DESC")),
        Index("ix_timelapse_renders_status", "status"),
        CheckConstraint("status IN ('queued','running','done','failed')",
                        name="ck_timelapse_renders_status"),
        CheckConstraint("kind IN ('manual','daily')", name="ck_timelapse_renders_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    range_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    range_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fps: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=24)
    overlay: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    deflicker: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    progress: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    frames: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    object_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    video: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    encoder: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    requested_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TimelapseSettings(Base):
    """The appliance's time-lapse settings (one row, id=1), like `branding`.

    defaults  the site's default capture settings, stored as the keys that differ
              from TimelapseConfig's built-in defaults (NULL/{} = built-in). A
              camera's own timelapse_config holds only what IT changes on top of
              these, so changing a default here changes every camera that didn't.
    guard     disk protection thresholds (services/timelapse.GUARD_DEFAULTS).
    paused    set when the disk guard switched time-lapse off: when, why, which
              cameras (so "Turn back on" restores exactly those). NULL = not paused.
    """

    __tablename__ = "timelapse_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    defaults: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    guard: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    paused: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class PtzSettings(Base):
    """PTZ settings (one row, id=1). `history` = how long movement history is kept:
    {"operator_days": 90, "patrol_days": 14} — see services/ptz_track.retention() and migration 064."""

    __tablename__ = "ptz_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    history: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class DeepstreamSettings(Base):
    """Where the DeepStream pipeline's control API lives (one row, id=1).

    Set on Administration → DeepStream. NULL / no row = DEEPSTREAM_API_URL from
    the environment. Read by services/deepstream_client (load_url) for both the
    admin model routes and the camera sync loop — see migration 076.
    """

    __tablename__ = "deepstream_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    api_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
