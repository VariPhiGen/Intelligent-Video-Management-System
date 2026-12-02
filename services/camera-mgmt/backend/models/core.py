"""Core tables: cameras, policy, audit, branding, sitemaps, peripherals, registration."""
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
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class SearchPlannerSettings(Base):
    __tablename__ = 'search_planner_settings'
    __table_args__ = (CheckConstraint('id = 1', name='ck_search_planner_singleton'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    credentials: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    assistant_tested_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    tested_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


# ─── ORM Model ────────────────────────────────────────────────────────────────
class PlaybackBookmark(Base):
    __tablename__ = "playback_bookmarks"
    __table_args__ = (
        Index("ix_playback_bookmarks_owner_camera", "owner", "camera_slug", "at_epoch"),
        CheckConstraint("at_epoch >= 0 AND at_epoch <= 4102444800", name="ck_bookmark_epoch"),
    )
    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner: Mapped[str] = mapped_column(String(255), nullable=False)
    camera_slug: Mapped[str] = mapped_column(String(255), ForeignKey("cameras.slug", ondelete="CASCADE"), nullable=False)
    at_epoch: Mapped[float] = mapped_column(Float, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


#
# One row per camera across its WHOLE lifecycle. A network scan inserts rows at
# stage='discovered'; probing/verification advance the stage; promotion sets
# name/slug/rtsp_url and stage='registered'. Only registered rows are cameras
# in the product sense (relayed, health-checked, recorded) — everything
# registry-facing filters on stage='registered' (see CameraStage).
# name/slug/rtsp_url are nullable because pre-registration rows don't have them
# yet; a DB CHECK constraint guarantees registered rows always do.

class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    slug: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, unique=True, index=True)
    rtsp_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # External sensor identifier (e.g. CMM sensor UUID). Not unique — the same
    # sensor UUID can appear on multiple physical servers in the platform.
    sensor_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PGUUID(as_uuid=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    health_status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="unknown"
    )
    # Named 'camera_metadata' in Python to avoid shadowing SQLAlchemy's
    # class-level MetaData attribute which is also called 'metadata'.
    camera_metadata: Mapped[dict] = mapped_column(
        "camera_metadata", JSONB, nullable=False, default=dict
    )

    # ── Lifecycle ─────────────────────────────────────────────────────────────
    stage: Mapped[str] = mapped_column(
        String(32), nullable=False, default="registered", index=True
    )
    # Per-camera NVR recording opt-out. Recording happens only when the camera
    # is registered AND enabled AND recording (see services/nvr_client.py).
    recording: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # ── Discovery data (how the camera was found; kept after registration) ────
    # ip doubles as the rescan dedupe key. Deliberately NOT unique: multi-channel
    # encoders put several cameras on one IP, and manual/bulk rows may lack it.
    ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    mac: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    onvif_port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Most cameras answer plain-HTTP ONVIF on this port and this column stays
    # False/NULL forever. A minority of firmwares reject at least one ONVIF
    # operation over HTTP with a SOAP TransModeError ("client may not support
    # HTTPS mode") — confirmed live on a device whose GetCapabilities worked
    # over both schemes but GetSystemDateAndTime (fired by every _camera()
    # build via adjust_time) only answered over HTTPS, making PTZ/encoder/
    # imaging/OSD 502 while the RTSP stream (a separate, scheme-less path)
    # played fine. onvif-zeep decides the scheme purely from whether the host
    # string it's given already starts with "https://" (see get_definition in
    # onvif/client.py) — the port number alone never selects it. See onvif_host().
    onvif_use_https: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    rtsp_port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    vendor: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    firmware: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # List[{profile, token, url_raw, verified}] — NO credentials embedded here.
    rtsp_candidates: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # The camera's low-resolution second stream, if it has a useful one. NULL is
    # a valid, fully-supported state — a camera without one records and plays
    # exactly as before.
    #
    # This is a FIELD on the camera, not a Camera row, and that is the whole
    # design. Every subsystem that enumerates cameras — DeepStream sync, motion,
    # the health monitor, events, permissions, audit — keeps seeing one camera
    # and therefore ignores the sub for free. AI never binds the low-res stream
    # because it never sees it. Only the two sync surfaces that project cameras
    # onto recording names (relay, nvr_client) are taught about it, via
    # services/tracks.py.
    #
    #   {url_raw, codec, width, height, fps, source: onvif|derived|manual,
    #    recording_enabled: bool, verified: bool, probed_at: iso8601}
    #
    # No credentials, same as rtsp_candidates: they are composed at use time.
    sub_track: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    open_ports: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # Fernet-encrypted ONVIF/RTSP credentials (see crypto.py) — reusable for
    # re-probe / profile switch after registration; never returned in plaintext.
    enc_username: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    enc_password: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    discovery_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_scanned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # What this camera's ONVIF PTZ service can do, as last probed off the
    # device (services/onvif_ptz.probe). Three distinct states, and the UI says
    # something different for each:
    #
    #   NULL          never probed — we do not know yet
    #   {supported: false, reason: "..."}   a fixed camera, asked and answered
    #   {supported: true, profile_token, continuous/relative/absolute, presets,
    #    home, aux_commands, node_token}    movable, with the move kinds it
    #                                       actually advertises
    #
    # Cached here rather than probed per request because the camera list, the
    # live grid and the config tabs all need the yes/no answer, and a SOAP
    # round trip per camera per render is not a thing we are going to do. It is
    # refreshed when ONVIF credentials are (re-)entered, on first PTZ use, and
    # on the explicit re-detect button.
    #
    # One column, not a `ptz_capable` boolean alongside it: two columns for one
    # fact drift, and `supported` already is the boolean.
    ptz_capabilities: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Click-to-centre calibration (services/ptz_calibrate): how much RELATIVE pan/tilt moves the picture by one
    # frame width/height, measured from the camera's own frames at a few zoom levels —
    #   {"version": 1, "points": [{"zoom", "pan_per_width", "tilt_per_height"}, …], "measured_at", "by"}
    # Kept apart from ptz_capabilities on purpose: a re-probe rewrites that column, and losing a measurement
    # that physically moved the camera to take would be silly. NULL = not calibrated (fallback gain).
    ptz_calibration: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Privacy masks: list of polygons in normalized coords [[[x,y],...],...].
    # Burned into recordings by the NVR (opt-in re-encode); live view untouched.
    privacy_masks: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # Recording schedule (Milestone-style calendar). NULL = record 24/7.
    # {"mode": "weekly"|"monthly", "rules": [{"days": [...], "start": "HH:MM",
    # "end": "HH:MM"}]} — see services/schedule.py for semantics. Enforced by
    # the registry→NVR reconcile loop in server-local time; live view untouched.
    recording_schedule: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Motion detection opt-in (default OFF): the motion service analyses this
    # camera's RELAY stream (services/motion; synced like NVR recording).
    # Sensitivity is a preset name (low/medium/high); NULL = service default.
    motion_detection: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    motion_sensitivity: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    # Smart Search indexing opt-IN, like motion_detection and unlike the
    # opt-OUT this shipped as (migration 030). A newly added camera runs NO AI:
    # registering a camera is a recording decision, and person/vehicle indexing
    # is a second decision with its own cost in CPU, disk and — since the crops
    # are personal data — its own justification. Defaulting it on made both at
    # once, silently, for every camera an operator onboarded.
    #
    # The honesty problem that made it an opt-out is unchanged and still handled
    # in the SPA: "no results" is ambiguous, so Smart Search names the cameras it
    # never looked at. See migration 038 — EXISTING cameras keep whatever they
    # have; only the default for new rows moves.
    search_indexing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Which domains this camera contributes: person / vehicles / plate.
    #: "vehicles" is plural to match the wire contract and the table names.
    search_domains: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=lambda: ["person", "vehicles"]
    )
    # Per-camera NVR retention, in MINUTES of footage kept before deletion.
    # NULL = appliance default (NVR_RETENTION_MINUTES, else
    # NVR_DEFAULT_RETENTION_DAYS read as a day-spelling of the same thing).
    # Synced to the NVR on change and on every reconcile pass
    # (services/nvr_client.py). Minutes rather than days because the recorder
    # writes 60-second segments and deletes whole ones, so a minute is the
    # finest period it can actually honour — see services/retention_units.py
    # and migration 042 for why this is one column and not two.
    retention_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Operator's justification for the retention period (DPDP purpose-binding).
    # Free text; the audit log records who/when, this records why.
    retention_justification: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # DPDP lawful basis + purpose. First-class (was free-form metadata) so a
    # camera cannot register without them and the posture report can attest them.
    lawful_basis: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    purpose: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Whether required notice/signage is posted at the camera (Rule 3 notice).
    notice_posted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # STQC / BIS-ER certification posture (mandatory for cameras SOLD in India
    # from 1 April 2026). Records posture, does not gate registration — an
    # existing uncertified fleet is lawful to operate. Default "unknown" is
    # load-bearing: never guess a camera into "certified". See migration 023.
    stqc_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown", server_default=text("'unknown'")
    )
    stqc_certificate_no: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    stqc_valid_until: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    # Attestation provenance, kept on the row so the posture report can render
    # "verified by X on Y" without joining the audit chain.
    stqc_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    stqc_verified_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Per-camera groom-after override: days before footage is remuxed to
    # keyframe-only ("cold"). NULL = the NVR's appliance default
    # (recording.groom_after_days in its cameras.yaml). Synced like retention.
    groom_after_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # CMM (Camera Motion Map) analytics config: activity→zone mapping + polygon
    # zones in normalized 0–1 coords. Authored in the Config → Zones & Analytics
    # tab; emitted as a JSON contract for the external DeepStream pipeline (which
    # pulls it — the VMS runs no inference). {} = nothing configured. The shape
    # is fixed by migration 013 and by the tab that authors it.
    analytics_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # Time-lapse (migration 057, services/timelapse.py). OFF by default like
    # every other per-camera capture: a newly added camera records and does
    # nothing else until somebody asks. The config is validated and defaulted by
    # services/timelapse.TimelapseConfig; {} means "all defaults".
    timelapse_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                    server_default=text("false"))
    timelapse_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict,
                                                   server_default=text("'{}'::jsonb"))


