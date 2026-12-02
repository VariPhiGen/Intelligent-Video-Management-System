"""AI activities require recording, both ways (docs/features/ai-requires-recording.md).

  * saving one or more activities on a camera with recording off is a 409,
    and nothing is stored or pushed;
  * saving an empty activity list always works: it is the way out;
  * turning recording off on a camera with activities is a 409, and the
    camera keeps recording;
  * turning recording off with no activities, and every other update on a
    camera already in the bad state, still work;
  * both endpoints lock the camera row before reading it.

The race itself (two saves at once) is in test_recording_guard_db.py.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.routers import camera_analytics, cameras as cam_router  # noqa: E402
from backend.services import recording_guard  # noqa: E402
from test_activity_catalog import CatalogSession, _body, catalog_rows, wired  # noqa: E402,F401
from test_ai_push_on_update import _put  # noqa: E402
from test_ai_push_on_update import endpoint as _endpoint  # noqa: E402,F401
from backend.routers import ptz as ptz_router  # noqa: E402
from backend.services import camera_store  # noqa: E402

ACTIVITY = {"type": "restricted_zone_entry", "regions": [], "params": {"cooldown_s": 30}}
STORED = {"regions": {}, "activities": [ACTIVITY]}


# ── the rule ─────────────────────────────────────────────────────────────────

def test_activities_need_recording_and_an_empty_list_never_does():
    assert recording_guard.save_refusal(False, [ACTIVITY]).startswith("Turn recording on")
    assert recording_guard.save_refusal(True, [ACTIVITY]) is None
    assert recording_guard.save_refusal(False, []) is None


def test_recording_off_is_refused_while_activities_are_stored_and_says_how_many():
    assert recording_guard.recording_off_refusal(1).startswith("This camera runs 1 AI activity.")
    assert "runs 2 AI activities." in recording_guard.recording_off_refusal(2)
    assert recording_guard.recording_off_refusal(0) is None
    assert recording_guard.activity_count(STORED) == 1
    for none in (None, {}, {"activities": []}, {"regions": {"r": {}}}):
        assert recording_guard.activity_count(none) == 0


# ── the AI activities save ───────────────────────────────────────────────────

class _Recorded(CatalogSession):
    """CatalogSession that remembers what was executed, in order."""

    def __init__(self, rows):
        super().__init__(rows)
        self.statements: list[str] = []

    async def execute(self, statement=None, *a, **kw):
        self.statements.append(str(statement))
        return await super().execute(statement, *a, **kw)


async def _save(cam, body, db=None):
    db = db or _Recorded(catalog_rows())
    return await camera_analytics.update_analytics_config(cam.id, body, SimpleNamespace(), db), db


@pytest.mark.asyncio
async def test_saving_activities_with_recording_off_is_refused_and_nothing_changes(wired):
    wired.cam.recording = False
    with pytest.raises(HTTPException) as exc:
        await _save(wired.cam, _body(ACTIVITY))
    assert exc.value.status_code == 409
    assert exc.value.detail.startswith("Turn recording on for this camera first.")
    assert wired.cam.analytics_config == {}
    assert wired.pushed == []


@pytest.mark.asyncio
async def test_removing_every_activity_with_recording_off_is_allowed(wired):
    wired.cam.recording = False
    wired.cam.analytics_config = STORED
    await _save(wired.cam, _body())
    assert wired.cam.analytics_config["activities"] == []
    # With nothing to run, analytics is told to drop the camera (its existing
    # behaviour), not handed a config.
    assert wired.pushed == []


@pytest.mark.asyncio
async def test_saving_activities_with_recording_on_works(wired):
    wired.cam.recording = True
    await _save(wired.cam, _body(ACTIVITY))
    assert wired.cam.analytics_config["activities"] == [ACTIVITY]


@pytest.mark.asyncio
async def test_a_malformed_save_is_still_a_422_not_a_409(wired):
    """Validation first: the operator fixes the request before being told
    about recording, rather than fixing recording and then hitting a 422."""
    wired.cam.recording = False
    with pytest.raises(HTTPException) as exc:
        await _save(wired.cam, _body({"type": "no_such_activity", "regions": [], "params": {}}))
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_the_activities_save_locks_the_camera_row_first(wired):
    wired.cam.recording = True
    _, db = await _save(wired.cam, _body(ACTIVITY))
    first = db.statements[0]
    assert "FROM cameras" in first and "FOR UPDATE" in first


# ── the camera update (Recording tab) ────────────────────────────────────────

class _LockSeen:
    def __init__(self, db):
        self.inner, self.statements = db, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def execute(self, statement=None, *a, **kw):
        self.statements.append(str(statement))


@pytest.fixture
def endpoint(_endpoint, monkeypatch):
    """The camera update, with the presets' activity count settable."""
    _endpoint.preset_activities = 0

    async def count(db, camera_id):
        return _endpoint.preset_activities

    monkeypatch.setattr(camera_store, "preset_activity_count", count)
    return _endpoint


