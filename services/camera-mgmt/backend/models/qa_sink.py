"""QA review sink (migration 053)."""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


# ── QA review sink (migration 053) ──────────────────────────────────────────


class QaSinkConfig(Base):
    """Where operator-drawn annotations go for external human review.

    SINGLETON — `id` is pinned to 1 by a check constraint. See migration 053
    for why the destination is one row rather than one per camera.

    THE TWO TOPIC COLUMNS ARE NOT THE SAME THING and the names are the only
    warning the next reader gets. `kafka_topic` is the Kafka topic this
    appliance produces to, and it must be one the remote consumer subscribes
    to. `payload_topic` is a string carried INSIDE the message that the remote
    side uses to decide how to treat the event. Setting one to the other's
    value produces a sink that reports success and delivers nothing.
    """

    __tablename__ = "qa_sink_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    delivery_method: Mapped[str] = mapped_column(String(16), nullable=False, default="kafka")
    message_format: Mapped[str] = mapped_column(String(32), nullable=False, default="review_legacy")
    webhook_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    webhook_token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    bootstrap_servers: Mapped[str] = mapped_column(Text, nullable=False, default="")
    kafka_topic: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload_topic: Mapped[str] = mapped_column(
        Text, nullable=False, default="vms_annotation")
    severity: Mapped[str] = mapped_column(String(32), nullable=False, default="low")

    sasl_mechanism: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    sasl_username: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sasl_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    use_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    s3_bucket: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    s3_prefix: Mapped[str] = mapped_column(Text, nullable=False, default="")
    public_base_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Where the short clip of each annotation goes (migration 062). Null or
    # empty means no video is published, which is how every sink behaved before
    # this column existed.
    s3_video_prefix: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # The sink's OWN S3 credentials (migration 054). All three null means "use
    # the environment", which is what every appliance did before they existed —
    # see the migration for why the dataset mirror's key is the wrong one to
    # reuse here.
    aws_access_key_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    aws_secret_access_key_enc: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True)
    aws_region: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    class_map: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class QaPublishOutbox(Base):
    """One annotation waiting to reach the QA queue, or the record that it did.

    `annotation_id` is the primary key and a CASCADE foreign key, which is what
    makes at-most-once enqueueing and privacy-correct deletion structural
    rather than remembered. `payload` is frozen at enqueue time so a retry
    sends what the first attempt sent, even if the config changed in between.
    """

    __tablename__ = "qa_publish_outbox"

    annotation_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("annotations.id", ondelete="CASCADE"), primary_key=True)
    destination: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # The objects this publish put in the bucket — the frame as captured, and
    # the copy with the box burned on. Kept so deletion has something to
    # delete: without them the images outlive every record of why they exist.
    # `labelled_image_key` is null on rows published before migration 060,
    # which had only the one object.
    image_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    labelled_image_key: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True)
    # The clip, when one was stored (migration 062). Null when the video prefix
    # was off at enqueue, or the NVR had no footage and the message went out
    # without one.
    video_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
    sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)


class QaSinkConfigBody(BaseModel):
    """What an administrator can set from Administration -> Annotation Publishing.

    `sasl_password` is write-only: it arrives here and is never returned by the
    GET, the same contract camera credentials have. Omitting it on an update
    leaves the stored one alone — otherwise every unrelated edit to the class
    map would silently clear the broker password.
    """

    model_config = ConfigDict(extra="forbid")

    delivery_method: Literal["kafka", "webhook"] = "kafka"
    message_format: Literal["review_legacy", "annotation_v1"] = "review_legacy"
    webhook_url: Optional[str] = Field(default=None, max_length=2048)
    webhook_token: Optional[str] = Field(default=None, max_length=4096, exclude=True, repr=False)

    @field_validator("webhook_url")
    @classmethod
    def _webhook_url(cls, value):
        if not value:
            return None
        from urllib.parse import urlsplit
        value = value.strip()
        try:
            parsed = urlsplit(value)
            parsed.port
        except ValueError:
            raise ValueError("Enter a valid HTTPS webhook URL") from None
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.fragment or parsed.query
                or any(c.isspace() or ord(c) < 32 for c in value)):
            raise ValueError("Webhook URL must use HTTPS without credentials, query parameters or fragments")
        return value

    @field_validator("webhook_token")
    @classmethod
    def _webhook_token(cls, value):
        if value and any(ord(c) < 33 or ord(c) > 126 for c in value):
            raise ValueError("Bearer token must contain printable ASCII without whitespace")
        return value

    enabled: bool = False
    bootstrap_servers: str = Field(default="", max_length=1000)
    kafka_topic: str = Field(default="", max_length=255)
    payload_topic: str = Field(default="vms_annotation", min_length=1, max_length=255)
    severity: str = Field(default="low", max_length=32)

    sasl_mechanism: Optional[Literal["PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"]] = None
    sasl_username: Optional[str] = Field(default=None, max_length=255)
    sasl_password: Optional[str] = Field(default=None, max_length=512)
    use_tls: bool = False

    s3_bucket: Optional[str] = Field(default=None, max_length=63)
    s3_prefix: str = Field(default="", max_length=512)
    public_base_url: Optional[str] = Field(default=None, max_length=512)
    # Blank turns video publishing off.
    s3_video_prefix: Optional[str] = Field(default=None, max_length=512)

    # BOTH halves of the S3 credential are write-only and behave exactly like
    # `sasl_password`: omitted means "keep the stored one", empty string means
    # "clear it". The key ID is hidden alongside the secret rather than shown,
    # because it names a live credential — it is the half an attacker needs to
    # know WHICH key to go looking for, and a screenshot of this form should
    # not identify the account's keys.
    aws_access_key_id: Optional[str] = Field(default=None, max_length=128)
    aws_secret_access_key: Optional[str] = Field(default=None, max_length=256)
    aws_region: Optional[str] = Field(default=None, max_length=64)

    class_map: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _enabled_needs_a_destination(self) -> "QaSinkConfigBody":
        """Refuse to switch on a sink that cannot possibly deliver.

        Every one of these is silent at runtime if it is missing: no brokers
        means the producer never connects, no topic means messages go nowhere,
        no bucket means the reviewer opens a broken image. An operator who ticks
        "enabled" on a blank form should be told now, not discover it from an
        outbox that never drains.
        """
        if not self.enabled:
            return self
        missing = [
            name for name, value in (
                ("brokers", self.bootstrap_servers.strip() if self.delivery_method == "kafka" else "unused"),
                ("Kafka topic", self.kafka_topic.strip() if self.delivery_method == "kafka" else "unused"),
                ("webhook URL", self.webhook_url if self.delivery_method == "webhook" else "unused"),
                ("S3 bucket", (self.s3_bucket or "").strip()),
            ) if not value
        ]
        if missing:
            raise ValueError(
                "Cannot enable annotation publishing without " + ", ".join(missing) + ".")
        return self

    @field_validator("class_map")
    @classmethod
    def _sane_class_map(cls, value: dict[str, str]) -> dict[str, str]:
        for key, mapped in value.items():
            if not re.fullmatch(r"[a-z0-9_]{1,64}", key or ""):
                raise ValueError(
                    f"'{key}' is not a label class key — keys are lowercase "
                    f"letters, digits and underscores.")
            if not (mapped or "").strip() or len(mapped) > 120:
                raise ValueError(
                    f"The subcategory for '{key}' must be 1 to 120 characters.")
        return value


