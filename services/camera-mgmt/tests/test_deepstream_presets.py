"""A PTZ camera's preset rules in the DeepStream envelope (docs/features/ptz-preset-deepstream.md).

A camera whose AI follows its presets sends the confirmed preset's rules in the original camera envelope.
While the view is unconfirmed, the activity fields are empty.

No pipeline, Valkey or Postgres: the envelope is a pure function, and the push is watched at apply_camera.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from backend.config import settings
from backend.models import CameraStage
from backend.services.analytics import analytics_client, deepstream, deepstream_client, detection_engine
from backend.services.ptz import ptz_track, ptz_views

ZONE = {"kind": "zone", "name": "Bay", "color": "#fff", "points": [[0.1, 0.2], [0.6, 0.2], [0.6, 0.8]]}
WIRE = {"kind": "tripwire", "name": "Line", "color": "#0f0", "points": [[0.2, 0.8], [0.8, 0.8]], "direction": "a2b"}
HOURS = {"active_hours": {"start": "07:00", "end": "18:00"}, "active_days": ["Mon", "Tue"]}
GATE_CFG = {"regions": {"r1": ZONE}, "activities": [{"type": "loitering", "regions": ["r1"], "params": HOURS}]}
PARK_CFG = {"regions": {"r1": ZONE}, "activities": [{"type": "restricted_zone_entry", "regions": ["r1"], "params": {}}]}
WIDE_CFG = {"regions": {"r9": ZONE}, "activities": [{"type": "crowd", "regions": ["r9"], "params": {}}]}


def cam(**kw):
    base = dict(id=uuid.uuid4(), slug="dome-a1b2", name="Dome", enabled=True, stage=CameraStage.REGISTERED.value,
                search_indexing=False, search_domains=[], analytics_config={})
    return SimpleNamespace(**{**base, **kw})


def preset(pid, token, name, cfg, review=None):
    return {"id": pid, "token": token, "name": name, "analytics_config": cfg, "analytics_review": review}


GATE, PARK = preset("p-gate", "3", "Gate", GATE_CFG), preset("p-park", "5", "Parking", PARK_CFG)
AT_GATE = {"state": "preset", "preset_id": "p-gate", "preset_token": "3", "preset_name": "Gate"}
MOVING = {"state": "moving"}


@pytest.fixture
def ds_on(monkeypatch):
    monkeypatch.setattr(settings, "deepstream_sync_enabled", True)


# ── the envelope (pure) ──────────────────────────────────────────────────────

def test_a_camera_that_does_not_follow_presets_gets_the_envelope_it_always_had():
    fixed = cam(analytics_config=WIDE_CFG)
    plain = deepstream.deepstream_config(fixed)
    assert "presets" not in plain and "active_preset" not in plain
    # a preset with zones drawn but no rule does not make the camera follow its presets
    zones_only = [preset("p", "1", "Yard", {"regions": {"r1": ZONE}, "activities": []})]
    assert deepstream.deepstream_config(fixed, presets=zones_only, view=AT_GATE) == plain
    assert deepstream.deepstream_config(fixed, presets=[], view=AT_GATE) == plain


def test_confirmed_at_a_preset_uses_its_rules_in_the_original_camera_shape():
    env = deepstream.deepstream_config(cam(analytics_config=WIDE_CFG), presets=[GATE, PARK], view=AT_GATE)
    assert env.keys() == deepstream.deepstream_config(cam(analytics_config=WIDE_CFG)).keys()
    assert env["active_activities"] == ["loitering"]              # not the camera-wide "crowd"
    live = env["activities_data"]["loitering"]
    assert live["zones"] == {"zone1": ZONE["points"]}
    assert live["parameters"]["time_window"] == {"start": "07:00:00", "end": "18:00:00", "days": ["mon", "tue"]}


@pytest.mark.parametrize("view", [None, MOVING, {"state": "off_preset"},
                                  {"state": "preset", "preset_id": "p-other", "preset_token": "9"}])
def test_away_from_a_preset_with_rules_nothing_runs(view):
    env = deepstream.deepstream_config(cam(analytics_config=WIDE_CFG), presets=[GATE, PARK], view=view)
    assert env["active_activities"] == [] and env["activities_data"] == {}
    assert "presets" not in env and "active_preset" not in env


def test_another_confirmed_preset_replaces_the_previous_activity_data():
    camera = cam()
    view = {"state": "preset", "preset_id": PARK["id"]}
    env = deepstream.deepstream_config(camera, presets=[GATE, PARK], view=view)
    assert env == deepstream.deepstream_config(cam(analytics_config=PARK_CFG))


def test_a_preset_waiting_for_a_check_never_goes_live():
    waiting = preset("p-gate", "3", "Gate", GATE_CFG, review={"state": "review"})
    env = deepstream.deepstream_config(cam(), presets=[waiting, PARK], view=AT_GATE)
    assert env["active_activities"] == [] and env["activities_data"] == {}


def test_entry_exit_lines_on_a_preset_are_not_swapped_in():
    """The pipeline reads those lines only at startup: live, they would restart it at every stop of a patrol."""
    cfg = {"regions": {"r1": ZONE, "w1": WIRE},
           "activities": [{"type": "entry_exit_WLE_logs", "regions": ["w1"], "params": {}},
                          {"type": "loitering", "regions": ["r1"], "params": {}}]}
    env = deepstream.deepstream_config(cam(), presets=[preset("p-gate", "3", "Gate", cfg)], view=AT_GATE)
    assert env["active_activities"] == ["loitering"]
    assert "entry_exit_WLE_logs" not in env["activities_data"]
    # camera-wide entry/exit is untouched
    wide = deepstream.deepstream_config(cam(analytics_config=cfg))
    assert wide["active_activities"] == ["entry_exit_WLE_logs", "loitering"]


def test_pixel_coordinates_apply_to_the_presets_too():
    env = deepstream.deepstream_config(cam(), width=1000, height=500, presets=[GATE], view=AT_GATE)
    want = {"zone1": [[100, 100], [600, 100], [600, 400]]}
    assert env["activities_data"]["loitering"]["zones"] == want


def test_what_to_report_does_not_flip_as_the_camera_moves(ds_on):
    heat = preset("p-heat", "7", "Hall", {"regions": {}, "activities": [{"type": "Heatmap_overlay", "regions": []}]})
    for view in (AT_GATE, MOVING):
        ing = deepstream.deepstream_config(cam(), presets=[GATE, heat], view=view)["vms_ingest"]
        assert ing["activities"] is True and ing["heatmap"] is True and ing["distribution"] is False


# ── staying on the pipeline ──────────────────────────────────────────────────

def test_a_preset_following_camera_with_nothing_drawn_camera_wide_stays_on_the_pipeline():
    assert not deepstream_client.should_project(cam())
    assert deepstream_client.should_project(cam(), [GATE])
    assert not deepstream_client.should_project(cam(enabled=False), [GATE])
    assert not detection_engine.deepstream_wants(cam(), [preset("p", "1", "Yard", {"regions": {"r1": ZONE}})])


# ── the push ─────────────────────────────────────────────────────────────────

class _Db:
    def __init__(self, camera):
        self.camera = camera

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, *a, **kw):
        return SimpleNamespace(scalar_one_or_none=lambda: self.camera)


@pytest.fixture
def pushes(monkeypatch):
    """ptz_views.push_now with the database, Valkey, CPU analytics and the pipeline call stubbed."""
    c = cam()
    seen = SimpleNamespace(cam=c, presets=[GATE, PARK], applied=[], removed=[], view=MOVING)

    async def presets_ai(db, ids=None):
        return {str(c.id): seen.presets} if seen.presets else {}

    async def current_view(camera_id):
        return seen.view

    async def push_camera(*a, **kw):
        return None

    async def apply_camera(camera, ptz=([], None)):
        seen.applied.append(deepstream_client._envelope(camera, ptz))
        return deepstream_client.CallResult(True)

    async def remove_camera(slug):
        seen.removed.append(slug)
        return deepstream_client.CallResult(True)

    monkeypatch.setattr("backend.db.AsyncSessionLocal", lambda: _Db(c))
    monkeypatch.setattr(ptz_views, "presets_ai", presets_ai)
    monkeypatch.setattr(ptz_track, "current_view", current_view)
    monkeypatch.setattr(analytics_client, "push_camera", push_camera)
    monkeypatch.setattr(deepstream_client, "apply_camera", apply_camera)
    monkeypatch.setattr(deepstream_client, "remove_camera", remove_camera)
    return seen


@pytest.mark.asyncio
async def test_a_view_change_sends_the_new_presets_envelope(pushes, ds_on):
    await ptz_views.push_now(pushes.cam.id, AT_GATE)
    await ptz_views.push_now(pushes.cam.id, MOVING)
    await ptz_views.push_now(pushes.cam.id, {"state": "preset", "preset_id": PARK["id"]})
    arrived, left, next_stop = pushes.applied
    assert arrived["active_activities"] == ["loitering"]
    assert left["active_activities"] == [] and left["activities_data"] == {}
    assert next_stop["active_activities"] == ["restricted_zone_entry"]
    assert all("presets" not in env and "active_preset" not in env for env in pushes.applied)
    assert pushes.removed == []                       # between presets it is a modify, never a removal


@pytest.mark.asyncio
async def test_nothing_is_sent_while_deepstream_is_switched_off(pushes, monkeypatch):
    monkeypatch.setattr(settings, "deepstream_sync_enabled", False)
    await ptz_views.push_now(pushes.cam.id, AT_GATE)
    assert pushes.applied == [] and pushes.removed == []


@pytest.mark.asyncio
async def test_a_view_change_on_a_camera_without_preset_rules_sends_nothing(pushes, ds_on):
    """Its envelope does not depend on where it points; a patrol would re-send it every few seconds."""
    pushes.presets = []
    pushes.cam.analytics_config = WIDE_CFG
    await ptz_views.push_now(pushes.cam.id, AT_GATE)
    assert pushes.applied == []


@pytest.mark.asyncio
async def test_removing_the_last_preset_rule_hands_the_camera_wide_config_back(pushes, ds_on):
    pushes.presets = []
    pushes.cam.analytics_config = WIDE_CFG
    pushes.view = AT_GATE
    await ptz_views.push_now(pushes.cam.id)           # a rules edit: no view handed in
    (env,) = pushes.applied
    assert env["active_activities"] == ["crowd"] and "presets" not in env


@pytest.mark.asyncio
async def test_a_camera_save_looks_the_presets_up_itself(pushes, ds_on):
    """sync_camera from a camera create / update / AI Config save has no PTZ context handed to it."""
    pushes.view = AT_GATE
    await deepstream_client.sync_camera(pushes.cam, "update")
    (env,) = pushes.applied
    assert env["active_activities"] == ["loitering"]
    assert "presets" not in env and "active_preset" not in env


@pytest.mark.asyncio
async def test_not_knowing_the_presets_sends_nothing_rather_than_the_wrong_config(pushes, ds_on, monkeypatch):
    async def broken(db, ids=None):
        raise RuntimeError("db gone")
    monkeypatch.setattr(ptz_views, "presets_ai", broken)
    pushes.cam.analytics_config = WIDE_CFG
    await deepstream_client.sync_camera(pushes.cam, "update")       # never raises
    assert pushes.applied == [] and pushes.removed == []


# ── the pull endpoint ────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_pull_endpoint_returns_the_preset_envelope(client, mint, monkeypatch):
    from backend.routers import camera_analytics
    c = cam()

    async def get_camera(camera_id, db):
        return c

    async def ptz_context(db, cameras):
        return {str(c.id): ([GATE, PARK], AT_GATE)}

    monkeypatch.setattr(camera_analytics, "_get_camera_or_404", get_camera)
    monkeypatch.setattr(camera_analytics, "ptz_context", ptz_context)
    resp = await client.get(f"/api/cameras/{c.id}/analytics/deepstream", headers=mint(roles=["admin"]))
    assert resp.status_code == 200
    body = resp.json()
    assert body["active_activities"] == ["loitering"]
    assert "presets" not in body and "active_preset" not in body
