"""Data collection (migration 045): the dataset table and its API schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import BigInteger, DateTime, Float, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


# ─── Data Collection (migration 045) ──────────────────────────────────────────
#
# A DATASET IS A RECIPE, NOT A FOLDER. The row says "camera X, 10:00-12:00, 200
# frames"; collecting evaluates it. Raising the target and re-collecting
# re-samples the same window more finely, which is why the window and target are
# columns rather than something inferred from whatever files exist.

class Dataset(Base):
    """One training-image dataset: a sampling recipe plus its latest outcome.

    Deletable on purpose — this is working material for model training, not an
    evidence package. See migration 045 for the full reasoning, including why
    `camera_slug` is not a foreign key.
    """

    __tablename__ = "datasets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")

    # The recipe.
    camera_slug: Mapped[str] = mapped_column(Text, nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    target_frames: Mapped[int] = mapped_column(Integer, nullable=False)
    jpeg_quality: Mapped[int] = mapped_column(Integer, nullable=False, default=85)

    # Optional detection filter (migration 052). With `model_id` set, the window
    # is scanned every `scan_interval_seconds` and only frames containing one of
    # `target_classes` are kept; `target_frames` then caps frames KEPT.
    model_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    model_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    target_classes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    min_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    scan_interval_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    frames_scanned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # PTZ camera: sample only while it was confirmed AT these presets (ptz_presets.id as text; migration 068).
    # NULL / empty = the whole window.
    ptz_preset_ids: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)

    # The outcome. `frames` is the manifest the export reads — one
    # {filename, timestamp, sha256, bytes} per extracted image.
    frames: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    frames_collected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frames_missing: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frames_dir: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    bytes_total: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    build_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Where the frames were pushed, once a push succeeded.
    labelstudio_project_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    labelstudio_task_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    labelstudio_exported_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    s3_bucket: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    s3_prefix: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    s3_uploaded_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    s3_uploaded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)


def dataset_interval_seconds(
    window_start: datetime, window_end: datetime, target_frames: Optional[int],
) -> Optional[float]:
    """Seconds between consecutive sampled frames, or None if unanswerable.

    THE ONE SOURCE OF TRUTH FOR THIS NUMBER. It is what actually tells an
    operator how far apart their training images are, and it is derived here —
    server-side, from the same inputs dataset_build.plan_timestamps uses — so
    the figure the UI prints and the spacing the sampler produces cannot drift
    apart. The SPA must never recompute it from the window and the target.
    """
    if not target_frames or target_frames <= 0:
        return None
    span = (window_end - window_start).total_seconds()
    if span <= 0:
        return None
    return round(span / target_frames, 3)


class DatasetCreateBody(BaseModel):
    """Mirrors the CHECK constraints in migration 045, so a bad request is a
    422 from the edge rather than a 500 out of Postgres."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    camera_slug: str = Field(min_length=1, max_length=64)
    window_start: datetime
    window_end: datetime
    # 20000 is the DB ceiling too. At ~1.3 s per frame and 4-way concurrency
    # that is nearly two hours of extraction — see migration 045.
    target_frames: int = Field(default=200, ge=1, le=20000)
    jpeg_quality: int = Field(default=85, ge=1, le=95)
    # Detection filter. Omit model_id for plain evenly-spaced sampling.
    model_id: Optional[str] = Field(default=None, max_length=64)
    target_classes: list[str] = Field(default_factory=list, max_length=100)
    min_confidence: Optional[float] = Field(default=None, gt=0, lt=1)
    scan_interval_seconds: Optional[float] = Field(default=None, ge=0.5, le=3600)
    # PTZ camera: only frames while it was confirmed at these presets (their VMS ids). Empty = the whole window.
    ptz_preset_ids: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _window_ok(self):
        if self.window_start >= self.window_end:
            raise ValueError("window_start must be earlier than window_end")
        if self.model_id and not self.target_classes:
            raise ValueError("choose at least one class for the model to detect")
        return self