@pytest.mark.asyncio
async def test_turning_recording_off_with_activities_is_refused_and_it_keeps_recording(endpoint):
    endpoint.cam.analytics_config = STORED
    with pytest.raises(HTTPException) as exc:
        await _put(endpoint, recording=False)
    assert exc.value.status_code == 409
    assert exc.value.detail.startswith("This camera runs 1 AI activity.")
    assert endpoint.cam.recording is True


@pytest.mark.asyncio
async def test_activities_on_ptz_presets_also_keep_recording_on(endpoint):
    """A PTZ camera whose AI follows its presets has no activities of its own."""
    endpoint.preset_activities = 3
    with pytest.raises(HTTPException) as exc:
        await _put(endpoint, recording=False)
    assert exc.value.status_code == 409
    assert "runs 3 AI activities." in exc.value.detail
    assert endpoint.cam.recording is True


@pytest.mark.asyncio
async def test_turning_recording_off_with_no_activities_works(endpoint):
    await _put(endpoint, recording=False)
    assert endpoint.cam.recording is False


@pytest.mark.asyncio
async def test_a_camera_already_in_the_bad_state_can_still_be_updated(endpoint):
    """Nothing is switched off, and the rest of the camera is not held
    hostage: only the transition to "off" is checked."""
    endpoint.cam.recording = False
    endpoint.cam.analytics_config = STORED
    await _put(endpoint, name="Gate (renamed)")
    assert endpoint.cam.name == "Gate (renamed)"
    await _put(endpoint, recording=False)          # unchanged: not a transition
    await _put(endpoint, recording=True)           # the way out
    assert endpoint.cam.recording is True


@pytest.mark.asyncio
async def test_the_camera_update_locks_the_camera_row_first(endpoint):
    endpoint.db = _LockSeen(endpoint.db)
    await _put(endpoint, name="Gate")
    first = endpoint.db.statements[0]
    assert "FROM cameras" in first and "FOR UPDATE" in first


# ── a PTZ preset's activities ────────────────────────────────────────────────

@pytest.fixture
def preset(monkeypatch):
    cam = SimpleNamespace(id=uuid.uuid4(), slug="dome-x1y2", recording=False)
    row = SimpleNamespace(analytics_config=None, analytics_review=None, previous_reference=None,
                          name="Gate", token="1")

    async def get_cam(camera_id, db): return cam
    async def get_preset(db, camera_id, token): return row
    async def noop(*a, **kw): return None
    async def principal(request): return SimpleNamespace(roles=["admin"])

    from backend.services.ptz import ptz_views
    monkeypatch.setattr(ptz_router, "_get_camera_or_404", get_cam)
    monkeypatch.setattr(ptz_router, "_preset_or_404", get_preset)
    monkeypatch.setattr(ptz_router.audit_svc, "record", noop)
    monkeypatch.setattr(ptz_router, "get_principal", principal)
    monkeypatch.setattr(ptz_router.ptz_presets, "out", lambda r: {})
    monkeypatch.setattr(ptz_views, "push_now", noop)
    return SimpleNamespace(cam=cam, row=row)


async def _save_preset(p, body):
    db = _Recorded(catalog_rows())
    await ptz_router.put_preset_analytics(p.cam.id, "1", body, SimpleNamespace(), db)
    return db


@pytest.mark.asyncio
async def test_a_preset_cannot_be_given_activities_while_recording_is_off(preset):
    with pytest.raises(HTTPException) as exc:
        await _save_preset(preset, _body(ACTIVITY))
    assert exc.value.status_code == 409
    assert preset.row.analytics_config is None


@pytest.mark.asyncio
async def test_a_preset_saves_activities_with_recording_on_and_locks_the_camera_first(preset):
    preset.cam.recording = True
    db = await _save_preset(preset, _body(ACTIVITY))
    assert preset.row.analytics_config["activities"] == [ACTIVITY]
    assert "FROM cameras" in db.statements[0] and "FOR UPDATE" in db.statements[0]
