"""Peripheral bindings, Home Assistant connection, pending actions."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal, Optional, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class BindingIn(BaseModel):
    """What an operator supplies for a binding.

    `secret` is WRITE-ONLY — there is no matching field on BindingOut. A secret
    that round-trips through a GET is a secret in a browser's memory, a proxy
    log and a screenshot.
    """

    model_config = ConfigDict(extra="forbid")

    driver: Literal["mqtt", "homeassistant", "webhook"]
    address: str = Field(min_length=1, max_length=255)
    config: dict[str, Any] = Field(default_factory=dict)
    state_topic: Optional[str] = Field(default=None, max_length=255)
    secret: Optional[str] = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _addressing_is_coherent(self) -> "BindingIn":
        # Validated here as well as by the CHECK constraint: the constraint
        # catches the equality form of a topic loop, this catches the wildcard
        # forms, and an operator deserves a 422 naming the reason rather than a
        # 500 out of the database.
        if self.driver == "mqtt":
            from ..services.bridge.mqtt import validate_topics
            reason = validate_topics(self.address, self.state_topic)
            if reason:
                raise ValueError(reason)
        elif self.state_topic:
            # HA state arrives over its own WebSocket and a webhook is outbound
            # only. A state topic on either is configuration nobody can honour,
            # and storing it would promise a wall update that never comes.
            raise ValueError("state_topic is only meaningful for the mqtt driver")
        return self


class BindingOut(BaseModel):
    """Note what is absent: `secret`. Deliberately."""

    model_config = ConfigDict(from_attributes=True)

    driver: str
    address: str
    config: dict[str, Any] = Field(default_factory=dict)
    state_topic: Optional[str] = None
    verified_at: Optional[datetime] = None
    verify_error: Optional[str] = None


class CommandIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str = Field(min_length=1, max_length=40)
    params: dict[str, Any] = Field(default_factory=dict)


class PeripheralBinding(Base):
    """How the bridge reaches one peripheral.

    Separate from `Peripheral` on purpose: 029 established that the peripherals
    row holds what a PERSON can know, and this is what a MACHINE needs. Keeping
    them apart also means an operator who only curates the inventory sees an
    unchanged API, and a binding can be replaced without touching the map pins
    that FK to the peripheral.

    The primary key is the peripheral id, so one device has at most one binding.
    Two would mean two answers to "where does this live" and the second would be
    silently unused.

    `secret_enc` is Fernet ciphertext (backend/crypto.py). There is deliberately
    no plaintext column to read instead by mistake.
    """

    __tablename__ = "peripheral_bindings"
    __table_args__ = (
        CheckConstraint("driver IN ('mqtt','homeassistant','webhook')",
                        name="ck_bindings_driver"),
        CheckConstraint("state_topic IS NULL OR state_topic <> address",
                        name="ck_bindings_no_loop"),
    )

    peripheral_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("peripherals.id", ondelete="CASCADE"),
        primary_key=True)
    driver: Mapped[str] = mapped_column(String(24), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    config: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    # NULL = a write-only device. A relay that reports nothing back is still
    # worth driving; it simply never contributes to last_state.
    state_topic: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # NULL = never confirmed. An unverified binding refuses to actuate, because
    # HA entity ids move between releases and a silent no-op is worse than a
    # loud refusal.
    verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    verify_error: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 nullable=False)


class IntegrationCredential(Base):
    """Where an integration lives and how to authenticate to it (migration 081).

    One row per integration, keyed by name. `secret_enc` is Fernet ciphertext;
    as with bindings, there is deliberately no plaintext column.
    """

    __tablename__ = "integration_credentials"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    url: Mapped[str] = mapped_column(String(255), nullable=False)
    secret_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 nullable=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class HaConnectionIn(BaseModel):
    """What an admin supplies. `token` is WRITE-ONLY: HaConnectionOut has no
    such field. Omitted on a save, the stored token is kept — so the URL can
    be corrected without pasting the token again."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=255)
    token: Optional[str] = Field(default=None, min_length=1, max_length=2000)

    @field_validator("url")
    @classmethod
    def _http_url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        return v


class HaConnectionOut(BaseModel):
    """What the connection panel shows. Never the token — only whether one
    is set, and where the live configuration came from."""

    #: ui — saved here; env — HA_URL/HA_TOKEN; none — nothing configured.
    source: Literal["ui", "env", "none"]
    url: Optional[str] = None
    token_set: bool = False
    #: The driver's own answer: connected / offline / not_configured.
    state: str
    #: Why it is offline: unreachable / unauthorized / http_<code>.
    error: Optional[str] = None
    updated_at: Optional[datetime] = None
    updated_by: Optional[str] = None


# The closed list ck_peripherals_category enforces (migrations 029, 058). The
# SPA keys icons and actions off it, so a value here needs one there too.
PeripheralCategory = Literal["Lighting", "Access control", "Audio · Sensors",
                             "Automation", "Climate · Utilities"]


PERIPHERAL_CATEGORIES: tuple[str, ...] = get_args(PeripheralCategory)


class HaImportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: str = Field(min_length=3, max_length=255)
    #: Defaults to HA's friendly name.
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    #: Defaults from the entity's domain — see routers/homeassistant.py.
    category: Optional[PeripheralCategory] = None
    location: Optional[str] = Field(default=None, max_length=160)


class HaImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[HaImportItem] = Field(min_length=1, max_length=64)


class PendingAction(Base):
    """The follow-up half of a pulse, made durable.

    "Open the barrier for 8 seconds" is two commands across four workers. This
    row is written BEFORE the first half executes, so a crash between them
    leaves evidence rather than silence.

    DEFENCE IN DEPTH, NOT THE SAFETY MECHANISM. The PLC owns the authoritative
    timeout that closes the barrier (spec 11) and no deployment should depend on
    this instead of it. What this buys is that a deploy does not leave a gate
    open with no record of why.
    """

    __tablename__ = "pending_actions"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pending','claimed','done','failed','abandoned')",
            name="ck_pending_state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    # NULL for a manual pulse from the Status panel — no alert behind it.
    alert_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("alerts.id", ondelete="CASCADE"),
        nullable=True)
    peripheral_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("peripherals.id", ondelete="CASCADE"),
        nullable=False)
    command: Mapped[str] = mapped_column(String(40), nullable=False)
    params: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                             nullable=False)
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False,
                                          default=0, server_default="0")
    state: Mapped[str] = mapped_column(String(16), nullable=False,
                                       default="pending",
                                       server_default="pending")
    last_error: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    # "Hold until the zone is empty" (migration 080). NULL on an ordinary
    # pulse; on a hold, `due_at` is the safety cap and bridge/pending.py's
    # hold loop pulls it forward once the zone has been empty for the grace.
    hold_camera: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    hold_zone: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    hold_grace_s: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True)
    empty_since: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)


class HaPlacement(BaseModel):
    """One HA peripheral pinned to a plan: its peripherals id and a normalized
    image position, the same 0–1 convention camera placement uses."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=120)
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)


class HaPlacementsBody(BaseModel):
    """Replace a sitemap's HA placements wholesale — an empty list clears them.

    Whole-list rather than per-device PATCH because the Map tab always holds
    the full set in hand, and a replace can't leave the plan half-updated if
    two operators save at once: last write wins, visibly."""

    devices: list[HaPlacement] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _unique_ids(self) -> "HaPlacementsBody":
        ids = [d.id for d in self.devices]
        if len(ids) != len(set(ids)):
            raise ValueError("each device can be placed at most once per map")
        return self
