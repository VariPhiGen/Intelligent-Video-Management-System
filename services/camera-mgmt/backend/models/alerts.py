"""Alerts, automation rules, and their API schemas."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class Alert(Base):
    """A detection (or several) that matched a rule and needs human attention.

    Small working set with a state machine, in contrast to AnalyticsEvent's
    bulk. ``resolution`` is the column that makes per-rule false-positive
    reporting possible at all — it cannot be reconstructed after the fact, so it
    exists from the first row even though nothing writes it yet.

    ``rule_id`` has no FK until migration 023 brings the rules engine; the rule
    schema depends on how conditions get expressed and guessing it now would
    cost a re-migration. ``rule_name`` is denormalised so a historical alert
    still reads correctly once its rule is renamed or deleted.
    """

    __tablename__ = "alerts"
    __table_args__ = (
        Index("ix_alerts_state_time", "state", text("triggered_at DESC")),
        Index("ix_alerts_camera_time", "camera_id", text("triggered_at DESC")),
        Index(
            "ix_alerts_rule_time",
            "rule_id",
            text("triggered_at DESC"),
            postgresql_where=text("rule_id IS NOT NULL"),
        ),
        Index("ix_alerts_event_ids", "event_ids", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    rule_id: Mapped[Optional[uuid.UUID]] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    rule_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # The detection(s) behind this alert — an array rather than a join table:
    # compound alerts cite a handful of events, never thousands.
    event_ids: Mapped[list] = mapped_column(
        ARRAY(PGUUID(as_uuid=True)),
        nullable=False,
        default=list,
        server_default=text("'{}'::uuid[]"),
    )
    # Denormalised from the triggering event — every operator view filters by
    # camera, and joining through an array to reach it would be absurd.
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False
    )
    severity: Mapped[str] = mapped_column(
        String(16), nullable=False, default="info", server_default="info"
    )
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="new", server_default="new"
    )
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acknowledged_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    assigned_to: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # true_positive|false_positive|duplicate|no_action
    resolution: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    resolution_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Verification (VLM or human) — nullable now, populated when verification
    # lands. Cheap to carry; painful to backfill.
    verified_by: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    verdict: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    verdict_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Per-transport delivery receipts, so "was anyone actually told?" is
    # answerable without correlating against service logs.
    notified: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # Evidence lock: while true, neither this alert nor the footage it cites may
    # be aged out. Blocking camera deletion while holds exist is an app-layer
    # check (the FK above still cascades).
    legal_hold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AlertRule(Base):
    """An operator's rule: when THIS activity happens THERE, raise an alert.

    `mode` defaults to 'log_only' and that is the whole safety story for a
    feature that will eventually open gates — a rule nobody has reviewed raises
    its alert and records what it would have done, and moves nothing. Arming is
    a separate, audited authority (`rule_manage`), never a patchable field.

    `activity` is a soft reference to AnalyticsActivityType.key, not a FK, for
    the same reason AnalyticsEvent.activity is: the catalogue changes under the
    pipeline and a rule for a withdrawn type must stay readable rather than
    disappear (migration 039).
    """

    __tablename__ = "alert_rules"
    __table_args__ = (
        CheckConstraint("mode IN ('log_only','armed')", name="ck_alert_rules_mode"),
        CheckConstraint("scope_kind IN ('camera','zone','any')",
                        name="ck_alert_rules_scope_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    mode: Mapped[str] = mapped_column(
        String(12), nullable=False, default="log_only", server_default="log_only"
    )
    activity: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_value: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    # NULL = accept events the detector scored no confidence for. Distinct from
    # 0.0, which would accept everything.
    min_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    conditions: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    cooldown_s: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default="60"
    )
    max_event_age_s: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default="30"
    )
    severity: Mapped[str] = mapped_column(
        String(16), nullable=False, default="info", server_default="info"
    )
    actions: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # NULL = always armed, and the ONLY value that means always. A present but
    # empty or malformed schedule means not armed — see services/rules/rules.py.
    active_hours: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


# ── Automation rules (migration 039) ─────────────────────────────────────────
# What a rule is allowed to SAY, validated at the door. An action shape that is
# merely stored — because the column is JSONB and anything fits — becomes a rule
# that looks fully configured in the UI and silently never does a thing. So the
# union below is closed and discriminated, and an unknown `type` is a 422.


class PeripheralAction(BaseModel):
    """Switch a device. `peripheral` is a peripherals slug, resolved by the
    bridge at fire time; the alert records what the bridge reported."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["peripheral"]
    peripheral: str = Field(min_length=1, max_length=120)
    command: str = Field(min_length=1, max_length=40)
    # A momentary pulse: hold `command` for this long, then send `then`.
    # With `until`, for_seconds is the hold's safety cap (default 600).
    for_seconds: Optional[int] = Field(default=None, ge=1, le=600)
    then: Optional[str] = Field(default=None, max_length=40)
    # Hold `command` until the zone that triggered the rule has been empty for
    # `grace_s` seconds, then send `then` (bridge/pending.py: hold).
    until: Optional[Literal["zone_empty"]] = None
    grace_s: Optional[int] = Field(default=None, ge=0, le=60)

    @model_validator(mode="after")
    def _a_pulse_needs_its_close(self) -> "PeripheralAction":
        # A barrier told to open for 8 seconds with nothing to send afterwards
        # is a barrier that stays open. Unstorable, rather than discovered on
        # site.
        if self.for_seconds is not None and not self.then:
            raise ValueError(
                "for_seconds needs `then`: a pulse with no follow-up command "
                "leaves the device held in its first state")
        if self.until is not None and not self.then:
            raise ValueError(
                "until needs `then`: a hold with no follow-up command never ends")
        return self


