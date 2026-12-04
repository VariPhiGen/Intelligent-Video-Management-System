"""Camera, discovery, analytics-config and schedule API schemas."""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .core import (
    Camera,
)
from .enums import (
    CameraStage,
)
from .validators import (
    validate_device_address,
    validate_slug_format,
)


# ─── Pydantic Schemas ─────────────────────────────────────────────────────────

class CameraCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    rtsp_url: str = Field(min_length=10)
    slug: Optional[str] = Field(default=None, description="Leave blank to auto-generate")
    sensor_id: Optional[uuid.UUID] = Field(default=None, description="External sensor UUID")
    # The camera's OWN address, for ONVIF. Defaults to the RTSP URL's host, which
    # is right for a camera addressed directly and wrong whenever the stream is
    # re-published by something else (a relay, an NVR channel, a bridge): that
    # URL's host is the re-publisher, which speaks no ONVIF. Supply it here —
    # including as an `ip` column in a bulk CSV — when the two differ.
    ip: Optional[str] = Field(
        default=None,
        description="Camera's own IP/hostname for ONVIF; defaults to the RTSP URL's host",
    )
    enabled: bool = True
    recording: bool = Field(default=True, description="Record this camera on the NVR")
    metadata: dict[str, Any] = Field(default_factory=dict)
    # DPDP purpose-binding — required to register (validated in the handler).
    lawful_basis: Optional[str] = None
    purpose: Optional[str] = Field(default=None, max_length=2000)
    notice_posted: bool = False
    # STQC/BIS-ER posture. Optional at create — unlike lawful_basis this never
    # blocks registration; omitting it leaves the camera honestly "unknown".
    stqc_status: Optional[str] = None
    stqc_certificate_no: Optional[str] = Field(default=None, max_length=128)
    stqc_valid_until: Optional[date] = None

    @field_validator("rtsp_url")
    @classmethod
    def _rtsp_scheme(cls, v: str) -> str:
        if not v.startswith(("rtsp://", "rtsps://")):
            raise ValueError("rtsp_url must start with rtsp:// or rtsps://")
        return v

    @field_validator("ip", mode="before")
    @classmethod
    def _device_address(cls, v: Optional[str]) -> Optional[str]:
        return validate_device_address(v)

    @field_validator("slug", mode="before")
    @classmethod
    def _slug_fmt(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        return validate_slug_format(v)


class CameraUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    rtsp_url: Optional[str] = None
    sensor_id: Optional[uuid.UUID] = None
    enabled: Optional[bool] = None
    recording: Optional[bool] = None
    motion_detection: Optional[bool] = None
    motion_sensitivity: Optional[Literal["low", "medium", "high"]] = None
    search_indexing: Optional[bool] = None
    # "face" is accepted but is NOT in the default set below: measured on this
    # appliance, a usable face appears on ~4% of person passes, so the domain is
    # something an operator turns on for a close-range camera, not something
    # every camera inherits. See services/analytics/analytics/face_embedding.py.
    search_domains: Optional[list[Literal["person", "vehicles", "plate", "face"]]] = None
    # How long the NVR keeps this camera's footage, in MINUTES. 0 resets to
    # the appliance default; omitted/None leaves it unchanged.
    retention_minutes: Optional[int] = Field(default=None, ge=0, le=3650 * 1440)
    # DEPRECATED day-spelling of the same field, still accepted so scripted
    # callers written against the pre-minutes API keep working. The router
    # converts it to minutes at the edge and never stores it; sending both is
    # rejected rather than resolved by a silent precedence rule, because a
    # caller that disagrees with itself about a deletion deadline should be
    # told so rather than have one of its two answers picked for it.
    retention_days: Optional[int] = Field(default=None, ge=0, le=3650)
    # Why this retention period is set (DPDP purpose-binding). Recorded on the
    # camera and echoed into the retention.changed audit entry.
    retention_justification: Optional[str] = Field(default=None, max_length=1000)
    # DPDP lawful basis / purpose / notice — editable after onboarding.
    lawful_basis: Optional[str] = None
    purpose: Optional[str] = Field(default=None, max_length=2000)
    notice_posted: Optional[bool] = None
    # STQC/BIS-ER posture — editable after onboarding, which is the common path:
    # certification is usually attested during an audit, long after registration.
    # Setting stqc_status stamps stqc_verified_at/_by from the acting principal.
    stqc_status: Optional[str] = None
    stqc_certificate_no: Optional[str] = Field(default=None, max_length=128)
    stqc_valid_until: Optional[date] = None
    # Days before this camera's footage is groomed to keyframe-only. Same
    # sentinel scheme as retention_days: 0 resets to the appliance default,
    # omitted/None leaves it unchanged. >= retention means never groomed.
    groom_after_days: Optional[int] = Field(default=None, ge=0, le=3650)
    metadata: Optional[dict[str, Any]] = None

    @field_validator("rtsp_url", mode="before")
    @classmethod
    def _rtsp_scheme(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not v.startswith(("rtsp://", "rtsps://")):
            raise ValueError("rtsp_url must start with rtsp:// or rtsps://")
        return v

    @model_validator(mode="after")
    def _one_retention_unit(self) -> "CameraUpdate":
        if self.retention_minutes is not None and self.retention_days is not None:
            raise ValueError(
                "Send retention_minutes or retention_days, not both — they are "
                "the same field in two units and a caller that sets both is "
                "asserting two different deletion deadlines."
            )
        return self

    def resolved_retention_minutes(self) -> Optional[int]:
        """The requested retention in MINUTES, whichever unit it arrived in.

        None means "not being changed"; 0 keeps its long-standing meaning of
        "reset to the appliance default".
        """
        if self.retention_minutes is not None:
            return self.retention_minutes
        if self.retention_days is not None:
            return self.retention_days * 1440
        return None


def _analytics_revision(analytics_config: Any) -> str:
    # Local import, like from_orm's: models must stay import-light.
    from ..services.analytics.analytics_revision import camera_revision  # noqa: PLC0415

    return camera_revision(analytics_config)


def _sub_track_out(camera: Camera) -> Optional[dict[str, Any]]:
    """`sub_track` plus the retention that will actually be applied.

    Imported lazily: services.tracks imports from this module, so a top-level
    import here would be circular.
    """
    if not camera.sub_track:
        return None
    from ..services import tracks  # noqa: PLC0415 — see docstring

    return {
        **camera.sub_track,
        "effective_retention_minutes": tracks.sub_retention_minutes(
            camera, camera.retention_minutes),
    }


class CameraResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    rtsp_url: str
    local_rtsp_url: str
    sensor_id: Optional[uuid.UUID]
    created_at: datetime
    updated_at: datetime
    enabled: bool
    recording: bool
    last_seen_at: Optional[datetime]
    health_status: str
    metadata: dict[str, Any]
    # When the relay stream last became ready (MediaMTX readyTime) — the true
    # "up since" for uptime display. Second precision, ISO-8601 Z. None when
    # the stream is down or MediaMTX was unreachable during enrichment.
    ready_since: Optional[str] = None
    privacy_masks: list[Any] = Field(default_factory=list)
    # Recording calendar; None = record 24/7 (see services/schedule.py).
    recording_schedule: Optional[dict[str, Any]] = None
    # Motion detection opt-in + sensitivity preset (None = service default).
    motion_detection: bool = False
    motion_sensitivity: Optional[str] = None
    # Whether Smart Search indexes this camera. Carried on every camera the SPA
    # loads so the search page can tell "found nothing" from "never looked".
    # Defaults FALSE for the same reason the column does: a payload that omits
    # the field must not read as opted in, or the SPA would draw AI as running
    # on a camera nobody switched it on for.
    search_indexing: bool = False
    search_domains: list[str] = Field(default_factory=lambda: ["person", "vehicles"])
    # NVR retention override in MINUTES; None = appliance default. The default
    # itself rides along so the UI can show the effective policy and warn
    # when a change would shorten it (footage deletion). `retention_label` is
    # the human spelling ("45 minutes" / "30 days") so that every surface which
    # merely DISPLAYS a period renders it the same way, rather than each one
    # re-deriving days and disagreeing about how to round a sub-day value.
    retention_minutes: Optional[int] = None
    retention_default_minutes: int = 30 * 1440
    retention_label: str = ""
    # Why this retention is set (DPDP purpose-binding); None when never recorded.
    retention_justification: Optional[str] = None
    # DPDP lawful basis + purpose + notice/signage flag (reportable posture).
    lawful_basis: Optional[str] = None
    purpose: Optional[str] = None
    notice_posted: bool = False
    # STQC/BIS-ER posture + attestation provenance (reportable; see migration 023).
    stqc_status: str = "unknown"
    stqc_certificate_no: Optional[str] = None
    stqc_valid_until: Optional[date] = None
    stqc_verified_at: Optional[datetime] = None
    stqc_verified_by: Optional[str] = None
    # Groom-after override in days; None = the NVR's appliance default
    # (which the UI reads from the NVR /storage endpoint).
    groom_after_days: Optional[int] = None
    # Time-lapse switch (migration 057). Only the switch rides on the camera — the
    # settings are read through /timelapse/cameras/{id} by holders of
    # timelapse_view, so the Recording tab can say a camera is still capturing
    # stills without every camera payload carrying the whole config.
    timelapse_enabled: bool = False
    # CMM analytics config (activity→zone mapping + polygon zones). {} = unset.
    analytics_config: dict[str, Any] = Field(default_factory=dict)
    # Which version of analytics_config this is (services/analytics/analytics_revision.py). The editor sends it
    # back as If-Match on PUT /cameras/{id}/analytics, so a save drawn against an older config is refused (412).
    analytics_revision: str = ""
    # Inventory columns (from discovery; None for manually-added cameras).
    ip: Optional[str] = None
    vendor: Optional[str] = None
    model: Optional[str] = None
    firmware: Optional[str] = None
    # True when stream settings (bitrate/fps/resolution) can be managed over
    # ONVIF: we know the device's ONVIF port and hold encrypted credentials.
    onvif_capable: bool = False
    # For the credentials form prefill; None when never probed.
    onvif_port: Optional[int] = None
    # Whether this camera's ONVIF service needs HTTPS (see Camera.onvif_use_https).
    onvif_use_https: bool = False
    # True only when the device itself answered "yes, I pan" (see the column
    # comment on Camera.ptz_capabilities). False covers BOTH "asked, it is a
    # fixed camera" and "never asked" — `ptz` below is what tells them apart,
    # and the UI must not print "fixed camera" off this boolean alone.
    ptz_capable: bool = False
    # The cached capability block, verbatim. None = never probed. Small, and
    # every surface that offers a PTZ control needs it to know WHICH controls
    # to offer, so it rides along with the camera rather than costing a second
    # request per camera.
    ptz: Optional[dict[str, Any]] = None
    # The camera's low-resolution second stream, or null when it has none or
    # none has been resolved yet. Enriched on the way out with
    # `effective_retention_minutes` — what the sub is ACTUALLY kept for once the
    # per-camera value, the appliance default and the clamp to the main have all
    # been applied. Without it a camera on the default shows a daily cost and no
    # total, because the browser cannot know the default or the clamp.
    sub_track: Optional[dict[str, Any]] = None

    @classmethod
    def from_orm(cls, camera: Camera, local_rtsp_url: str) -> "CameraResponse":
        from ..config import settings  # local import — models must stay import-light

        from ..services import retention_units  # noqa: PLC0415 — see above

        return cls(
            retention_default_minutes=retention_units.default_retention_minutes(),
            retention_label=retention_units.format_retention(camera.retention_minutes),
            onvif_capable=bool(camera.ip and camera.onvif_port and camera.enc_password),
            onvif_port=camera.onvif_port,
            onvif_use_https=bool(camera.onvif_use_https),
            ptz_capable=(camera.ptz_capabilities or {}).get("supported") is True,
            ptz=camera.ptz_capabilities,
            privacy_masks=camera.privacy_masks or [],
            sub_track=_sub_track_out(camera),
            recording_schedule=camera.recording_schedule,
            motion_detection=camera.motion_detection,
            search_indexing=camera.search_indexing,
            search_domains=list(camera.search_domains or []),
            motion_sensitivity=camera.motion_sensitivity,
            retention_minutes=camera.retention_minutes,
            retention_justification=camera.retention_justification,
            lawful_basis=camera.lawful_basis,
            purpose=camera.purpose,
            notice_posted=camera.notice_posted,
            stqc_status=camera.stqc_status or "unknown",
            stqc_certificate_no=camera.stqc_certificate_no,
            stqc_valid_until=camera.stqc_valid_until,
            stqc_verified_at=camera.stqc_verified_at,
            stqc_verified_by=camera.stqc_verified_by,
            groom_after_days=camera.groom_after_days,
            timelapse_enabled=bool(getattr(camera, "timelapse_enabled", False)),
            analytics_config=camera.analytics_config or {},
            analytics_revision=_analytics_revision(camera.analytics_config),
            ip=camera.ip,
            vendor=camera.vendor,
            model=camera.model,
            firmware=camera.firmware,
            id=camera.id,
            name=camera.name,
            slug=camera.slug,
            rtsp_url=camera.rtsp_url,
            local_rtsp_url=local_rtsp_url,
            sensor_id=camera.sensor_id,
            created_at=camera.created_at,
            updated_at=camera.updated_at,
            enabled=camera.enabled,
            recording=camera.recording,
            last_seen_at=camera.last_seen_at,
            health_status=camera.health_status,
            metadata=camera.camera_metadata,
        )


class UptimeInterval(BaseModel):
    status: str          # connected | disconnected | error | unknown | disabled
    start: datetime
    end: datetime


class CameraUptimeResponse(BaseModel):
    """Reconstructed status timeline for one camera over a time window.

    uptime_pct is computed over MONITORED time only (connected vs
    disconnected/error); 'unknown' and 'disabled' spans are excluded from the
    denominator and reported separately, so a service restart or an
    intentionally disabled camera never counts as an outage.
    """
    model_config = ConfigDict(populate_by_name=True)

    camera_id: uuid.UUID
    slug: str
    from_: datetime = Field(alias="from")
    to: datetime
    uptime_pct: Optional[float]   # None when the window has no monitored time
    outages: int
    up_seconds: float
    down_seconds: float
    unknown_seconds: float
    intervals: list[UptimeInterval]


class CameraHealthResponse(BaseModel):
    slug: str
    connected: bool
    status: str
    checked_at: Optional[str]
    reconnect_count: int
    tracks: list[Any]   # MediaMTX may return strings or dicts depending on version
    source_type: Optional[str]


# ── Bulk upload ───────────────────────────────────────────────────────────────

class BulkRowResult(BaseModel):
    row: int
    name: Optional[str] = None
    success: bool
    slug: Optional[str] = None
    error: Optional[str] = None


class BulkUploadResponse(BaseModel):
    total: int
    success_count: int
    error_count: int
    dry_run: bool
    results: list[BulkRowResult]


# ── Discovery (device-centric view of pre-registration camera rows) ──────────
# Wire format is kept byte-compatible with the old discovery microservice so
# the SPA needs no changes: `status` uses the legacy value "added" where the
# unified lifecycle says stage="registered".

class DeviceOut(BaseModel):
    id: uuid.UUID
    ip: Optional[str]
    mac: Optional[str]
    onvif_port: Optional[int]
    rtsp_port: Optional[int]
    vendor: Optional[str]
    model: Optional[str]
    firmware: Optional[str]
    status: str
    rtsp_candidates: list[Any]
    # The camera's low-resolution second stream, or null when it has none.
    sub_track: Optional[dict[str, Any]] = None
    open_ports: list[Any]
    has_credentials: bool
    username: Optional[str]
    error: Optional[str]
    last_scanned_at: Optional[datetime]

    @classmethod
    def from_camera(cls, c: "Camera", username: Optional[str]) -> "DeviceOut":
        status = "added" if c.stage == CameraStage.REGISTERED.value else c.stage
        return cls(
            id=c.id,
            ip=c.ip,
            mac=c.mac,
            onvif_port=c.onvif_port,
            rtsp_port=c.rtsp_port,
            vendor=c.vendor,
            model=c.model,
            firmware=c.firmware,
            status=status,
            rtsp_candidates=c.rtsp_candidates or [],
            sub_track=c.sub_track,
            open_ports=c.open_ports or [],
            has_credentials=bool(c.enc_password),
            username=username,
            error=c.discovery_error,
            last_scanned_at=c.last_scanned_at,
        )


class ScanBody(BaseModel):
    cidr: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None


class CredentialBody(BaseModel):
    username: str
    password: str


class AddBody(BaseModel):
    profile_index: int = 0
    name: Optional[str] = None
    enabled: bool = True
    recording: bool = Field(default=True, description="Start NVR recording on add")
    zone: Optional[str] = Field(
        default=None, max_length=64,
        description="Zone / group label stored in camera metadata (onboarding wizard)",
    )
    # Free-form onboarding metadata merged into camera_metadata (wizard Assign
    # step: gps, installed_at, …). Never interpreted here. Lawful basis moved out
    # of here into first-class fields below.
    metadata: Optional[dict[str, Any]] = None
    # DPDP purpose-binding — required to register (validated in _register).
    lawful_basis: Optional[str] = None
    purpose: Optional[str] = None
    notice_posted: bool = False
    # Re-probe the chosen profile before promoting. On by default: the scan's
    # result can be stale, and a stream that won't play is registered disabled
    # rather than left flapping in the health monitor. Set false to force-add a
    # camera the probe can't reach (firewalled probe host, transient outage).
    verify: bool = True


class EncoderUpdateBody(BaseModel):
    """Partial update of one video encoder configuration — omitted fields are
    left untouched on the camera. width/height must be set together."""

    width: Optional[int] = Field(default=None, ge=1)
    height: Optional[int] = Field(default=None, ge=1)
    fps: Optional[int] = Field(default=None, ge=1, le=240)
    bitrate_kbps: Optional[int] = Field(default=None, ge=1)
    gov_length: Optional[int] = Field(default=None, ge=1, description="GOP / I-frame interval")
    quality: Optional[float] = Field(default=None, ge=0)
    h264_profile: Optional[str] = Field(default=None, description="e.g. Baseline/Main/High")
    # The codec itself. H.265 (HEVC) halves the bitrate but most browsers can't play it in this player (Firefox
    # never; Safari only 'hvc1'; Android only with a capable hardware decoder) — a live / sub stream meant for
    # browsers should be H264. Switching codec restarts the stream on the camera.
    encoding: Optional[Literal["H264", "H265"]] = Field(default=None, description="H264 or H265")

    @model_validator(mode="after")
    def _pair(self) -> "EncoderUpdateBody":
        if (self.width is None) != (self.height is None):
            raise ValueError("width and height must be provided together")
        return self


class ImagingUpdateBody(BaseModel):
    """Partial update of one video source's imaging settings — omitted fields
    are left untouched on the camera. Mode strings (ir_cut_filter, wdr_mode,
    exposure_mode, …) must come from the camera-reported options."""

    brightness: Optional[float] = None
    contrast: Optional[float] = None
    color_saturation: Optional[float] = None
    sharpness: Optional[float] = None
    ir_cut_filter: Optional[str] = Field(default=None, description="ON / OFF / AUTO")
    wdr_mode: Optional[str] = None
    wdr_level: Optional[float] = None
    blc_mode: Optional[str] = None
    blc_level: Optional[float] = None
    exposure_mode: Optional[str] = None
    exposure_time: Optional[float] = None
    gain: Optional[float] = None
    iris: Optional[float] = None
    wb_mode: Optional[str] = None
    wb_cr_gain: Optional[float] = None
    wb_cb_gain: Optional[float] = None
    focus_mode: Optional[str] = None


class SubTrackBody(BaseModel):
    """Switch a resolved sub track's recording on or off, and size its retention."""

    recording_enabled: bool
    # MINUTES to keep the sub's footage. None leaves it as-is (appliance default
    # on first enable). Clamped to the main's retention — a scrub track
    # outliving the footage it helps scrub is pure waste.
    retention_minutes: Optional[int] = Field(default=None, ge=1, le=3650 * 1440)
    # DEPRECATED day-spelling, converted at the edge. See CameraUpdate.
    retention_days: Optional[int] = Field(default=None, ge=1, le=3650)

    @model_validator(mode="after")
    def _one_retention_unit(self) -> "SubTrackBody":
        if self.retention_minutes is not None and self.retention_days is not None:
            raise ValueError(
                "Send retention_minutes or retention_days, not both."
            )
        return self

    def resolved_retention_minutes(self) -> Optional[int]:
        """The requested sub retention in MINUTES, whichever unit it arrived in."""
        if self.retention_minutes is not None:
            return self.retention_minutes
        if self.retention_days is not None:
            return self.retention_days * 1440
        return None


class MasksBody(BaseModel):
    """Privacy mask polygons in normalized image coordinates (0–1)."""

    masks: list[list[list[float]]] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def _valid_polygons(self) -> "MasksBody":
        for poly in self.masks:
            if not 3 <= len(poly) <= 64:
                raise ValueError("Each mask polygon needs 3–64 points")
            for pt in poly:
                if len(pt) != 2 or not all(0.0 <= v <= 1.0 for v in pt):
                    raise ValueError("Mask points must be [x, y] with 0 <= x,y <= 1")
        return self


# CMM analytics — the default activity catalog is seeded into the
# analytics_activity_types table by migration 014. After that the catalog is
# admin-managed in the DB; activity `type` is validated against it at the route.
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


_TYPE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


_PARAM_KEY = re.compile(r"^[a-z0-9][a-z0-9_]{0,63}$")


class ParamField(BaseModel):
    """One DETECTOR parameter a catalog type exposes to the AI Config UI —
    never the schedule (active_hours/active_days), which stays built-in on
    every activity regardless of type."""

    key: str
    label: str = Field(min_length=1, max_length=80)
    kind: Literal["number", "text", "bool", "list", "json", "enum"]
    default: Any = None
    min: Optional[float] = None
    max: Optional[float] = None
    unit: Optional[str] = None   # e.g. "s", "frames", "%"
    help: Optional[str] = None
    # From the activity's code definition: the choices of an enum, the items a
    # list may hold; a number that must be whole; how few items a list may keep.
    options: Optional[list[Any]] = None
    integer: bool = False
    min_items: Optional[int] = None
    configurable: bool = True

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not _PARAM_KEY.match(v):
            raise ValueError("key must be [a-z0-9_], 1–64 chars, starting with alnum")
        return v


class ActivityTypeItem(BaseModel):
    """One entry in the activity-type catalog as the admin page sends it. Only
    `label` and `color` (and the list order) are applied — the key must already
    be in the catalog and `params_schema` is ignored: both come from the CPU
    activity registry."""

    key: str
    label: str = Field(min_length=1, max_length=120)
    color: str
    # Per-type detector parameter schema. THREE-VALUED on purpose:
    #   None -> omitted by the client; replace_activity_types carries the
    #           type's currently-stored schema forward unchanged (so an old
    #           client, or a UI that only edits label/color, can't silently
    #           wipe it).
    #   []   -> explicitly "this type has no extra settings" (or "clear the
    #           schema"), stored as an empty list.
    #   [...] -> the new schema, used as given.
    # list_activity_types always returns a concrete list, never None — this
    # tri-state only matters on the way in.
    params_schema: Optional[list[ParamField]] = Field(default=None, max_length=32)
    search_aliases: Optional[list[str]] = Field(default=None, max_length=32)
    suggested_aliases: Optional[list[str]] = Field(default=None, max_length=32)

    @field_validator("search_aliases", "suggested_aliases")
    @classmethod
    def bounded_aliases(cls, values):
        if values is None:
            return None
        if any(not v.strip() or len(v) > 120 for v in values):
            raise ValueError("Aliases must contain 1–120 characters")
        return list(dict.fromkeys(v.strip() for v in values))

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not _TYPE_KEY.match(v):
            raise ValueError("key must be [A-Za-z0-9_-], 1–64 chars, not starting with _ or -")
        return v

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        if not _HEX_COLOR.match(v):
            raise ValueError("color must be a #RRGGBB hex string")
        return v


class ActivityTypesBody(BaseModel):
    """Replace-all payload for the activity-type catalog (admin PUT)."""

    types: list[ActivityTypeItem] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def _unique(self) -> "ActivityTypesBody":
        keys = [t.key for t in self.types]
        if len(keys) != len(set(keys)):
            raise ValueError("Activity type keys must be unique")
        return self


class AnalyticsRegion(BaseModel):
    """A named region in normalized image coordinates (0–1): either a polygon
    `zone` (3–64 points) or a `tripwire` line (exactly 2 points, with a crossing
    direction). Activities reference one or more regions."""

    kind: Literal["zone", "tripwire"]
    name: str = Field(min_length=1, max_length=64)
    color: str
    points: list[list[float]]
    direction: Optional[Literal["both", "a2b", "b2a"]] = None   # tripwire only

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        if not _HEX_COLOR.match(v):
            raise ValueError("color must be a #RRGGBB hex string")
        return v

    @model_validator(mode="after")
    def _geom(self) -> "AnalyticsRegion":
        for pt in self.points:
            if len(pt) != 2 or not all(0.0 <= c <= 1.0 for c in pt):
                raise ValueError("Region points must be [x, y] with 0 <= x,y <= 1")
        if self.kind == "zone":
            if not 3 <= len(self.points) <= 64:
                raise ValueError("A zone needs 3–64 points")
        else:  # tripwire
            if len(self.points) != 2:
                raise ValueError("A tripwire needs exactly 2 points")
        return self


class AnalyticsActivity(BaseModel):
    """One activity: a catalog `type` the pipeline detects, owning the set of
    `regions` (zones/tripwires) it watches, plus its parameter block. This
    matches the DeepStream pipeline's semantics — activities are keyed by
    type, each type owning N zones and one parameter block — rather than the
    VMS's earlier per-instance shape. `type` is unique across a camera's
    activities; there is no per-instance `id`/`name` any more (the catalog
    label is the display name)."""

    type: str = Field(min_length=1, max_length=64)
    # May be empty: whether an activity needs a zone is its definition's zone
    # rule, checked at the route (services/activity_catalog.validate_activities).
    regions: list[str] = Field(default_factory=list, max_length=32)
    params: dict[str, Any] = Field(default_factory=dict)


class AnalyticsConfigBody(BaseModel):
    """CMM config: named regions (zones + tripwires) + activities grouped by
    detection type, each owning the regions it watches. The stored shape and
    the interface the DeepStream pipeline pulls (see the design spec)."""

    regions: dict[str, AnalyticsRegion] = Field(default_factory=dict)
    activities: list[AnalyticsActivity] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def _valid(self) -> "AnalyticsConfigBody":
        if len(self.regions) > 32:
            raise ValueError("At most 32 regions per camera")
        seen_types: set[str] = set()
        for act in self.activities:
            if act.type in seen_types:
                raise ValueError(f"Activity type '{act.type}' appears more than once")
            seen_types.add(act.type)
            seen_regions: set[str] = set()
            for rid in act.regions:
                if rid in seen_regions:
                    raise ValueError(f"Activity '{act.type}' references region '{rid}' more than once")
                seen_regions.add(rid)
                if rid not in self.regions:
                    raise ValueError(f"Activity '{act.type}' references unknown region '{rid}'")
        return self


_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$|^24:00$")


class ScheduleRule(BaseModel):
    """One recording window: a set of days plus a start–end time range.

    end <= start wraps past midnight into the following day; "24:00" means
    end-of-day. Day numbers are ISO weekdays (0=Mon) in weekly mode, days of
    the month (1–31) in monthly mode — range-checked by RecordingSchedule.
    """

    days: list[int] = Field(min_length=1, max_length=31)
    start: str = "00:00"
    end: str = "24:00"

    @field_validator("start", "end")
    @classmethod
    def _valid_time(cls, v: str) -> str:
        if not _HHMM.match(v):
            raise ValueError("Times must be HH:MM (24h; '24:00' allowed as an end)")
        return v

    @model_validator(mode="after")
    def _sane_range(self) -> "ScheduleRule":
        if self.start == "24:00":
            raise ValueError("start cannot be 24:00")
        if self.start == self.end:
            raise ValueError("start and end must differ (use 00:00–24:00 for a full day)")
        if len(set(self.days)) != len(self.days):
            raise ValueError("Duplicate day in rule")
        return self


class RecordingSchedule(BaseModel):
    mode: Literal["weekly", "monthly"]
    rules: list[ScheduleRule] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def _days_in_range(self) -> "RecordingSchedule":
        lo, hi = (0, 6) if self.mode == "weekly" else (1, 31)
        for rule in self.rules:
            for d in rule.days:
                if not lo <= d <= hi:
                    raise ValueError(
                        f"Day {d} out of range for {self.mode} mode ({lo}–{hi})"
                    )
        return self


class RecordingScheduleBody(BaseModel):
    """PUT /cameras/{id}/schedule payload. schedule=null clears it (record 24/7)."""

    schedule: Optional[RecordingSchedule] = None


class OnvifCredentialsBody(BaseModel):
    """(Re-)enter a registered camera's ONVIF credentials. Verified against the
    device before being stored (Fernet-encrypted) on the camera row."""

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(max_length=128)
    onvif_port: Optional[int] = Field(
        default=None, ge=1, le=65535,
        description="Override / set the ONVIF port (defaults to the stored one)",
    )
    # The repair path for a wrong device address: a camera registered by its
    # relay URL carries the relay's host in `ip`, so every ONVIF call lands on a
    # box with no ONVIF. Verified against the device before it is stored, so this
    # cannot replace a working address with a typo.
    ip: Optional[str] = Field(
        default=None,
        description="Set/correct the camera's own IP or hostname for ONVIF",
    )

    @field_validator("ip", mode="before")
    @classmethod
    def _device_address(cls, v: Optional[str]) -> Optional[str]:
        return validate_device_address(v)
    onvif_use_https: Optional[bool] = Field(
        default=None,
        description="Override / set whether ONVIF needs HTTPS (defaults to the stored value)",
    )


class OsdUpdateBody(BaseModel):
    """Partial update of one OSD overlay."""

    text: Optional[str] = Field(default=None, max_length=255)
    position: Optional[str] = Field(
        default=None, description="UpperLeft / UpperRight / LowerLeft / LowerRight / Custom"
    )
    date_format: Optional[str] = None
    time_format: Optional[str] = None


class ManualAddBody(BaseModel):
    """Add a non-ONVIF / undiscovered camera by raw RTSP URL.

    Credentials may be inline in `rtsp_url` or supplied via `username`/`password`;
    the explicit fields win when both are present.
    """
    rtsp_url: str
    name: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    enabled: bool = True
    recording: bool = Field(default=True, description="Start NVR recording on add")
    zone: Optional[str] = Field(default=None, max_length=64)
    metadata: Optional[dict[str, Any]] = None
    # DPDP purpose-binding — required to register (validated in _register).
    lawful_basis: Optional[str] = None
    purpose: Optional[str] = None
    notice_posted: bool = False
    verify: bool = True

    @field_validator("rtsp_url")
    @classmethod
    def _valid_rtsp(cls, v: str) -> str:
        v = v.strip()
        if not v.lower().startswith(("rtsp://", "rtsps://")):
            raise ValueError("rtsp_url must start with rtsp:// or rtsps://")
        return v


# ── System health ─────────────────────────────────────────────────────────────

class SystemHealthResponse(BaseModel):
    status: str
    total_cameras: int
    enabled_cameras: int
    connected_streams: int
    disconnected_streams: int
    unknown_streams: int
    mediamtx_reachable: bool
    postgres_reachable: bool
    # Appliance host metrics (System health node card). Load-average based CPU
    # (no sampling window needed) + /proc/meminfo RAM; None where unavailable.
    host: Optional[dict[str, Any]] = None
    redis_reachable: bool
