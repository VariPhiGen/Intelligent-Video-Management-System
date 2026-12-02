"""Sitemap upload validation, calibration, registration and peripheral schemas."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .integrations import (
    BindingOut,
    HaPlacement,
    PeripheralCategory,
)


# ── Sitemaps (Map tab) ────────────────────────────────────────────────────────

SITEMAP_MAX_BYTES: int = 10 * 1024 * 1024


# Magic-byte sniffing is the upload security boundary — filename and client
# Content-Type are attacker-controlled. SVG is text, so acceptance is
# whitelist-shaped: after skipping whitespace, an optional <?xml ?> declaration,
# comments, and a <!DOCTYPE svg ...> declaration, the FIRST real tag must be
# <svg. Anything else (<!doctype html>, <html>, comments hiding html) is None.
def _first_real_tag_is_svg(head: bytes) -> bool:
    i, n = 0, len(head)
    while i < n:
        while i < n and head[i:i + 1].isspace():
            i += 1
        if i >= n or head[i:i + 1] != b"<":
            return False
        rest = head[i:]
        low = rest.lower()
        if low.startswith(b"<?xml"):
            end = rest.find(b"?>")
            if end == -1:
                return False
            i += end + 2
            continue
        if low.startswith(b"<!--"):
            end = rest.find(b"-->", 4)
            if end == -1:
                return False
            i += end + 3
            continue
        if low.startswith(b"<!doctype"):
            end = rest.find(b">")
            if end == -1 or not low[len(b"<!doctype"):end].strip().startswith(b"svg"):
                return False
            i += end + 1
            continue
        # The first real tag: accept only <svg with a proper name boundary.
        return low.startswith(b"<svg") and low[4:5] in (b"", b">", b"/", b" ", b"\t", b"\r", b"\n")
    return False


# ── Sitemap dimensions ───────────────────────────────────────────────────────
# Bounds, and why each one exists:
#   MIN_EDGE  a plan smaller than this can't be read at 1:1, let alone at the
#             map's 6x zoom, and pin placement gets coarse — on a 200px plan
#             one pixel is half a percent of the floor.
#   MAX_EDGE  the byte cap does NOT bound decode cost: a flat-colour PNG
#   MAX_PIXELS  compresses enormously, so a 12000x12000 image fits inside 10 MB
#             and decodes to ~576 MB of RGBA in every operator's browser. The
#             appliance stores it happily; the clients are what fall over.
#   ASPECT    beyond this the surface (which honours the image's aspect exactly)
#             renders a thin strip or a narrow column.
SITEMAP_MIN_EDGE_PX: int = 600


SITEMAP_MAX_EDGE_PX: int = 12_000


SITEMAP_MAX_PIXELS: int = 40_000_000


SITEMAP_MAX_ASPECT: float = 8.0


_JPEG_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
})


def _png_dimensions(data: bytes) -> Optional[tuple[int, int]]:
    # IHDR is mandatory and always the first chunk: 8-byte signature, 4-byte
    # length, "IHDR", then width and height as big-endian uint32.
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    return (
        int.from_bytes(data[16:20], "big"),
        int.from_bytes(data[20:24], "big"),
    )


def _jpeg_dimensions(data: bytes) -> Optional[tuple[int, int]]:
    # Walk the segment chain to the first SOF (start-of-frame), which carries
    # the size. Height precedes width, both big-endian uint16.
    i, n = 2, len(data)
    while i + 9 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        # Standalone markers carry no length field.
        if marker == 0xD8 or marker == 0x01 or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if seg_len < 2:
            return None
        if marker in _JPEG_SOF_MARKERS:
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return (w, h) if w and h else None
        i += 2 + seg_len
    return None


def _webp_dimensions(data: bytes) -> Optional[tuple[int, int]]:
    # Three sub-formats, three headers. Sizes are stored minus one in the two
    # newer ones, which is the classic off-by-one in hand-rolled parsers.
    if len(data) < 30:
        return None
    fourcc = data[12:16]
    if fourcc == b"VP8X":                       # extended (canvas size)
        return (
            int.from_bytes(data[24:27], "little") + 1,
            int.from_bytes(data[27:30], "little") + 1,
        )
    if fourcc == b"VP8L":                       # lossless
        if data[20] != 0x2F:                    # signature byte
            return None
        bits = int.from_bytes(data[21:25], "little")
        return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if fourcc == b"VP8 ":                       # lossy
        if data[23:26] != b"\x9d\x01\x2a":     # keyframe sync code
            return None
        return (
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    return None


def image_dimensions(data: bytes, content_type: str) -> Optional[tuple[int, int]]:
    """(width, height) read from the file header, or None if not derivable.

    Header parsing rather than a decode: it never expands attacker-controlled
    bytes in memory (the whole point of the size guard below), and it keeps the
    API free of an image library. SVG returns None by design — it has no pixel
    dimensions to bound, and the browser resolves its size from width/height or
    viewBox at render time."""
    try:
        if content_type == "image/png":
            return _png_dimensions(data)
        if content_type == "image/jpeg":
            return _jpeg_dimensions(data)
        if content_type == "image/webp":
            return _webp_dimensions(data)
    except (IndexError, ValueError):            # truncated or malformed header
        return None
    return None


def validate_sitemap_dimensions(width: int, height: int) -> Optional[str]:
    """None if the plan is usable, else the reason it isn't (shown to the user)."""
    if width <= 0 or height <= 0:
        return "Could not read the image dimensions"
    longest, shortest = max(width, height), min(width, height)
    if longest < SITEMAP_MIN_EDGE_PX:
        return (
            f"Image is too small ({width}x{height}). A site plan needs at least "
            f"{SITEMAP_MIN_EDGE_PX}px on its longest side to stay readable when "
            f"zoomed in."
        )
    if longest > SITEMAP_MAX_EDGE_PX:
        return (
            f"Image is too large ({width}x{height}). Keep each side under "
            f"{SITEMAP_MAX_EDGE_PX}px — bigger plans exhaust memory in the browser."
        )
    if width * height > SITEMAP_MAX_PIXELS:
        return (
            f"Image has too many pixels ({width * height / 1_000_000:.0f} MP). "
            f"Keep it under {SITEMAP_MAX_PIXELS // 1_000_000} MP — bigger plans "
            f"exhaust memory in the browser."
        )
    if longest / shortest > SITEMAP_MAX_ASPECT:
        return (
            f"Image is too elongated ({width}x{height}). A plan wider or taller "
            f"than {SITEMAP_MAX_ASPECT:.0f}:1 renders as a thin strip — crop it "
            f"or split it across two plans."
        )
    return None


