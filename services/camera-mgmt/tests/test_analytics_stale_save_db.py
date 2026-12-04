"""Stale analytics saves are refused, not applied — on a real PostgreSQL (docs/features/analytics-stale-save.md).

SKIPPED UNLESS YOU GIVE IT A SCRATCH DATABASE, with the usual two rails:
DATABASE_URL is overridden for alembic (inside the api container it names
the LIVE database), and the scratch database must start empty.

    ANALYTICS_STALE_SAVE_TEST_DB=postgresql+asyncpg://user:pw@host:5432/scratch \\
        python -m pytest services/camera-mgmt/tests/test_analytics_stale_save_db.py

WHAT IT PROVES. Both analytics PUTs replace the whole config. The real endpoint
functions run here against real transactions, with only the outbound edges
(engine push, DeepStream, audit) replaced by recorders:
  * a second editor saving with the revision it opened before the first
    editor's save gets 412, and the first editor's change survives (camera and
    preset);
  * edits outside analytics (name, motion, indexing, recording) leave the
    camera's revision alone;
  * a preset that moved after the editor opened is stale even with identical
    zones, and its pending review survives the refused save;
  * two saves with one revision, overlapping for real: exactly one commits;
  * a PTZ writer (ptz_presets.sync) waits for a preset save's camera lock, so
    the save cannot clear a review that arrived after its revision check. Run
    the same overlap without that lock and the review is lost — that is the bug
    the lock closes. (The editor opens a preset that already has a review, as
    in production: the save writes "no review" over whatever is stored. With no
    review at open, the ORM sees None -> None, writes nothing, and the race
    hides.)
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

DB_URL = os.environ.get("ANALYTICS_STALE_SAVE_TEST_DB")

pytestmark = pytest.mark.skipif(
    not DB_URL, reason="set ANALYTICS_STALE_SAVE_TEST_DB to a scratch database URL")

if DB_URL:
    pytest.importorskip("alembic", reason="alembic is not installed here (it lives in the api image)")
    asyncpg = pytest.importorskip("asyncpg")
    from alembic import command                                  # noqa: E402
    from alembic.config import Config                            # noqa: E402

os.environ.setdefault("VMS_SETTINGS_NO_ENV_FILE", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DOCK = {"kind": "zone", "name": "Dock", "color": "#00ff00", "points": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]]}
YARD = {"kind": "zone", "name": "Yard", "color": "#0000ff", "points": [[0.6, 0.6], [0.9, 0.6], [0.9, 0.9]]}
ACTIVITY = {"type": "restricted_zone_entry", "regions": ["z1"], "params": {}}


def _url() -> str:
    return DB_URL if "+asyncpg" in DB_URL else DB_URL.replace("postgresql://", "postgresql+asyncpg://")


def _cfg():
    os.environ["DATABASE_URL"] = _url()                  # RAIL 1
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", _url())
    return cfg


async def _fetch(sql, *args):
    conn = await asyncpg.connect(_url().replace("+asyncpg", ""))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def _q(sql, *args):
    return asyncio.run(_fetch(sql, *args))


@pytest.fixture(scope="module")
def migrated():
    tables = _q("SELECT count(*) AS n FROM information_schema.tables WHERE table_schema = 'public'")[0]["n"]
    if tables:                                          # RAIL 2
        pytest.fail(f"ANALYTICS_STALE_SAVE_TEST_DB is not empty ({tables} tables) — refusing to run")
    command.upgrade(_cfg(), "head")
    return True


@pytest.fixture
def camera(migrated):
    _q("DELETE FROM ptz_presets")
    _q("DELETE FROM cameras")
    return _q("INSERT INTO cameras (slug, name, rtsp_url, stage, recording, analytics_config) "
              "VALUES ('gate-a1b2', 'Gate', 'rtsp://10.0.0.1/gate', 'registered', true, $1::jsonb) RETURNING id",
              '{"regions": {"z1": %s}, "activities": []}' % _json(DOCK))[0]["id"]


@pytest.fixture
def preset(camera):
    """A preset with zones and a reference picture (placeholder bytes, not an image)."""
    _q("INSERT INTO ptz_presets (id, camera_id, token, name, analytics_config, pan, tilt, zoom, reference) "
       "VALUES (gen_random_uuid(), $1, '1', 'Gate', $2::jsonb, 0.0, 0.0, 0.0, $3)",
       camera, '{"regions": {"z1": %s}, "activities": []}' % _json(DOCK), b"placeholder-reference")
    return "1"


def _json(v) -> str:
    import json
    return json.dumps(v)


@pytest.fixture
def edges(monkeypatch):
    """The endpoints' outbound edges, recorded instead of called. Returns the audit entries written."""
    from backend.routers import camera_analytics, ptz
    from backend.services.analytics import analytics_client
    from backend.services.ptz import ptz_views

    audits: list[dict] = []

    async def _record(request, principal, action, **kw):
        audits.append({"action": action, **kw})

    async def _none(*a, **kw):
        return None

    for module in (camera_analytics, ptz):
        monkeypatch.setattr(module.audit_svc, "record", _record)
        monkeypatch.setattr(module, "get_principal", _none)
    monkeypatch.setattr(analytics_client, "push_camera", _none)
    monkeypatch.setattr(camera_analytics, "sync_camera", _none)
    monkeypatch.setattr(ptz_views, "push_now", _none)
    return audits