class QaSinkConfigResponse(BaseModel):
    """The config as the browser sees it. NEVER carries the SASL password.

    `sasl_password_set` is the half of that secret it is safe to show: the form
    needs to render "a password is stored" differently from "no password", and
    a boolean answers that without the value leaving the appliance.
    """

    delivery_method: Literal["kafka", "webhook"] = "kafka"
    message_format: Literal["review_legacy", "annotation_v1"] = "review_legacy"
    webhook_url: Optional[str] = None
    webhook_token_set: bool = False
    enabled: bool
    bootstrap_servers: str
    kafka_topic: str
    payload_topic: str
    severity: str
    sasl_mechanism: Optional[str] = None
    sasl_username: Optional[str] = None
    sasl_password_set: bool = False
    use_tls: bool = False
    s3_bucket: Optional[str] = None
    s3_prefix: str = ""
    public_base_url: Optional[str] = None
    s3_video_prefix: Optional[str] = None
    # Two booleans, no values. Same contract as `sasl_password_set`: the form
    # has to distinguish "stored" from "not set" for each half, and a boolean
    # answers that without either half leaving the appliance.
    aws_access_key_id_set: bool = False
    aws_secret_access_key_set: bool = False
    aws_region: Optional[str] = None
    # True when this sink has no credentials of its own and is therefore
    # signing with the appliance's environment key. The form says so out loud:
    # otherwise two blank fields look like a misconfiguration rather than the
    # supported default.
    aws_uses_environment: bool = True
    class_map: dict[str, str] = Field(default_factory=dict)
    updated_by: Optional[str] = None
    updated_at: Optional[datetime] = None

    @classmethod
    def from_row(cls, row: Optional["QaSinkConfig"]) -> "QaSinkConfigResponse":
        # A missing row is a real, expected state on a fresh appliance — the
        # defaults below ARE the answer, not a placeholder for one.
        if row is None:
            return cls(enabled=False, bootstrap_servers="", kafka_topic="",
                       payload_topic="vms_annotation", severity="low")
        return cls(
            delivery_method=row.delivery_method or "kafka",
            message_format=row.message_format or "review_legacy",
            webhook_url=row.webhook_url, webhook_token_set=bool(row.webhook_token_enc),
            enabled=row.enabled, bootstrap_servers=row.bootstrap_servers,
            kafka_topic=row.kafka_topic, payload_topic=row.payload_topic,
            severity=row.severity, sasl_mechanism=row.sasl_mechanism,
            sasl_username=row.sasl_username,
            sasl_password_set=bool(row.sasl_password_enc),
            use_tls=row.use_tls, s3_bucket=row.s3_bucket,
            s3_prefix=row.s3_prefix, public_base_url=row.public_base_url,
            s3_video_prefix=row.s3_video_prefix,
            aws_access_key_id_set=bool((row.aws_access_key_id or "").strip()),
            aws_secret_access_key_set=bool(row.aws_secret_access_key_enc),
            aws_region=row.aws_region,
            aws_uses_environment=not (row.aws_access_key_id or "").strip(),
            class_map=dict(row.class_map or {}), updated_by=row.updated_by,
            updated_at=row.updated_at)
