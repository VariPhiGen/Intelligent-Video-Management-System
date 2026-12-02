"""ONVIF, slug, track-name, DPDP and STQC helpers and validators."""
from __future__ import annotations

import ipaddress
import random
import re
import string
from typing import Optional


# ─── ONVIF helpers ────────────────────────────────────────────────────────────

def onvif_host(ip: Optional[str], use_https: Optional[bool]) -> Optional[str]:
    """The host string every ONVIF call site should build its target from —
    never `camera.ip` directly.

    onvif-zeep (ONVIFCamera.get_definition) prepends "http://" to whatever host
    it's given UNLESS that string already starts with "http://"/"https://"; the
    port number plays no part in the decision. So a camera whose ONVIF service
    needs HTTPS (see Camera.onvif_use_https) needs an explicitly-scheme-prefixed
    host, not just port 443 — passing a bare IP with port=443 would still send
    plain HTTP bytes at a TLS listener.

    Takes plain values rather than a Camera so it works identically against the
    real ORM row and against the lightweight test fakes used for router wiring
    tests (SimpleNamespace-based; see test_sub_track_wiring.py).
    """
    if ip and use_https:
        return f"https://{ip}"
    return ip


# ─── Slug helpers ─────────────────────────────────────────────────────────────

_SLUG_VALID = re.compile(r"^[a-z0-9][a-z0-9\-]{0,253}[a-z0-9]$")


# Recording name suffix for a camera's low-resolution second stream. Reserved:
# a camera slugged `foo_sub` would collide with camera `foo`'s sub track in the
# NVR index and the relay, and the two would overwrite each other's footage.
SUB_TRACK_SUFFIX = "_sub"


def sub_recording_name(slug: str) -> str:
    """The recording/relay name for `slug`'s sub track."""
    return f"{slug}{SUB_TRACK_SUFFIX}"


def owning_slug(recording_name: str) -> str:
    """The CAMERA SLUG a recording name belongs to — inverse of
    :func:`sub_recording_name`. `<slug>_sub` -> `<slug>`; a bare slug unchanged.

    Exists because the two namespaces are easy to confuse and the confusion is
    silent. Per-camera facts (the re-stamp flag, health, backoff) are keyed on
    the SLUG, while the relay and the NVR build one path per TRACK. A surface
    that looks a per-camera fact up by the track name it happens to be building
    reads a key nothing ever writes, and simply behaves as if the fact were
    false — which is how a re-stamped camera kept feeding its sub track from
    the same broken clock.

    Safe against a slug that merely looks like a sub: `generate_slug` always
    ends a slug with `-<4 alnum>`, so no real slug ends in `_sub`.
    """
    if recording_name.endswith(SUB_TRACK_SUFFIX):
        return recording_name[: -len(SUB_TRACK_SUFFIX)]
    return recording_name


