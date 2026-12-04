"""analytics_revision.py — which version of an analytics config an editor opened, and the stale-save check.

Both analytics PUTs (a camera's, a PTZ preset's) replace the WHOLE config. They already take the camera row lock, so
two saves never interleave — but without this, the second save still overwrites the first: it was drawn against an
older config and nothing noticed (docs/features/analytics-stale-save.md). The editor now sends the revision it loaded
as `If-Match`; a save whose revision no longer matches the stored one is refused with 412 and changes nothing.

THE CAMERA REVISION IS THE ENGINE FINGERPRINT (analytics_client.config_fingerprint), unchanged. It already hashes
exactly what the PUT stores (regions + activities), so a rename, a recording change or a Smart Search toggle never
makes an open editor stale. Its canonical form is pinned by tests on both sides; nothing here may change it.

A PRESET'S REVISION ADDS THE REVIEW IDENTITY. A moved preset can keep identical zones while it waits for someone to
check them, and its save clears that review (routers/ptz.py, put_preset_analytics). So an editor opened before the
view moved must be stale even when the zones hash the same — else it would clear a review it never showed. Only the
review's state and time, and whether a "before" picture is kept, are included: enough to see "a review appeared or
changed", without tying the revision to pictures that have no bearing on the zones (a newer day picture is not a
reason to throw away someone's edit).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Optional

import structlog
from fastapi import HTTPException

from .analytics_client import config_fingerprint

log = structlog.get_logger(__name__)

STALE_MESSAGE = ("This camera's analytics were changed by someone else after you opened them. Reload to see the "
                 "current zones and activities. Your unsaved changes will be lost.")

# A revision is 16 lowercase hex characters (both kinds). If-Match carries it as an HTTP entity tag: quoted.
_ETAG = re.compile(r'^"([0-9a-f]{16})"$')


def camera_revision(analytics_config: Any) -> str:
    return config_fingerprint(analytics_config)


def preset_revision(row: Any) -> str:
    review = getattr(row, "analytics_review", None)
    review = review if isinstance(review, dict) else {}
    identity = "|".join((
        config_fingerprint(getattr(row, "analytics_config", None)),
        str(review.get("state") or ""),
        str(review.get("at") or ""),
        "before" if getattr(row, "previous_reference", None) is not None else "",
    ))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def etag(revision: str) -> str:
    return f'"{revision}"'


def check(if_match: Optional[str], current: str, *, slug: str, preset_token: Optional[str] = None) -> None:
    """Refuse a save drawn against another revision. Called AFTER the row lock and BEFORE any validation, so a stale
    draft is never validated against (or merged into) a config its author has not seen.

    No header: allowed, for scripts and integrations written before revisions existed (brief, D3). A header that is
    not one quoted revision is a mismatch, never "no header": a client that meant to send one and got it wrong must
    not silently skip the check."""
    if if_match is None:
        return
    m = _ETAG.match(if_match.strip())
    sent = m.group(1) if m else None
    if sent == current:
        return
    log.info("analytics.stale_rejected", slug=slug, preset_token=preset_token,
             sent=sent if sent is not None else "malformed", current=current)
    raise HTTPException(412, detail={"code": "analytics_stale", "error": STALE_MESSAGE, "current_revision": current})