class WebhookAction(BaseModel):
    """Call out to a pre-registered URL. `url_ref` names a stored endpoint
    rather than carrying a URL, so a rule row can never become an SSRF
    primitive an operator typed."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["webhook"]
    url_ref: str = Field(min_length=1, max_length=120)


#: Discriminated on `type`. There is deliberately no email/SMS/push member —
#: see spec 4.3: notification transports are not P1, and offering one that
#: silently does nothing is worse than not offering it.
Action = Annotated[Union[PeripheralAction, WebhookAction], Field(discriminator="type")]


def check_scope_pairing(scope_kind: Optional[str], scope_value: Optional[str]) -> None:
    """Mirror of ck_alert_rules_scope_value, enforced here so the operator gets
    a message instead of an IntegrityError.

    A camera- or zone-scoped rule with no value matches nothing while looking
    completely configured, and an `any`-scoped rule carrying one is telling the
    reader something that is not true.
    """
    if scope_kind == "any" and scope_value is not None:
        raise ValueError(
            "an 'any' rule applies everywhere, so it must not name a scope_value")
    if scope_kind in ("camera", "zone") and not scope_value:
        raise ValueError(
            f"a {scope_kind}-scoped rule must name the {scope_kind} it watches, "
            f"or it matches nothing")


class AlertRuleIn(BaseModel):
    """A new rule, as an operator states it.

    NOTE WHAT IS ABSENT: `mode`. A rule is always created log_only and is armed
    through its own endpoint, which audits as `rule.armed`. This is the same
    exclusion PeripheralIn makes for `last_state`, for the same reason — a field
    that grants an authority must not be settable as a side effect of a write
    that looks like configuration.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    activity: str = Field(min_length=1, max_length=64)
    scope_kind: Literal["camera", "zone", "any"] = "any"
    scope_value: Optional[str] = Field(default=None, max_length=160)
    # NULL accepts events the detector scored no confidence for, which is a
    # different thing from 0.0 — see services/rules/rules.py.
    min_confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    conditions: dict[str, Any] = Field(default_factory=dict)
    cooldown_s: int = Field(default=60, ge=0, le=86400)
    max_event_age_s: int = Field(default=30, ge=1, le=86400)
    severity: Literal["info", "warning", "critical"] = "info"
    actions: list[Action] = Field(default_factory=list)
    active_hours: Optional[dict[str, Any]] = None
    enabled: bool = True

    @field_validator("name", "activity", "scope_value")
    @classmethod
    def _strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @model_validator(mode="after")
    def _scope_is_coherent(self) -> "AlertRuleIn":
        check_scope_pairing(self.scope_kind, self.scope_value)
        return self


class AlertRulePatch(BaseModel):
    """Partial update. Same exclusion as AlertRuleIn: `mode` is not here, and
    `extra="forbid"` means asking for it is a 422 rather than a field quietly
    dropped from a request that returns 200."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    activity: Optional[str] = Field(default=None, min_length=1, max_length=64)
    scope_kind: Optional[Literal["camera", "zone", "any"]] = None
    scope_value: Optional[str] = Field(default=None, max_length=160)
    min_confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    conditions: Optional[dict[str, Any]] = None
    cooldown_s: Optional[int] = Field(default=None, ge=0, le=86400)
    max_event_age_s: Optional[int] = Field(default=None, ge=1, le=86400)
    severity: Optional[Literal["info", "warning", "critical"]] = None
    actions: Optional[list[Action]] = None
    active_hours: Optional[dict[str, Any]] = None
    enabled: Optional[bool] = None

    @field_validator("name", "activity", "scope_value")
    @classmethod
    def _strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


class AlertRuleOut(BaseModel):
    """A rule as the SPA sees it. `mode` is read-only here and everywhere."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    enabled: bool
    mode: str
    activity: str
    scope_kind: str
    scope_value: Optional[str] = None
    min_confidence: Optional[float] = None
    conditions: dict[str, Any] = Field(default_factory=dict)
    cooldown_s: int
    max_event_age_s: int
    severity: str
    # Plain `list`, not `list[Action]`: a rule stored before the union gained or
    # lost a member must stay READABLE. Validating on the way out would make an
    # old row a 500 on a screen whose whole job is to show it to somebody.
    actions: list[Any] = Field(default_factory=list)
    active_hours: Optional[dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime
    created_by: Optional[str] = None


class AlertOut(BaseModel):
    """An alert as the trigger log shows it.

    `notified` rides along because it is the only place that records what each
    action actually did — a refusal such as `no_binding` or a driver error —
    and the UI must be able to say so rather than implying the gate opened.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rule_id: Optional[uuid.UUID] = None
    rule_name: Optional[str] = None
    event_ids: list[uuid.UUID] = Field(default_factory=list)
    camera_id: uuid.UUID
    severity: str
    state: str
    triggered_at: datetime
    acknowledged_at: Optional[datetime] = None
    acknowledged_by: Optional[str] = None
    resolved_at: Optional[datetime] = None
    resolved_by: Optional[str] = None
    resolution: Optional[str] = None
    resolution_note: Optional[str] = None
    notified: dict[str, Any] = Field(default_factory=dict)
    legal_hold: bool = False