def generate_slug(name: str) -> str:
    """Derive a URL-safe slug from a camera name and append a 4-char random suffix."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "camera"
    base = base[:50]  # cap base length
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f"{base}-{suffix}"


def validate_slug_format(v: str) -> str:
    v = v.strip().lower()
    if len(v) < 2:
        raise ValueError("Slug must be at least 2 characters")
    if not _SLUG_VALID.match(v):
        raise ValueError(
            "Slug must be lowercase alphanumeric with internal hyphens only "
            "(no leading/trailing hyphens)"
        )
    # `_sub` is how a camera's low-resolution track is named in the NVR index
    # and the relay. A camera actually called `foo_sub` would share a recording
    # name with camera `foo`'s sub track, and they would write over each other.
    # (Underscores are already rejected by the pattern above; this is the
    # explicit guard so the reservation survives a future pattern change.)
    if v.endswith(SUB_TRACK_SUFFIX):
        raise ValueError(
            f"Slug must not end with '{SUB_TRACK_SUFFIX}' — that suffix is "
            "reserved for a camera's low-resolution sub track"
        )
    return v


# A DNS label set, per RFC 1123: cameras are usually addressed by IP here, but a
# site with DHCP reservations and internal DNS addresses them by name.
_HOSTNAME_VALID = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def validate_device_address(v: Optional[str]) -> Optional[str]:
    """A camera's own address for the ONVIF control plane — an IP or hostname.

    This is deliberately NOT a URL. `cameras.ip` is what every ONVIF call dials
    (maintenance, imaging, OSD, encoder, PTZ) and what the scanner dedupes on,
    and the commonest way to break it is to paste in something that carries a
    scheme, a port or a path — all of which produce an unreachable target that
    only shows up later as a connection refused against the wrong host.
    """
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    try:  # an IP literal, normalised (e.g. "192.168.002.155" is not stored as typed)
        return str(ipaddress.ip_address(v))
    except ValueError:
        pass
    if not _HOSTNAME_VALID.match(v):
        raise ValueError(
            "Not a device address — give the camera's own IP or hostname, with "
            "no scheme, port or path (e.g. 192.168.2.155)"
        )
    return v


# ─── DPDP lawful basis ────────────────────────────────────────────────────────
#
# The closed set a registered camera's lawful_basis must belong to. Unlike the
# old State/law-enforcement framings, these are DPDP s.7 legitimate uses plus
# consent — including "Employment purposes", the private-sector majority case.
# The onboarding wizard mirrors this list (frontend useDiscovery.ts).

LAWFUL_BASES: tuple[str, ...] = (
    "Consent",
    "Employment purposes",
    "Legal obligation / statutory duty",
    "Public safety / State function",
    "Medical emergency",
    "Court order / legal proceedings",
)


def validate_lawful_basis(lawful_basis: Optional[str], purpose: Optional[str]) -> tuple[str, str]:
    """Enforce DPDP purpose-binding before a camera registers: a lawful basis
    from LAWFUL_BASES and a non-empty purpose. Returns the cleaned pair; raises
    HTTPException(422) otherwise. Called at every stage='registered' entry point."""
    from fastapi import HTTPException  # local import — keep models import-light

    lb = (lawful_basis or "").strip()
    pu = (purpose or "").strip()
    if lb not in LAWFUL_BASES:
        raise HTTPException(
            422,
            detail="A lawful basis is required to register a camera — one of: "
                   + ", ".join(LAWFUL_BASES),
        )
    if not pu:
        raise HTTPException(
            422, detail="A purpose is required to register a camera (why it records)."
        )
    return lb, pu


# ─── STQC / BIS-ER certification posture ──────────────────────────────────────
#
# India requires Essential Requirements / STQC certification for CCTV cameras
# SOLD from 1 April 2026. Unlike LAWFUL_BASES this gates nothing at registration
# (see migration 023) — it is a posture field, so the vocabulary has to be able
# to say "we don't know", and that is the default.

STQC_STATUSES: tuple[str, ...] = (
    "unknown",          # nobody has checked — the honest default, never guessed away
    "certified",        # holds a valid ER/STQC certificate
    "not_certified",    # checked, and it does not
    "exempt",           # outside the mandate's scope (e.g. analogue, non-networked)
    "not_applicable",   # not procured in India / pre-dates the mandate
)


# Certificates expiring inside this window are surfaced as "expiring soon" in
# the posture report, so procurement has a quarter's notice to re-certify.
STQC_EXPIRY_WARN_DAYS: int = 90


def validate_stqc_status(status: Optional[str]) -> str:
    """Normalise an STQC posture value, defaulting to 'unknown'. Raises 422 on a
    value outside STQC_STATUSES. Unset is legal here — deliberately, since this
    field never blocks registration."""
    from fastapi import HTTPException  # local import — keep models import-light

    s = (status or "").strip() or "unknown"
    if s not in STQC_STATUSES:
        raise HTTPException(
            422,
            detail="Unknown STQC status — one of: " + ", ".join(STQC_STATUSES),
        )
    return s
