"""The stale-save check as an HTTP contract (docs/features/analytics-stale-save.md).

What only a routed request can show: the `If-Match` header is read from the wire, the refusal is a 412 whose body
the SPA can read (`detail.error`) and other clients can branch on (`detail.code`), authorisation still answers
first, the recording-off refusal stays a 409 with its text, and the GETs hand out the revision to send back.
What the database does under two saves is test_analytics_stale_save_db.py's job; here the camera and preset come
from the stub session's lookups.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.asyncio

DOCK = {"kind": "zone", "name": "Dock", "color": "#00ff00", "points": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]]}
ACTIVITY = {"type": "restricted_zone_entry", "regions": ["z1"], "params": {}}
STORED = {"regions": {"z1": DOCK}, "activities": []}
CAMERA_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
WRONG = '"0000000000000000"'


@pytest.fixture
def admin(mint):
    return mint(["admin"])


@pytest.fixture
def viewer(mint):
    return mint(["viewer"])


@pytest.fixture
def camera(monkeypatch):
    """One registered camera, returned by the registry lookup the endpoints use."""
    from backend.models import Camera
    from backend.services import camera_store

    now = datetime.now(timezone.utc)
    cam = Camera(id=CAMERA_ID, name="Gate", slug="gate-a1b2", rtsp_url="rtsp://10.0.0.1/gate", stage="registered",
                 enabled=True, recording=True, analytics_config=dict(STORED), created_at=now, updated_at=now,
                 health_status="unknown", motion_detection=False, search_indexing=False,
                 camera_metadata={}, notice_posted=False)

    async def get_registered(db, camera_id):
        return cam if camera_id == CAMERA_ID else None

    monkeypatch.setattr(camera_store, "get_registered", get_registered)
    return cam


@pytest.fixture
def catalog(monkeypatch):
    """The activity type the bodies use, as an available catalog entry (the stub database has none)."""
    from backend.services.analytics import activity_catalog

    row = SimpleNamespace(key="restricted_zone_entry", label="Restricted zone", status=activity_catalog.AVAILABLE,
                          zone_rule=activity_catalog.ZONE_OPTIONAL, params_schema=[])

    async def rows(db):
        return [row]

    monkeypatch.setattr(activity_catalog, "catalog_rows", rows)


def _rev(cfg) -> str:
    from backend.services.analytics.analytics_revision import camera_revision
    return camera_revision(cfg)


async def _put(client, headers, body, if_match=None):
    h = dict(headers)
    if if_match is not None:
        h["If-Match"] = if_match
    return await client.put(f"/api/cameras/{CAMERA_ID}/analytics", json=body, headers=h)


# ── AC6: no If-Match behaves as today; a matching one saves; a wrong or malformed one is refused ──

async def test_the_camera_carries_its_analytics_revision(client, admin, camera):
    r = await client.get(f"/api/cameras/{CAMERA_ID}", headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["analytics_revision"] == _rev(STORED)


async def test_a_save_without_if_match_behaves_as_today(client, admin, camera):
    r = await _put(client, admin, {"regions": {"z1": DOCK, "z2": DOCK}, "activities": []})
    assert r.status_code == 200, r.text
    assert set(r.json()["analytics_config"]["regions"]) == {"z1", "z2"}


async def test_a_save_with_the_current_revision_answers_with_the_new_one(client, admin, camera):
    new = {"regions": {"z1": DOCK, "z2": DOCK}, "activities": []}
    r = await _put(client, admin, new, if_match=f'"{_rev(STORED)}"')
    assert r.status_code == 200, r.text
    # The revision of what was STORED (the body as validated, defaults filled in), which is what the next load sees.
    assert r.json()["analytics_revision"] == _rev(r.json()["analytics_config"]) != _rev(STORED)
    assert set(r.json()["analytics_config"]["regions"]) == {"z1", "z2"}


@pytest.mark.parametrize("if_match", [WRONG, "", "not-a-revision", _rev(STORED), f'W/"{_rev(STORED)}"', "*"])
async def test_a_stale_or_malformed_if_match_is_412_and_changes_nothing(client, admin, camera, if_match):
    """Unquoted, weak, empty and `*` are malformed — a mismatch, never "no header"."""
    r = await _put(client, admin, {"regions": {}, "activities": []}, if_match=if_match)
    assert r.status_code == 412, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "analytics_stale"
    assert detail["error"].startswith("This camera's analytics were changed by someone else")
    assert detail["current_revision"] == _rev(STORED)
    assert camera.analytics_config == STORED


async def test_a_stale_draft_is_refused_before_it_is_validated(client, admin, camera):
    """Order: revision (412) before the catalog check (422) — a stale draft is never judged."""
    r = await _put(client, admin, {"regions": {"z1": DOCK}, "activities": [{**ACTIVITY, "type": "no_such_type"}]},
                   if_match=WRONG)
    assert r.status_code == 412, r.text


# ── AC7: the manage permission answers first ──

async def test_viewer_never_sees_revision_conflict(client, viewer, camera):
    r = await _put(client, viewer, {"regions": {}, "activities": []}, if_match=WRONG)
    assert r.status_code == 403, r.text
    assert "current_revision" not in r.text


# ── AC8: the recording-off refusal is unchanged ──

async def test_recording_off_is_still_a_409_with_its_text(client, admin, camera, catalog):
    from backend.services import recording_guard

    camera.recording = False
    expected = recording_guard.save_refusal(False, [SimpleNamespace(**ACTIVITY)])
    assert expected
    r = await _put(client, admin, {"regions": {"z1": DOCK}, "activities": [ACTIVITY]}, if_match=f'"{_rev(STORED)}"')
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == expected


# ── The preset endpoints carry the same contract ──

@pytest.fixture
def preset(monkeypatch, camera):
    from backend.models import PtzPreset
    from backend.services.ptz import ptz_store

    row = PtzPreset(id=uuid.uuid4(), camera_id=CAMERA_ID, token="1", name="Gate", analytics_config=dict(STORED),
                    sort_order=1, missing_on_camera=False,
                    analytics_review={"state": "review", "at": "2026-12-01T10:00:00+00:00", "note": "moved"})

    async def lookup(db, camera_id, token):
        return row if (camera_id, token) == (CAMERA_ID, "1") else None

    monkeypatch.setattr(ptz_store, "preset", lookup)
    return row


async def test_a_preset_revision_covers_its_pending_review(client, admin, preset):
    from backend.services.analytics.analytics_revision import preset_revision

    r = await client.get(f"/api/cameras/{CAMERA_ID}/ptz/presets/1/analytics", headers=admin)
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    assert rev == preset_revision(preset)
    # Same zones, no review: a different revision — a review appearing makes an open editor stale.
    assert rev != preset_revision(SimpleNamespace(analytics_config=dict(STORED), analytics_review=None,
                                                  previous_reference=None))


async def test_a_stale_preset_save_is_412_and_keeps_the_review(client, admin, preset):
    r = await client.put(f"/api/cameras/{CAMERA_ID}/ptz/presets/1/analytics",
                         json={"regions": {"z1": DOCK}, "activities": []}, headers={**admin, "If-Match": WRONG})
    assert r.status_code == 412, r.text
    assert r.json()["detail"]["code"] == "analytics_stale"
    assert preset.analytics_review["state"] == "review"