# Append-only health-transition log backing uptime/downtime history. The
# health monitor writes one row per ACTUAL status change (not per poll), so
# volume stays proportional to flapping, not fleet size × poll rate. Uptime
# graphs/percentages are reconstructed by replaying these transitions.

class RolePolicy(Base):
    """Editable capability policy per Keycloak realm role (supervisor / operator
    / viewer / dpo). Admin is never stored — it always has full access
    (services/policy.py)."""

    __tablename__ = "role_policies"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    policy: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AnalyticsActivityType(Base):
    """The Activity Type catalog: a synced copy of the CPU activity registry
    (analytics GET /activities, see services/analytics/activity_catalog.py) plus what an
    administrator owns — label, colour, order. A camera's analytics_config
    activities reference these by `key`. Which activities exist, their zone
    rule and their settings come from code, never from this table's editor."""

    __tablename__ = "analytics_activity_types"

    search_aliases: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    suggested_aliases: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    color: Mapped[str] = mapped_column(String(9), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Per-type DETECTOR parameter schema (list[ParamField]-shaped JSON) — never
    # the schedule (active_hours/active_days stay built-in on every activity).
    # [] means "this type has no extra settings", not "unset" (migration 016).
    params_schema: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # From the registry (migration 036). available | hold | unregistered.
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unregistered", server_default="unregistered"
    )
    # optional (no zone → whole frame) | required | tripwire.
    zone_rule: Mapped[str] = mapped_column(
        String(16), nullable=False, default="required", server_default="required"
    )
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    definition_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class MonitorHeartbeat(Base):
    """Single-row dead-man's switch: the health monitor stamps beat_at every
    poll cycle. At startup, a beat far in the past means the service died
    ungracefully — the span since then is backfilled as 'unknown' status
    events so uptime never counts unmonitored time as camera uptime
    (services/health.py: startup_mark_unknown)."""

    __tablename__ = "monitor_heartbeat"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    beat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CameraStatusEvent(Base):
    __tablename__ = "camera_status_events"
    __table_args__ = (
        Index("ix_status_events_camera_time", "camera_id", "changed_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("cameras.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuditLog(Base):
    """Append-only, hash-chained record of auditable actions (DPDP Rule 6 /
    STQC Level-2). Rows are never updated or deleted — a DB trigger enforces it
    (migration 019). ``entry_hash = sha256(prev_hash || canonical(payload))``
    links each row to the one before it, so tampering is detectable on read.
    Writes go through services/audit.py (advisory-locked append); this class is
    used for reads/verification. ``ts`` is stamped in Python (UTC) so the value
    that was hashed is exactly the value stored."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    source_ip: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, default="success")
    prev_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    entry_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class Branding(Base):
    """Per-installation branding for the operator UI (one row, id=1): the client's logo and the
    Video Wall title. Admin-set from the wall's settings; read by every authenticated principal.
    Logo bytes live in Postgres for the same reason sitemaps do — the API container has no
    writable volume — and are served with an ETag from /api/branding/logo."""

    __tablename__ = "branding"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wall_title: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    logo: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    logo_content_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Dark-theme logo (052). `logo` above is the light-theme one; with only one uploaded, the SPA
    # uses it for both themes — a client with a single logo shouldn't have to upload it twice.
    logo_dark: Mapped[Optional[bytes]] = mapped_column(LargeBinary, nullable=True)
    logo_dark_content_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # The admin's DEFAULT video-wall settings (cameras, hide-offline, padding, header size, per-theme
    # colours). Every browser starts from these and may override single fields locally — see
    # frontend-react/src/pages/live/wallPrefs.ts. NULL = built-in defaults. Validated by
    # routers/branding.WallDefaults before it is stored.
    wall_defaults: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


BRANDING_LOGO_MAX_BYTES = 2 * 1024 * 1024


class Sitemap(Base):
    """Floor-plan image for the Map tab. Bytes live in Postgres — the API
    container has no writable volume — and are served with an ETag from
    /api/sitemaps/{id}/image. Camera placement references sitemaps from
    camera_metadata JSONB; routers/sitemaps.py sweeps that key on delete."""

    __tablename__ = "sitemaps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    image: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    uploaded_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Georeferencing control points: a list of {x, y, lat, lng} (x/y normalized
    # 0–1) anchoring the image to real-world coordinates, or NULL when the map
    # is uncalibrated. 2 points → similarity transform, 3 → full affine. Lets a
    # camera's GPS auto-place on the plan (see migration 026).
    calibration: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)


    # HA peripheral placement moved out to sitemap_ha_placements in migration
    # 029 — a real table with foreign keys, so a pin can no longer outlive the
    # device or the plan it points at.


class Peripheral(Base):
    """A physical peripheral in the operator's inventory — a light, a maglock,
    a siren. Only what a person can actually know is writable here; `last_state`
    and `last_seen` belong to a future Home-Assistant bridge and stay NULL
    until one reports, which is what lets the UI say "state unknown" instead of
    presenting a typed-in status as live (migration 029)."""

    __tablename__ = "peripherals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    vendor: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    external_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_state: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    last_seen: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class SitemapHaPlacement(Base):
    """One peripheral pinned to one plan. Composite PK (a device is placed at
    most once per map) and ON DELETE CASCADE both ways — see migration 029."""

    __tablename__ = "sitemap_ha_placements"

    sitemap_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sitemaps.id", ondelete="CASCADE"), primary_key=True,
    )
    peripheral_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("peripherals.id", ondelete="CASCADE"), primary_key=True,
    )
    x: Mapped[float] = mapped_column(Float, nullable=False)
    y: Mapped[float] = mapped_column(Float, nullable=False)


class CameraRegistration(Base):
    """One camera view calibrated against one plan — see migration 050.

    A `Sitemap` placement says where a camera *stands*; this says what ground it
    *covers*, as a homography fitted from landmark pairs. That is what lets a
    detection region be drawn once on the plan and projected into every camera
    that sees it, rather than redrawn per camera (plan Section 22.7).

    One row per (camera, plan, view). `preset_token` is `''` for the fixed view
    every camera has; a PTZ gains one row per calibrated ONVIF preset without
    any schema change. It is NOT NULL specifically so the unique constraint
    bites — Postgres treats NULLs as distinct, so a nullable column would allow
    the duplicate registration the constraint exists to forbid.
    """

    __tablename__ = "camera_registrations"
    __table_args__ = (
        UniqueConstraint("camera_id", "sitemap_id", "preset_token",
                         name="uq_camera_registration_view"),
        Index("ix_camera_registrations_sitemap_id", "sitemap_id"),
        Index("ix_camera_registrations_camera_id", "camera_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    camera_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False,
    )
    sitemap_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("sitemaps.id", ondelete="CASCADE"), nullable=False,
    )
    preset_token: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''"), default="",
    )
    # 3x3 row-major, FRAME -> PLAN. The plan -> frame direction used for zone
    # projection is derived by inverting this at use time, never stored, so the
    # two directions cannot drift apart.
    homography: Mapped[list] = mapped_column(JSONB, nullable=False)
    # The operator's clicked pairs, kept after fitting so a registration can be
    # re-fitted, audited, or drift-checked when the site changes.
    landmark_pairs: Mapped[list] = mapped_column(JSONB, nullable=False)
    # RMS in normalized plan units — metres only where the sitemap is calibrated.
    reprojection_error: Mapped[float] = mapped_column(Float, nullable=False)
    # Cached projection of the frame border onto the plan. Pure function of the
    # homography; stored because the Map tab draws every camera's coverage at
    # once, and so that changing the projection code cannot silently redraw
    # historical coverage without a visible migration.
    footprint: Mapped[list] = mapped_column(JSONB, nullable=False)
    calibrated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    calibrated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