def _body(regions: dict, activities: list):
    from backend.models import AnalyticsConfigBody
    return AnalyticsConfigBody(regions=regions, activities=activities)


async def _session(engine):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    # As backend/db.py configures it, so the endpoints behave as in production.
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)()


async def _with_engine(fn):
    from sqlalchemy.ext.asyncio import create_async_engine
    engine = create_async_engine(_url())
    try:
        return await asyncio.wait_for(fn(engine), timeout=30)
    finally:
        await engine.dispose()


def _etag(rev: str) -> str:
    return f'"{rev}"'


async def _camera_revision(engine, camera_id) -> str:
    from backend.routers.cameras import _build_response, _get_camera_or_404
    async with await _session(engine) as s:
        return _build_response(await _get_camera_or_404(camera_id, s)).analytics_revision


async def _put_camera(engine, camera_id, body, if_match):
    from backend.routers.camera_analytics import update_analytics_config
    async with await _session(engine) as s:
        return await update_analytics_config(camera_id, body, None, s, if_match)


async def _preset_revision(engine, camera_id, token) -> str:
    from backend.routers.ptz import get_preset_analytics
    async with await _session(engine) as s:
        return (await get_preset_analytics(camera_id, token, s))["revision"]


async def _put_preset(engine, camera_id, token, body, if_match):
    from backend.routers.ptz import put_preset_analytics
    async with await _session(engine) as s:
        return await put_preset_analytics(camera_id, token, body, None, s, if_match)


def _stored_camera(camera_id) -> dict:
    import json
    return json.loads(_q("SELECT analytics_config::text AS c FROM cameras WHERE id = $1", camera_id)[0]["c"])


def _stored_preset(camera_id, token) -> dict:
    import json
    row = _q("SELECT analytics_config::text AS c, analytics_review::text AS r, previous_reference IS NOT NULL AS before "
             "FROM ptz_presets WHERE camera_id = $1 AND token = $2", camera_id, token)[0]
    return {"config": json.loads(row["c"]) if row["c"] else None,
            "review": json.loads(row["r"]) if row["r"] else None, "before": row["before"]}


def _refused(exc) -> dict:
    assert exc.value.status_code == 412, exc.value
    assert exc.value.detail["code"] == "analytics_stale"
    return exc.value.detail


# ── AC1 / AC2: the second editor is refused and the first editor's change survives ──