class DatasetUpdateBody(BaseModel):
    """Every field optional — PATCH semantics. The window check only fires when
    the update leaves both ends set; the router re-validates against the stored
    row so patching one end alone cannot invert the window."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    camera_slug: Optional[str] = Field(default=None, min_length=1, max_length=64)
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    target_frames: Optional[int] = Field(default=None, ge=1, le=20000)
    jpeg_quality: Optional[int] = Field(default=None, ge=1, le=95)
    model_id: Optional[str] = Field(default=None, max_length=64)
    target_classes: Optional[list[str]] = Field(default=None, max_length=100)
    min_confidence: Optional[float] = Field(default=None, gt=0, lt=1)
    scan_interval_seconds: Optional[float] = Field(default=None, ge=0.5, le=3600)
    ptz_preset_ids: Optional[list[str]] = Field(default=None, max_length=200)


class DatasetResponse(BaseModel):
    """A dataset as the SPA sees it.

    Deliberately WITHOUT the `frames` manifest: at 200-20000 entries it would
    dominate every list payload, and the page only needs it when someone opens
    one dataset. GET /api/datasets/{id}/frames serves it on demand.
    """

    # model_id / model_name are detection-model fields, not pydantic internals.
    model_config = ConfigDict(protected_namespaces=())

    id: int
    name: str
    description: Optional[str] = None
    status: str
    camera_slug: str
    window_start: datetime
    window_end: datetime
    target_frames: int
    jpeg_quality: int
    # Derived server-side; never recomputed by the client.
    interval_seconds: Optional[float] = None
    frames_collected: int
    frames_missing: int
    model_id: Optional[str] = None
    model_name: Optional[str] = None
    target_classes: list[str] = Field(default_factory=list)
    min_confidence: Optional[float] = None
    scan_interval_seconds: Optional[float] = None
    frames_scanned: int = 0
    ptz_preset_ids: list[str] = Field(default_factory=list)
    frames_dir: Optional[str] = None
    bytes_total: Optional[int] = None
    build_error: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    labelstudio_project_id: Optional[int] = None
    labelstudio_task_count: Optional[int] = None
    labelstudio_exported_at: Optional[datetime] = None
    s3_bucket: Optional[str] = None
    s3_prefix: Optional[str] = None
    s3_uploaded_count: Optional[int] = None
    s3_uploaded_at: Optional[datetime] = None

    @classmethod
    def from_row(cls, row: "Dataset") -> "DatasetResponse":
        return cls(
            id=row.id, name=row.name, description=row.description, status=row.status,
            camera_slug=row.camera_slug,
            window_start=row.window_start, window_end=row.window_end,
            target_frames=row.target_frames, jpeg_quality=row.jpeg_quality,
            interval_seconds=(row.scan_interval_seconds if row.model_id else
                              dataset_interval_seconds(
                                  row.window_start, row.window_end, row.target_frames)),
            frames_collected=row.frames_collected, frames_missing=row.frames_missing,
            model_id=row.model_id, model_name=row.model_name,
            target_classes=list(row.target_classes or []),
            min_confidence=row.min_confidence,
            scan_interval_seconds=row.scan_interval_seconds,
            frames_scanned=row.frames_scanned or 0,
            ptz_preset_ids=[str(x) for x in (row.ptz_preset_ids or [])],
            frames_dir=row.frames_dir, bytes_total=row.bytes_total,
            build_error=row.build_error, created_by=row.created_by,
            created_at=row.created_at, updated_at=row.updated_at,
            labelstudio_project_id=row.labelstudio_project_id,
            labelstudio_task_count=row.labelstudio_task_count,
            labelstudio_exported_at=row.labelstudio_exported_at,
            s3_bucket=row.s3_bucket, s3_prefix=row.s3_prefix,
            s3_uploaded_count=row.s3_uploaded_count, s3_uploaded_at=row.s3_uploaded_at,
        )


class DatasetExportBody(BaseModel):
    """Where to send a collected dataset. DESTINATIONS ONLY, NEVER CREDENTIALS.

    The bucket is chosen per import rather than read from settings so one
    appliance can feed several datasets to different destinations without a
    redeploy; the AWS keys stay in the server environment and never round-trip
    through a browser.

    Both destinations are opt-OUT. They serve different purposes — Label Studio
    so the frames can be annotated, S3 so they are kept somewhere durable — and
    either can fail on its own, so an operator must be able to re-run just the
    half that failed instead of re-uploading everything to fix it.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: Optional[int] = Field(default=None, ge=1)
    s3_bucket: Optional[str] = Field(default=None, max_length=63)
    s3_prefix: Optional[str] = Field(default=None, max_length=512)
    to_labelstudio: bool = True
    to_s3: bool = True