def sniff_image_content_type(data: bytes) -> Optional[str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if _first_real_tag_is_svg(data[:512]):
        return "image/svg+xml"
    return None


class CalibrationPoint(BaseModel):
    """One georeferencing control point: a normalized image position (x/y in
    0–1) tied to a real-world coordinate."""

    model_config = ConfigDict(extra="forbid")

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class CalibrationBody(BaseModel):
    """Set (2–3 points) or clear (empty list) a sitemap's georeferencing."""

    points: list[CalibrationPoint] = Field(default_factory=list)

    @model_validator(mode="after")
    def _count(self) -> "CalibrationBody":
        n = len(self.points)
        if n not in (0, 2, 3):
            raise ValueError(
                "calibration needs exactly 2 or 3 control points (or 0 to clear)"
            )
        return self


# Registration quality gate, in normalized plan units. 0.02 of a plan's width
# is ~1 m on a 50 m site and ~2 m on a 100 m one, which brackets the 0.5-1 m
# ground-plane target in plan Section 22.2 for the site sizes this runs on.
# Deliberately a single normalized figure rather than a metre value: most plans
# carry no `calibration`, so metres are simply not available to check against,
# and a limit that silently stopped applying on uncalibrated plans would be
# worse than one that is approximate on all of them.
REGISTRATION_MAX_RMS = 0.02


# A homography has 8 degrees of freedom, so 4 point pairs is the minimum that
# DETERMINES one — but 5 is the minimum that lets anyone check it, and 5 is what
# is enforced.
#
# The reason is measured, not stylistic. At exactly 4 pairs the solve is exact:
# the fitted transform passes through every landmark, so `reprojection_error`
# comes back 0 *whatever the operator clicked*. Moving one pin a fifth of the
# plan away still reports 0.000000000000. That makes the quality gate below
# vacuous at 4 pairs — it would accept an arbitrarily wrong registration with a
# perfect score, and every zone projected through it would land somewhere else
# on the site. The fifth pair is not extra precision, it is the whole check.
#
# The upper bound is a sanity limit on payload size, not a modelling one.
REGISTRATION_MIN_PAIRS = 5


REGISTRATION_MAX_PAIRS = 32


class LandmarkPair(BaseModel):
    """One landmark the operator matched between a camera frame and the plan.

    All four values are normalized 0-1 — `fx`/`fy` in the camera frame, `mx`/`my`
    on the plan image — matching every other spatial value in this service, so
    nothing breaks when a plan is re-uploaded at a different resolution or a
    camera is switched to a differently sized substream.

    Landmarks must be picked at GROUND level (pole bases, fence-post feet,
    painted marks), because a homography is exact only for points on one plane
    and the ground is the plane every zone lives on. A roof corner fits the
    maths and then places zones metres away from where the operator meant.
    """

    model_config = ConfigDict(extra="forbid")

    fx: float = Field(ge=0.0, le=1.0)
    fy: float = Field(ge=0.0, le=1.0)
    mx: float = Field(ge=0.0, le=1.0)
    my: float = Field(ge=0.0, le=1.0)


class CameraRegistrationBody(BaseModel):
    """Register one camera view against one plan.

    `homography` is fitted in the browser, where the error can update live as
    the operator places pins and where this service avoids taking on a numeric
    dependency for a least-squares solve. It is NOT trusted on arrival: the
    router re-derives the reprojection error from `landmark_pairs` and rejects
    a degenerate transform however well it fits them (see services/homography).

    `preset_token` is `''` for a camera's fixed view, or an ONVIF preset token
    for one recallable view of a PTZ. Sending it for a camera with no PTZ
    support is refused by the router rather than stored as an orphan.
    """

    model_config = ConfigDict(extra="forbid")

    sitemap_id: int
    preset_token: str = Field(default="", max_length=64)
    landmark_pairs: list[LandmarkPair] = Field(
        min_length=REGISTRATION_MIN_PAIRS, max_length=REGISTRATION_MAX_PAIRS,
    )
    homography: list[list[float]]

    @field_validator("homography")
    @classmethod
    def _shape(cls, v: list[list[float]]) -> list[list[float]]:
        """Shape only. Whether the matrix is *usable* is a geometric question
        that needs the landmark pairs too, so it lives in the router beside the
        other rejections rather than being half-answered here."""
        if len(v) != 3 or any(len(row) != 3 for row in v):
            raise ValueError("homography must be a 3x3 matrix")
        return v


class CameraRegistrationResponse(BaseModel):
    """A stored registration as the Map tab reads it.

    `reprojection_error_m` is populated only when the sitemap carries
    `calibration`; it is None on an uncalibrated plan rather than 0, because a
    zero there would read as a perfect fit instead of an unanswerable question.
    """

    id: int
    camera_id: uuid.UUID
    sitemap_id: int
    preset_token: str
    homography: list[list[float]]
    landmark_pairs: list[LandmarkPair]
    reprojection_error: float
    reprojection_error_m: Optional[float] = None
    footprint: list[list[float]]
    calibrated_at: datetime
    calibrated_by: Optional[str] = None


class PeripheralIn(BaseModel):
    """Operator-supplied peripheral facts. Note what is absent: no state and no
    `last_seen`. Those are a bridge's to report — accepting them here would let
    the wall show a hand-typed "LOCKED" that nothing verified."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    category: PeripheralCategory
    location: Optional[str] = Field(default=None, max_length=160)
    vendor: Optional[str] = Field(default=None, max_length=120)
    # Where a bridge will find this device (HA entity id, MQTT topic, relay
    # address). Free-form until an integration fixes the format.
    external_id: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = Field(default=None, max_length=2000)
    enabled: bool = True

    @field_validator("name", "location", "vendor", "external_id", "notes")
    @classmethod
    def _strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


class PeripheralPatch(BaseModel):
    """Partial update — every field optional, same exclusions as PeripheralIn."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    category: Optional[PeripheralCategory] = None
    location: Optional[str] = Field(default=None, max_length=160)
    vendor: Optional[str] = Field(default=None, max_length=120)
    external_id: Optional[str] = Field(default=None, max_length=200)
    notes: Optional[str] = Field(default=None, max_length=2000)
    enabled: Optional[bool] = None

    @field_validator("name", "location", "vendor", "external_id", "notes")
    @classmethod
    def _strip(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        return v or None


class PeripheralOut(BaseModel):
    """A peripheral as the SPA sees it. `last_state`/`last_seen` are null until
    a bridge writes them — the UI renders that as "state unknown", never as a
    healthy device."""

    id: str          # slug: the stable key the map's placements reference
    name: str
    category: str
    location: Optional[str] = None
    vendor: Optional[str] = None
    external_id: Optional[str] = None
    notes: Optional[str] = None
    enabled: bool
    last_state: Optional[str] = None
    last_seen: Optional[datetime] = None
    # How many plans this device is pinned to — the delete confirmation needs
    # it, and the inventory wall shows "not on any plan" without a second call.
    placements: int = 0
    # Whether a binding exists and the bridge has CONFIRMED its address
    # resolves. The wall needs it to decide whether a control may be offered at
    # all, and it rides along here so the device list is one request rather than
    # one per tile.
    binding_verified: bool = False
    # The binding itself, so the wall can say WHERE a device lives and WHY it is
    # unverified. `binding_verified` alone leaves an operator with a disabled
    # control and no way to diagnose it — which reads as a broken product
    # rather than as a binding nobody has configured yet. Never carries the
    # secret: BindingOut has no such field.
    binding: Optional["BindingOut"] = None


class SitemapMeta(BaseModel):
    id: int
    name: str
    content_type: str
    created_at: datetime
    # Cameras with coordinates on this plan (dots you can see) vs. every
    # camera assigned to it, placed or still in the unplaced tray.
    cameras_placed: int
    cameras_assigned: int = 0
    # The stored control points, or None when uncalibrated. Present so the Map
    # page knows whether GPS auto-placement is available for this map.
    calibration: Optional[list[dict[str, float]]] = None
    # HA peripherals pinned to this plan ({id, x, y}), or None when none are.
    ha_devices: Optional[list[HaPlacement]] = None