def test_stale_camera_save_is_refused_and_first_edit_survives(camera, edges):
    from fastapi import HTTPException

    async def run(engine):
        opened = await _camera_revision(engine, camera)              # both editors open the camera
        first = await _put_camera(engine, camera, _body({"z1": DOCK, "z2": YARD}, []), _etag(opened))
        with pytest.raises(HTTPException) as exc:
            await _put_camera(engine, camera, _body({"z1": DOCK}, [ACTIVITY]), _etag(opened))
        return opened, first, exc

    opened, first, exc = asyncio.run(_with_engine(run))
    detail = _refused(exc)
    assert first.analytics_revision != opened
    assert detail["current_revision"] == first.analytics_revision
    stored = _stored_camera(camera)
    assert set(stored["regions"]) == {"z1", "z2"}                    # the first editor's zone
    assert stored["activities"] == []                                # the second editor's activity is not stored
    assert [a["detail"]["section"] for a in edges] == ["analytics"]  # the refused save audited nothing


def test_stale_preset_save_is_refused_and_first_edit_survives(camera, preset, edges):
    from fastapi import HTTPException

    async def run(engine):
        opened = await _preset_revision(engine, camera, preset)
        first = await _put_preset(engine, camera, preset, _body({"z1": DOCK, "z2": YARD}, []), _etag(opened))
        with pytest.raises(HTTPException) as exc:
            await _put_preset(engine, camera, preset, _body({"z1": DOCK}, [ACTIVITY]), _etag(opened))
        return opened, first, exc

    opened, first, exc = asyncio.run(_with_engine(run))
    assert _refused(exc)["current_revision"] == first["revision"] != opened
    stored = _stored_preset(camera, preset)["config"]
    assert set(stored["regions"]) == {"z1", "z2"} and stored["activities"] == []
    assert len(edges) == 1


# ── AC3: edits outside analytics never make an open editor stale ──

def test_unrelated_camera_edits_keep_the_revision(camera, edges):
    async def opened(engine):
        return await _camera_revision(engine, camera)

    before = asyncio.run(_with_engine(opened))
    _q("UPDATE cameras SET name = 'Gate 2', motion_detection = true, search_indexing = true, "
       "search_domains = ARRAY['person'], recording = true WHERE id = $1", camera)

    async def save(engine):
        assert await _camera_revision(engine, camera) == before
        return await _put_camera(engine, camera, _body({"z1": {**DOCK, "name": "Dock 2"}}, []), _etag(before))

    saved = asyncio.run(_with_engine(save))
    assert saved.name == "Gate 2"
    assert _stored_camera(camera)["regions"]["z1"]["name"] == "Dock 2"


# ── AC4: a preset that moved is stale even with identical zones; its review survives ──

def test_moved_preset_keeps_its_pending_review(camera, preset, edges):
    from fastapi import HTTPException

    from backend.services.ptz import ptz_presets

    async def run(engine):
        opened = await _preset_revision(engine, camera, preset)
        # The camera now reports the preset somewhere else: re-stored in its own web page. The real writer runs.
        async with await _session(engine) as s:
            await ptz_presets.sync(s, camera, [{"token": preset, "name": "Gate", "pan": 0.5, "tilt": 0.0, "zoom": 0.0}])
        with pytest.raises(HTTPException) as exc:
            await _put_preset(engine, camera, preset, _body({"z1": DOCK}, []), _etag(opened))
        return exc

    exc = asyncio.run(_with_engine(run))
    _refused(exc)
    after = _stored_preset(camera, preset)
    assert after["config"]["regions"] == {"z1": DOCK}                # the zones hashed the same all along
    assert after["review"]["state"] == "awaiting_picture"            # and the pending review was not cleared
    assert after["before"] is True
    assert edges == []


# ── AC5: two overlapping saves with one revision — exactly one commits ──

async def _waiting_for_a_lock(deadline_s: float = 5.0) -> bool:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        rows = await _fetch("SELECT count(*) AS n FROM pg_stat_activity "
                            "WHERE datname = current_database() AND wait_event_type = 'Lock'")
        if rows[0]["n"]:
            return True
        await asyncio.sleep(0.05)
    return False


def _hold_first_save(monkeypatch, release: asyncio.Event, inside: asyncio.Event):
    """Pause the FIRST save inside its transaction, after its revision check and while it holds the camera lock
    (the catalog read is the next step the endpoints take); later calls pass straight through."""
    from backend.services.analytics import activity_catalog

    real = activity_catalog.catalog_rows
    calls = {"n": 0}

    async def held(db):
        calls["n"] += 1
        if calls["n"] == 1:
            inside.set()
            await release.wait()
        return await real(db)

    monkeypatch.setattr(activity_catalog, "catalog_rows", held)


