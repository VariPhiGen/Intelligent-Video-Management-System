"""Optional outbound event integrations."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


# Optional outbound event integrations. Credentials stay encrypted in snapshots.
class EventDestination(Base):
    __tablename__ = "event_destinations"
    __table_args__ = (CheckConstraint("kind IN ('webhook','telegram','slack','kafka','email','sftp','labelstudio')"),)
    id: Mapped[uuid.UUID] = mapped_column(PGUUID, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(16))
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    secret_enc: Mapped[Optional[str]] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    media: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_insecure: Mapped[bool] = mapped_column(Boolean, default=False)
    rate_per_min: Mapped[int] = mapped_column(Integer, default=60)
    max_age_s: Mapped[Optional[int]] = mapped_column(Integer)
    next_send_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EventSubscription(Base):
    __tablename__ = "event_subscriptions"
    id: Mapped[uuid.UUID] = mapped_column(PGUUID, primary_key=True, default=uuid.uuid4)
    destination_id: Mapped[uuid.UUID] = mapped_column(PGUUID, ForeignKey("event_destinations.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    types: Mapped[list] = mapped_column(ARRAY(String))
    filters: Mapped[dict] = mapped_column(JSONB, default=dict)
    cooldown_s: Mapped[Optional[int]] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EventOutbox(Base):
    __tablename__ = "event_outbox"
    __table_args__ = (Index("ix_event_unrouted", "seq", postgresql_where=text("routed_at IS NULL")),
                      # A Quality review's decision messages, by review id (087).
                      Index("ix_event_outbox_quality_subject", "subject_id",
                            postgresql_where=text("type IN ('quality.approved', 'quality.rejected')")))
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_id: Mapped[uuid.UUID] = mapped_column(PGUUID, unique=True)
    type: Mapped[str] = mapped_column(String(40))
    subject_id: Mapped[str] = mapped_column(String(80))
    camera_id: Mapped[Optional[uuid.UUID]] = mapped_column(PGUUID)
    envelope: Mapped[dict] = mapped_column(JSONB)
    routes: Mapped[list] = mapped_column(JSONB, default=list)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    routed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # The pull feed's cursor. Stamped by the (serialised) router, so it commits
    # in order and a reader can never skip a row — see migration 066.
    feed_seq: Mapped[Optional[int]] = mapped_column(BigInteger)


class EventDelivery(Base):
    __tablename__ = "event_deliveries"
    __table_args__ = (UniqueConstraint("outbox_seq", "destination_id"),
        CheckConstraint("state IN ('pending','sending','sent','retrying','failed','expired','suppressed')"),
        Index("ix_event_due", "state", "next_attempt_at"),
        Index("ix_event_destination_queue", "destination_id", "outbox_seq", postgresql_where=text("state IN ('pending','retrying','sending')")))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    outbox_seq: Mapped[int] = mapped_column(BigInteger, ForeignKey("event_outbox.seq", ondelete="CASCADE"))
    destination_id: Mapped[uuid.UUID] = mapped_column(PGUUID, ForeignKey("event_destinations.id", ondelete="CASCADE"))
    destination: Mapped[dict] = mapped_column(JSONB)
    subscription_ids: Mapped[list] = mapped_column(ARRAY(PGUUID))
    state: Mapped[str] = mapped_column(String(12), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_owner: Mapped[Optional[str]] = mapped_column(String(64))
    lease_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    provider_ref: Mapped[Optional[str]] = mapped_column(String(120))
    media: Mapped[Optional[str]] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class EventCooldown(Base):
    __tablename__ = "event_cooldowns"
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EventIntegrationSettings(Base):
    __tablename__ = "event_integration_settings"
    __table_args__ = (CheckConstraint("id = 1"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    feed_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    purged_through: Mapped[int] = mapped_column(BigInteger, default=0)
    # Base of playback links; NULL falls back to EVENTS_PUBLIC_BASE_URL (067).
    public_base_url: Mapped[Optional[str]] = mapped_column(Text)
    # The site mail server every email destination sends through (068). The
    # password is encrypted apart from the JSON so it is never echoed back.
    smtp: Mapped[Optional[dict]] = mapped_column(JSONB)
    smtp_secret_enc: Mapped[Optional[str]] = mapped_column(Text)


class EventMedia(Base):
    """The snapshot taken for one event, once, reused by every retry (068)."""
    __tablename__ = "event_media"
    outbox_seq: Mapped[int] = mapped_column(BigInteger, ForeignKey("event_outbox.seq", ondelete="CASCADE"), primary_key=True)
    #: ready | skipped | unavailable | spool_full
    state: Mapped[str] = mapped_column(String(16))
    source: Mapped[Optional[str]] = mapped_column(String(24))
    caption: Mapped[Optional[str]] = mapped_column(Text)
    captured_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[Optional[str]] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[Optional[bytes]] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
