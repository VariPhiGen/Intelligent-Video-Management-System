"""The recording rule under a race, on a real PostgreSQL.

SKIPPED UNLESS YOU GIVE IT A SCRATCH DATABASE, with the usual two rails:
DATABASE_URL is overridden for alembic (inside the api container it names
the LIVE database), and the scratch database must start empty.

    RECORDING_GUARD_TEST_DB=postgresql+asyncpg://user:pw@host:5432/scratch \\
        python -m pytest services/camera-mgmt/tests/test_recording_guard_db.py

WHAT IT PROVES. An AI activities save and a recording-off save each check the
OTHER's field (services/recording_guard.py). Without a lock both read the
camera before either commits, both pass, and the camera ends up running
activities with recording off. Each test runs the two transactions the way
the endpoints do (lock the row, load, check, write) and holds the first open
while the second starts:
  * with `camera_store.lock_row`, the second waits, then sees the first's
    write and is refused: exactly one wins;
  * the control, without the lock, reaches the bad state, so the first test
    is about the lock and not about timing.
It also counts a PTZ camera's preset activities, which a camera whose AI
follows its presets runs instead of its own.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

DB_URL = os.environ.get("RECORDING_GUARD_TEST_DB")

pytestmark = pytest.mark.skipif(
    not DB_URL, reason="set RECORDING_GUARD_TEST_DB to a scratch database URL")

if DB_URL:
    pytest.importorskip("alembic", reason="alembic is not installed here (it lives in the api image)")
    asyncpg = pytest.importorskip("asyncpg")
    from alembic import command                                  # noqa: E402
    from alembic.config import Config                            # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ACTIVITY = {"type": "restricted_zone_entry", "regions": [], "params": {}}


def _url() -> str:
    return DB_URL if "+asyncpg" in DB_URL else DB_URL.replace("postgresql://",
                                                              "postgresql+asyncpg://")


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
    tables = _q("SELECT count(*) AS n FROM information_schema.tables "
                "WHERE table_schema = 'public'")[0]["n"]
    if tables:                                          # RAIL 2
        pytest.fail(f"RECORDING_GUARD_TEST_DB is not empty ({tables} tables) — refusing to run")
    command.upgrade(_cfg(), "head")
    return True


@pytest.fixture
def camera(migrated):
    _q("DELETE FROM cameras")
    return _q("INSERT INTO cameras (slug, name, rtsp_url, stage, recording, analytics_config) "
              "VALUES ('gate-a1b2', 'Gate', 'rtsp://10.0.0.1/gate', 'registered', true, "
              "'{\"regions\": {}, \"activities\": []}'::jsonb) RETURNING id")[0]["id"]


async def _waiting_for_a_lock(deadline_s: float = 5.0) -> bool:
    """True once some backend in this database is blocked on a row lock."""
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        rows = await _fetch("SELECT count(*) AS n FROM pg_stat_activity "
                            "WHERE datname = current_database() AND wait_event_type = 'Lock'")
        if rows[0]["n"]:
            return True
        await asyncio.sleep(0.05)
    return False


async def _race(camera_id, *, lock: bool) -> dict:
    """AI save (A) holds its transaction open; recording-off (B) starts meanwhile."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from backend.models import Camera
    from backend.services import camera_store, recording_guard

    engine = create_async_engine(_url())
    outcome = {}
    a_wrote, b_checked = asyncio.Event(), asyncio.Event()

    async def ai_save():
        async with AsyncSession(engine) as s, s.begin():
            if lock:
                await camera_store.lock_row(s, camera_id)
            cam = await s.get(Camera, camera_id)
            assert recording_guard.save_refusal(cam.recording, [ACTIVITY]) is None
            cam.analytics_config = {"regions": {}, "activities": [ACTIVITY]}
            await s.flush()
            a_wrote.set()
            # Held open until B has either blocked on the lock or done its check.
            if lock:
                assert await _waiting_for_a_lock(), "B never waited for A's row lock"
            else:
                await b_checked.wait()
        outcome["ai"] = "saved"

    async def recording_off():
        await a_wrote.wait()
        async with AsyncSession(engine) as s, s.begin():
            if lock:
                await camera_store.lock_row(s, camera_id)
            cam = await s.get(Camera, camera_id)
            refusal = recording_guard.recording_off_refusal(
                recording_guard.activity_count(cam.analytics_config)
                + await camera_store.preset_activity_count(s, camera_id))
            b_checked.set()
            if refusal:
                outcome["recording_off"] = "refused"
                return
            cam.recording = False
        outcome["recording_off"] = "saved"

    try:
        await asyncio.wait_for(asyncio.gather(ai_save(), recording_off()), timeout=30)
    finally:
        await engine.dispose()
    return outcome


def _state(camera_id):
    row = _q("SELECT recording, jsonb_array_length(analytics_config->'activities') AS n "
             "FROM cameras WHERE id = $1", camera_id)[0]
    return row["recording"], row["n"]


def test_with_the_row_lock_exactly_one_of_the_two_saves_wins(camera):
    outcome = asyncio.run(_race(camera, lock=True))
    assert outcome == {"ai": "saved", "recording_off": "refused"}
    assert _state(camera) == (True, 1)


def test_without_the_lock_both_pass_and_reach_the_bad_state(camera):
    """The control: proves the race is real, so the test above is about the lock."""
    outcome = asyncio.run(_race(camera, lock=False))
    assert outcome == {"ai": "saved", "recording_off": "saved"}
    assert _state(camera) == (False, 1)


def test_preset_activities_are_counted_across_presets(camera):
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from backend.services import camera_store

    two = '{"regions": {}, "activities": [{"type": "a"}, {"type": "b"}]}'
    one = '{"regions": {}, "activities": [{"type": "c"}]}'
    for token, cfg in (("1", two), ("2", one), ("3", None)):
        _q("INSERT INTO ptz_presets (id, camera_id, token, name, analytics_config) "
           "VALUES (gen_random_uuid(), $1, $2, $2, $3::jsonb)", camera, token, cfg)

    async def count():
        engine = create_async_engine(_url())
        try:
            async with AsyncSession(engine) as s:
                return await camera_store.preset_activity_count(s, camera)
        finally:
            await engine.dispose()

    assert asyncio.run(count()) == 3
