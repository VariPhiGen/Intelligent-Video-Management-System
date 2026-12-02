"""Event spine, timeline presence, heatmaps and people-distribution tables."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


# ─── Event spine (migration 022) ──────────────────────────────────────────────
#
# Two tables, deliberately: a DETECTION is what the pipeline emitted, an ALERT
# is what a human is asked to look at. Compound rules turn several detections
# into one alert (N:1), false-positive reporting needs the detections that never
# alerted, and the two have retention profiles orders of magnitude apart. See
# migration 022's docstring for the full reasoning.

class AnalyticsEvent(Base):
    """One detection from the analytics pipeline.

    Bulk personal data on a short clock: ``expires_at`` is stamped at insert
    from the owning camera's retention policy so each row carries its own
    deletion deadline, and the retention sweep is an indexed
    ``DELETE WHERE expires_at < now()``. Lawful basis is inherited from the
    camera (migration 021), not restated per row.

    ``id`` is supplied by the PRODUCER, not the database — the pipeline delivers
    at-least-once, so a client-minted UUID makes retries idempotent via
    ``ON CONFLICT DO NOTHING``. This is why it deviates from the BigInteger key
    used by CameraStatusEvent / AuditLog.
    """

    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_events_camera_time", "camera_id", text("started_at DESC")),
        Index("ix_events_activity_time", "activity", text("started_at DESC")),
        # Fleet-wide newest-first (the Events tab's live ticker) — migration 035.
        Index("ix_events_started_at", text("started_at DESC"), text("id DESC")),
        Index("ix_events_expires_at", "expires_at"),
        Index("ix_events_attributes", "attributes", postgresql_using="gin"),
        Index(
            "ix_events_dedupe",
            "dedupe_key",
            text("started_at DESC"),
            postgresql_where=text("dedupe_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    # Soft reference to AnalyticsActivityType.key — NOT a FK. The pipeline emits
    # more activity types than the catalog currently offers, and a detection
    # from an un-catalogued type must be storable rather than rejected.
    activity: Mapped[str] = mapped_column(String(64), nullable=False)
    # Region name from the camera's analytics_config.regions.
    # NULL = whole-frame detector, which is a real config and not "unset".
    zone: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # PTZ cameras: the preset the camera was confirmed at when this happened (migration 066) — its zones are what
    # `zone` names. NULL on fixed cameras.
    preset_id: Mapped[Optional[uuid.UUID]] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    preset_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # An interval, not an instant — dwell/queue/loitering have duration.
    # ended_at NULL = a point event, or one still open.
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 0..1; NULL when the detector reports none (distinct from 0.0).
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Tracker id — unique only within a camera + tracker session, so not a key.
    # This is the seam cross-camera re-identification would join on.
    track_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Coarse class (person|vehicle|…) promoted out of attributes so the common
    # filter is a btree hit rather than a JSONB probe.
    object_class: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Detector attributes verbatim (colour, PPE flags, plate text, …). What
    # compound rules filter on, and the shape we cannot predict — so schemaless.
    attributes: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    snapshot_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Stable key for cooldown collapse — a busy line-crossing emits thousands of
    # rows an hour and the collapse strategy has to predate the data.
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # When it HAPPENED (started_at) vs when we received it. Both, so pipeline lag
    # and camera clock skew stay diagnosable.
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # deepstream|motion|onvif|manual — ONVIF Profile M metadata would land here
    # without a schema change.
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="deepstream", server_default="deepstream"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TimelinePresence(Base):
    """One stretch of time a tracked person or vehicle was in a camera's view.

    What the playback timeline draws person/vehicle markers from (migration
    043, services/timeline.py). NOT an event: nothing decided anything, the
    tracker only saw something — which is why it is not in analytics_events.
    Segments are bounded (≤ 10 min, enforced by a CHECK) so an overlap query is
    an index range; long presences are consecutive rows merged at read time.
    """

    __tablename__ = "timeline_presence"
    __table_args__ = (
        Index("ix_presence_camera_kind_time", "camera_id", "kind", "started_at"),
        Index("ix_presence_expires_at", "expires_at"),
        CheckConstraint("kind IN ('person','vehicle','motion')", name="ck_timeline_presence_kind"),
        CheckConstraint(
            "ended_at >= started_at AND ended_at - started_at <= interval '10 minutes'",
            name="ck_timeline_presence_bounded"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    peak_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    track_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    label: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="cpu", server_default="cpu")
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HeatmapSession(Base):
    """One continuous heat accumulation on one camera.

    A session is what the Heatmap page shows: it opens when a camera starts
    accumulating, and ends either because the AI Config schedule window closed
    (``closed``) or because an operator switched the camera off (``frozen``).
    A frozen session can be RESUMED — the analytics service still holds its
    matrix — which is why "stopped" is two states and not one.

    ``id`` is minted by the PRODUCER, like AnalyticsEvent's: analytics is the
    only thing that knows when heat actually started accumulating, and a
    client-minted id makes a retried upload idempotent instead of a second row.
    """

    __tablename__ = "heatmap_sessions"
    __table_args__ = (
        Index("ix_heatmap_sessions_camera_time", "camera_id", text("started_at DESC")),
        Index("ix_heatmap_sessions_open", "camera_id",
              postgresql_where=text("status <> 'closed'")),
        CheckConstraint("status IN ('active','frozen','closed')",
                        name="ck_heatmap_sessions_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    #: The activity key this session belongs to. Soft reference, as elsewhere.
    activity: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Heatmap_overlay",
        server_default="Heatmap_overlay"
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    close_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    #: The settings the heat was accumulated with, so an old artifact can still
    #: be read honestly after an operator changes them.
    params: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    points: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0,
                                        server_default=text("0"))
    frames: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0,
                                        server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PeopleDistributionSample(Base):
    """How many people were in each zone on one camera, at one instant.

    A LEVEL, NOT AN EVENT, which is why this is not an AnalyticsEvent. The
    Events page lists things that happened and that somebody may need to act on;
    "three people are in Zone 1" is true until it is not, and filing it as an
    event would bury real incidents under one row per zone per 30 seconds.

    ZONES ARE A COLUMN, not a table. They are always read together -- a sample
    is a snapshot of the whole camera -- and a zone is not an entity with a life
    of its own: it is named in the operator's activity config and can be renamed
    or removed there. As JSONB, a rename orphans nothing and "what did this
    camera look like at 14:00" is a single row.

    The pipeline's existing per-person dwell/exit records are NOT here. They go
    to Kafka as they always have, and answer the other half of the question:
    this table says how many are present now, those say how long someone stayed.
    """

    __tablename__ = "people_distribution_samples"
    __table_args__ = (
        Index("ix_pd_samples_camera_time", "camera_id", "captured_at"),
        Index("ix_pd_samples_expires", "expires_at"),
        UniqueConstraint("camera_id", "captured_at",
                         name="ux_pd_samples_camera_captured"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"),
        nullable=False)
    #: The producer's clock: when the count was TRUE, not when it arrived.
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                  nullable=False)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: [{zone_id, zone_name, current_count, dwell_seconds_max, dwell_seconds_avg}]
    zones: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    source: Mapped[str] = mapped_column(String(32), nullable=False,
                                        default="deepstream")
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class PeopleDistributionHour(Base):
    """Distinct people in one zone during one clock hour.

    THE SET, NOT A COUNT, and that is the whole design. The pipeline reports
    every 10 seconds, so one person standing still for 40 minutes appears in
    ~240 samples; adding counts would report 240 people. Storing the tracker ids
    and taking the length is what makes a person count ONCE -- and it is what
    makes a retried sample a no-op, because unioning the same ids changes
    nothing.

    It is also why the hour boundary needs no special case. Someone present
    06:55 -> 07:30 is reported in samples belonging to both hours, so their id
    joins both sets and they count once in each. The sample's timestamp picks
    the bucket; nothing tracks the crossing.

    `hour_start` is the floored LOCAL hour stored as UTC: an activity switched
    on at 06:30 feeds 06:00-07:00, it does not create a 06:30-07:30 bucket.
    """

    __tablename__ = "people_distribution_hours"
    __table_args__ = (
        Index("ix_pd_hours_camera_hour", "camera_id", "hour_start"),
        Index("ix_pd_hours_expires", "expires_at"),
        UniqueConstraint("camera_id", "hour_start", "zone_name",
                         name="ux_pd_hours_camera_hour_zone"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"),
        nullable=False)
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 nullable=False)
    zone_name: Mapped[str] = mapped_column(String(128), nullable=False)
    #: ["ds:cam1-m7cx:4711", ...] — its length is the hour's answer.
    tracker_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)


class HeatmapArtifact(Base):
    """One rendered overlay: the camera frame under its accumulated heat.

    BYTES LIVE IN ONE OF TWO PLACES and the row says which. An archived picture
    (``snapshot``/``final``) is written to the object store and carries
    ``object_key`` with ``image`` null; a ``live`` picture, and every row
    written before the store existed, carries ``image`` inline. The read path
    serves whichever is set, which is why nothing had to be backfilled.

    ``object_key`` was reserved for exactly this in migration 041 and is now
    used; see services/object_store.py for the key format and for why ``live``
    deliberately stays out of the store.

    Retention follows AnalyticsEvent: ``expires_at`` is stamped at insert from
    the owning camera's footage retention, so each row carries its own deadline
    and the sweep is an indexed DELETE.
    """

    __tablename__ = "heatmap_artifacts"
    __table_args__ = (
        Index("ix_heatmap_artifacts_camera_time", "camera_id", text("captured_at DESC")),
        Index("ix_heatmap_artifacts_session_time", "session_id", text("captured_at DESC")),
        Index("ix_heatmap_artifacts_expires_at", "expires_at"),
        # A retried upload carries the same session and capture time; this is
        # what makes the ingest idempotent rather than duplicating pictures.
        Index("ux_heatmap_artifacts_capture", "session_id", "kind", "captured_at",
              unique=True),
        # ONE LIVE PICTURE PER SESSION. `live` moves every ~30 s, so the
        # capture-time index above would insert a new row each time instead of
        # replacing — thousands a day that nobody reads. This partial index is
        # what makes the live upsert an upsert. Archived kinds are unaffected.
        Index("ux_heatmap_artifacts_live", "session_id", unique=True,
              postgresql_where=text("kind = 'live'")),
        CheckConstraint("kind IN ('live','snapshot','final')",
                        name="ck_heatmap_artifacts_kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("heatmap_sessions.id", ondelete="CASCADE"),
        nullable=False
    )
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    #: "snapshot" while the session runs, "final" for the picture it ended on.
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="snapshot")
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: What the picture covers: the session's start to this capture.
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="image/jpeg", server_default="image/jpeg"
    )
    image: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    #: Reserved: where the bytes live if they ever stop living in this row.
    object_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    points: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0,
                                        server_default=text("0"))
    peak: Mapped[float] = mapped_column(Float, nullable=False, default=0.0,
                                        server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HeatmapChunk(Base):
    """Five minutes of heat on one camera, as a numpy array in the object store.

    AN INCREMENT, NOT A RUNNING TOTAL: ``object_key`` holds the heat ADDED
    between ``period_start`` and ``period_end`` (an .npz with one float32 array,
    ``heat``, at 1/``scale`` of the camera frame). The heatmap of any range is
    the sum of the blocks inside it, rendered once -- which is what the Heatmap
    page asks for. Blocks end on the local clock's 5-minute marks, or early when
    heat stopped being added.

    ``background_key`` is LEGACY: blocks written before migration 078 carried a
    camera frame in the object store. Nothing writes it now (the one frame per
    camera lives in ``heatmap_backgrounds``); the retention sweep still deletes
    the objects old rows name.
    """

    __tablename__ = "heatmap_chunks"
    __table_args__ = (
        Index("ux_heatmap_chunks_camera_start", "camera_id", "period_start", unique=True),
        Index("ix_heatmap_chunks_expires_at", "expires_at"),
        Index("ix_heatmap_chunks_camera_end", "camera_id", "period_end"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    frame_width: Mapped[int] = mapped_column(Integer, nullable=False)
    frame_height: Mapped[int] = mapped_column(Integer, nullable=False)
    scale: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    points: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    peak: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    background_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    #: Bytes of the .npz in the object store, for the per-camera storage cap.
    #: NULL on rows from before migration 079 until the sweep measures them.
    size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HeatmapBackground(Base):
    """The newest camera frame for one camera: what every heatmap is drawn over.

    ONE ROW PER CAMERA, overwritten every time analytics sends a frame (with
    each 5-minute heat block), so the previous frame is gone the moment the
    next arrives. Today's heatmap and any past range use the same picture.
    ``expires_at`` lets the retention sweep remove a frame nobody refreshes.
    """

    __tablename__ = "heatmap_backgrounds"

    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"),
        primary_key=True
    )
    image: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HeatmapCameraState(Base):
    """The operator's runtime switch for one camera — explicitly, in the database.

    This is NOT the AI Config schedule, and changing it never rewrites one. The
    schedule says when the heatmap is ALLOWED to run; this says whether the
    operator wants it running at all. Analytics holds the same flag in memory
    only, so this row is what the reconcile loop re-asserts after a restart.
    """

    __tablename__ = "heatmap_camera_state"

    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"),
        primary_key=True
    )
    runtime_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
