"""Quality review: manual labels and AI events checked inside VMS (migration 084)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


# ── Quality review (migration 084) ───────────────────────────────────────────


class QualityReviewConfig(Base):
    """The two switches and the review window. One row, id 1.

    Not on `qa_sink_config`: the QA sink is one possible destination for an
    approved label, and the Quality page has to work on an appliance that has
    no destination at all. A missing row means every default below.
    """

    __tablename__ = "quality_review_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    review_annotations: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"))
    review_ai_events: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"))
    # Activity keys whose events are enrolled. Empty means every activity, so
    # the switch alone does what its label says.
    ai_activities: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    # MINUTES, the canonical retention unit since migration 042.
    review_window_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10080, server_default=text("10080"))
    # The volume guard (migration 085). An AI event for an object that already
    # has a review within this many minutes is a repeat, not new work. 0 = off.
    ai_dedupe_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default=text("10"))
    # At most this many AI-event reviews per activity per rolling hour.
    ai_hourly_cap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100"))
    # MiB of kept AI-event frames, all cameras together (migration 086).
    evidence_max_mb: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2048, server_default=text("2048"))
    # What a decision sends (migration 087): see services/quality/quality_outputs.py.
    # [{destination_id, format, kinds}] — Kafka or webhook destinations.
    on_approve: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    # {enabled, destination_id, kinds} — one Label Studio destination.
    on_reject: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False)


class QualityReview(Base):
    """One item on the Quality page and the decision taken on it.

    Exactly one of `annotation_id` / `event_id` is set, matching `kind`, and
    both are CASCADE foreign keys. The review therefore dies with the thing it
    reviews — retention, erasure and a deleted annotation all reach it without
    anyone remembering to — and it can never outlive the frame it points at.

    `camera_slug`, `label` and `occurred_at` are copied in at enrolment so the
    queue can be filtered and ordered without joining two different tables.

    `revision` is the optimistic lock. A decision names the revision it was
    made against, and the UPDATE matches only that revision while still
    pending, so two reviewers cannot both win and a relabel made after the
    reviewer opened the item turns their stale decision into a conflict.
    """

    __tablename__ = "quality_reviews"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'annotation' AND annotation_id IS NOT NULL AND event_id IS NULL)"
            " OR (kind = 'ai_event' AND event_id IS NOT NULL AND annotation_id IS NULL)",
            name="ck_quality_reviews_target"),
        CheckConstraint("state IN ('pending', 'approved', 'rejected')",
                        name="ck_quality_reviews_state"),
        Index("ix_quality_reviews_state_occurred", "state", text("occurred_at DESC")),
        Index("ix_quality_reviews_group", "camera_slug", "label", "group_key", "occurred_at",
              postgresql_where=text("group_key IS NOT NULL")),
        Index("ix_quality_reviews_kind_label_created", "kind", "label", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    annotation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("annotations.id", ondelete="CASCADE"),
        nullable=True, unique=True)
    event_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("analytics_events.id", ondelete="CASCADE"),
        nullable=True, unique=True)
    camera_slug: Mapped[str] = mapped_column(String(255), nullable=False)
    # The annotation's class key, or the AI event's activity key.
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending")
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1"))
    decided_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # What makes two AI events "the same object" for the volume guard: the
    # producer's dedupe key, else its track id. NULL (manual labels, events
    # with neither) never matches anything, so such events are never folded.
    group_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Why the decision sent nothing where the settings say it would (087).
    output_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class QualityReviewSkip(Base):
    """AI events the volume guard did not queue, counted per hour.

    A count, not a row per event: the guard exists because there can be
    thousands an hour. The page reads these so a skipped event is reported,
    never silently dropped.
    """

    __tablename__ = "quality_review_skips"
    __table_args__ = (
        PrimaryKeyConstraint("hour", "activity", "reason"),
        CheckConstraint("reason IN ('repeat', 'over_cap')", name="ck_quality_review_skips_reason"),
    )

    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    activity: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(String(16), nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                       server_default=text("0"))


class QualityReviewEvidence(Base):
    """An AI event's frame, captured once and kept with its review.

    THE BYTES LIVE IN THE OBJECT STORE (migration 086): `object_key` names
    them and `bytes` says how big they are, which is what the size limit sums.
    `jpeg` holds a frame only on an appliance with no object store, or one
    kept before 086. `next_attempt_at` is NULL once capture stops trying
    (stored, or out of attempts); `reason` then says why there is no frame:
    the NVR's reason, `erased` (a data-subject erasure took it) or `limit`
    (the size limit removed it, oldest first).

    The row is a CASCADE child of the review, which is a CASCADE child of the
    event. A cascade removes the ROW but cannot remove an OBJECT, so every
    path that deletes reviews deletes their objects first
    (services/quality/quality_review.py, *Storage*), and an orphan sweep removes any
    object whose row is gone. Erasure does NOT reach this through the cascade:
    a data-subject erasure keeps the AI event, so it calls
    `quality_review.erase_range` itself.
    """

    __tablename__ = "quality_review_evidence"

    review_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("quality_reviews.id", ondelete="CASCADE"),
        primary_key=True)
    jpeg: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0,
                                          server_default=text("0"))
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    stored_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    object_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    bytes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


# ── Request bodies ──────────────────────────────────────────────────────────


ReviewKind = Literal["annotation", "ai_event"]


class ApproveOutput(BaseModel):
    """One destination an approval is sent to (D1, D3, P2)."""

    model_config = ConfigDict(extra="forbid")

    destination_id: uuid.UUID
    # `vms`: the Event integrations envelope. `qa_event_updated`: the shape
    # the QA app's downstream consumers already read.
    format: Literal["vms", "qa_event_updated"] = "vms"
    kinds: list[ReviewKind] = Field(default_factory=lambda: ["annotation", "ai_event"],
                                    min_length=1, max_length=2)


class RejectOutput(BaseModel):
    """Where a rejection goes: one Label Studio destination, as a false positive (D2)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    destination_id: Optional[uuid.UUID] = None
    kinds: list[ReviewKind] = Field(default_factory=lambda: ["annotation", "ai_event"],
                                    min_length=1, max_length=2)


class QualityConfigBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_annotations: bool = False
    review_ai_events: bool = False
    ai_activities: list[str] = Field(default_factory=list, max_length=200)
    # One hour to 90 days. Below an hour nobody can clear a queue; above 90
    # days a "review window" has become a retention policy nobody chose.
    review_window_minutes: int = Field(default=10080, ge=60, le=129600)
    # 0 turns folding off. Above a day it stops being "the same incident".
    ai_dedupe_minutes: int = Field(default=10, ge=0, le=1440)
    # Below 1 nothing could ever be queued; above 10,000 an hour no person is
    # reviewing it and the cap has stopped protecting anyone.
    ai_hourly_cap: int = Field(default=100, ge=1, le=10000)
    # MiB of kept AI-event frames in total. 100 MiB is a few hundred stills;
    # 100 GiB is more than one appliance's object store should give a queue.
    evidence_max_mb: int = Field(default=2048, ge=100, le=102400)
    # What a decision sends. None (omitted) leaves the saved value alone, so a
    # client that only knows the older fields cannot wipe them by saving.
    on_approve: Optional[list[ApproveOutput]] = Field(default=None, max_length=20)
    on_reject: Optional[RejectOutput] = None

    @field_validator("on_approve")
    @classmethod
    def _one_each(cls, value):
        if value is not None and len({o.destination_id for o in value}) != len(value):
            raise ValueError("each destination can be listed once")
        return value

    @field_validator("ai_activities")
    @classmethod
    def _keys(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for key in value:
            key = key.strip()
            if not key or len(key) > 64:
                raise ValueError("activity keys are 1 to 64 characters")
            if key not in out:
                out.append(key)
        return out


class QualityDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    # The revision the reviewer was looking at. Required: a decision that does
    # not say what it saw cannot be checked for staleness.
    revision: int = Field(ge=1)
    reason: Optional[str] = Field(default=None, max_length=1000)


class QualityBulkItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    revision: int = Field(ge=1)


class QualityBulkRejectBody(BaseModel):
    """Reject several items at once. Reject only: an approval can send a frame
    off the appliance, so each one is looked at on its own."""

    model_config = ConfigDict(extra="forbid")

    items: list[QualityBulkItem] = Field(min_length=1, max_length=200)
    reason: Optional[str] = Field(default=None, max_length=1000)