def test_concurrent_saves_one_wins(camera, edges, monkeypatch):
    from fastapi import HTTPException

    async def run(engine):
        release, inside = asyncio.Event(), asyncio.Event()
        _hold_first_save(monkeypatch, release, inside)
        opened = await _camera_revision(engine, camera)
        first = asyncio.create_task(_put_camera(engine, camera, _body({"z1": DOCK, "z2": YARD}, []), _etag(opened)))
        await inside.wait()
        second = asyncio.create_task(_put_camera(engine, camera, _body({"z1": {**DOCK, "name": "B"}}, []),
                                                 _etag(opened)))
        assert await _waiting_for_a_lock(), "the second save never waited for the first one's camera lock"
        release.set()
        return await asyncio.gather(first, second, return_exceptions=True)

    first, second = asyncio.run(_with_engine(run))
    assert not isinstance(first, Exception), first
    assert isinstance(second, HTTPException) and second.status_code == 412
    stored = _stored_camera(camera)
    assert set(stored["regions"]) == {"z1", "z2"} and stored["regions"]["z1"]["name"] == "Dock"
    assert len(edges) == 1


# ── D5: a PTZ writer waits for a preset save's lock, so a review that arrives meanwhile is kept ──

def _overlap_sync_with_a_preset_save(camera, preset, monkeypatch, *, lock: bool) -> dict:
    from backend.services import camera_store
    from backend.services.ptz import ptz_presets

    if not lock:
        async def no_lock(db, camera_id):
            return None
        monkeypatch.setattr(camera_store, "lock_row", no_lock)

    # The editor opens the preset while an earlier, small view change is on show ("shifted", still running).
    _q("UPDATE ptz_presets SET analytics_review = $3::jsonb, previous_reference = $4 "
       "WHERE camera_id = $1 AND token = $2", camera, preset,
       _json({"state": "shifted", "at": "2026-12-01T10:00:00+00:00", "note": "zones moved 3 % right",
              "reason": "re-saved", "by": "op", "offset": [0.03, 0.0], "zoom_changed": False,
              "previous_config": None}), b"placeholder-before")

    async def run(engine):
        release, inside = asyncio.Event(), asyncio.Event()
        _hold_first_save(monkeypatch, release, inside)
        opened = await _preset_revision(engine, camera, preset)
        save = asyncio.create_task(_put_preset(engine, camera, preset, _body({"z1": DOCK}, []), _etag(opened)))
        await inside.wait()                          # the save has checked its revision and holds the lock

        async def moved():
            async with await _session(engine) as s:
                await ptz_presets.sync(s, camera, [{"token": preset, "name": "Gate", "pan": 0.5, "tilt": 0.0,
                                                    "zoom": 0.0}])
        sync = asyncio.create_task(moved())
        waited = await _waiting_for_a_lock(deadline_s=2.0 if lock else 0.5)
        if not lock:
            await sync                                # nothing stops it: it commits inside the save's window
        release.set()
        await asyncio.gather(save, sync)
        return waited

    waited = asyncio.run(_with_engine(run))
    return {"waited": waited, **_stored_preset(camera, preset)}


def test_ptz_writer_waits_for_a_preset_save_and_its_review_survives(camera, preset, edges, monkeypatch):
    out = _overlap_sync_with_a_preset_save(camera, preset, monkeypatch, lock=True)
    assert out["waited"], "ptz_presets.sync never waited for the preset save's camera lock"
    # The save cleared the review its editor showed ("shifted"); the move that came after it is kept.
    assert out["review"]["state"] == "awaiting_picture"


def test_without_the_lock_the_save_clears_a_review_it_never_saw(camera, preset, edges, monkeypatch):
    """The control: the same overlap with lock_row disabled loses the review, so the test above is about the lock."""
    out = _overlap_sync_with_a_preset_save(camera, preset, monkeypatch, lock=False)
    assert out["review"] is None
