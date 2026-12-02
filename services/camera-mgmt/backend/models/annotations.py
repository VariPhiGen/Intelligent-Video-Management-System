"""Annotation classes and annotations (migration 047)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


# ── Annotation classes and annotations (migration 047) ──────────────────────


class LabelClass(Base):
    """The fleet label taxonomy an administrator owns.

    Retired, never deleted — see migration 047. `key` is what exports carry and
    what annotations name, so it is immutable once created; `label` is the
    display name and is freely editable.
    """

    __tablename__ = "label_classes"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    color: Mapped[str] = mapped_column(String(9), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False)


class Annotation(Base):
    """One operator-drawn box: an index over the JPEG the NVR holds.

    The pixels and the JSON sidecar live on the NVR volume. This row is the
    searchable index over them, and the sidecar is what makes a missing row
    recoverable — see `services/annotations/annotation_store.adopt_orphans`.
    """

    __tablename__ = "annotations"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    camera_slug: Mapped[str] = mapped_column(Text, nullable=False)
    class_key: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False)
    bbox_x: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_y: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_w: Mapped[float] = mapped_column(Float, nullable=False)
    bbox_h: Mapped[float] = mapped_column(Float, nullable=False)
    frame_width: Mapped[int] = mapped_column(Integer, nullable=False)
    frame_height: Mapped[int] = mapped_column(Integer, nullable=False)
    image_path: Mapped[str] = mapped_column(Text, nullable=False)
    mask_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dataset_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    # Why this one is kept past its deadline (migration 048). Null alongside a
    # null expires_at means "a dataset owns it" — a different, equally valid
    # answer to the same question the posture report asks.
    kept_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class LabelClassCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1, max_length=120)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    sort_order: int = 0
    description: Optional[str] = Field(default=None, max_length=500)


class LabelClassUpdateBody(BaseModel):
    """`key` is absent on purpose — it is what annotations name and what
    exports carry, so renaming it would rewrite history. extra=forbid turns an
    attempt into a 422 rather than a silent no-op."""

    model_config = ConfigDict(extra="forbid")

    label: Optional[str] = Field(default=None, min_length=1, max_length=120)
    color: Optional[str] = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    sort_order: Optional[int] = None
    active: Optional[bool] = None
    description: Optional[str] = Field(default=None, max_length=500)


class LabelClassResponse(BaseModel):
    key: str
    label: str
    color: str
    sort_order: int
    active: bool
    description: Optional[str] = None
    annotation_count: int = 0

    @classmethod
    def from_row(cls, row: "LabelClass",
                 annotation_count: int = 0) -> "LabelClassResponse":
        return cls(key=row.key, label=row.label, color=row.color,
                   sort_order=row.sort_order, active=row.active,
                   description=row.description,
                   annotation_count=annotation_count)


class AnnotationResponse(BaseModel):
    id: str
    camera_slug: str
    class_key: str
    captured_at: datetime
    bbox: dict[str, float]
    frame: dict[str, int]
    image_path: str
    dataset_id: Optional[int] = None
    expires_at: Optional[datetime] = None
    kept_reason: Optional[str] = None
    created_by: Optional[str] = None

    @classmethod
    def from_row(cls, row: "Annotation") -> "AnnotationResponse":
        return cls(
            id=row.id.hex, camera_slug=row.camera_slug,
            class_key=row.class_key, captured_at=row.captured_at,
            bbox={"x": row.bbox_x, "y": row.bbox_y,
                  "width": row.bbox_w, "height": row.bbox_h},
            frame={"width": row.frame_width, "height": row.frame_height},
            image_path=row.image_path, dataset_id=row.dataset_id,
            expires_at=row.expires_at, kept_reason=row.kept_reason,
            created_by=row.created_by)


class AnnotationUpdateBody(BaseModel):
    """The two things that can change about a saved annotation.

    `class_key` fixes a misclick. That matters more than it sounds: the frame
    was captured at pointer-down and the footage behind it may have aged out,
    so without a relabel the only remedy is delete — which destroys a sample
    that cannot be redrawn.

    `keep` clears the expiry. `kept_reason` travels with it because
    `posture.derived_stills` reports how many stills are held with no deadline,
    and a number nobody has to justify is a number nobody reads.
    """

    model_config = ConfigDict(extra="forbid")

    class_key: Optional[str] = Field(default=None, max_length=64)
    keep: Optional[bool] = None
    kept_reason: Optional[str] = Field(default=None, max_length=500)


class AnnotationExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    camera: Optional[str] = None
    class_keys: Optional[list[str]] = None
    from_: Optional[datetime] = Field(default=None, alias="from")
    to: Optional[datetime] = None
    s3_bucket: Optional[str] = Field(default=None, max_length=63)
    s3_prefix: Optional[str] = Field(default=None, max_length=512)
