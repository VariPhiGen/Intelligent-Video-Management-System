"""What migration 086's downgrade does to stored Quality frames, on a real database.

SKIPPED UNLESS YOU GIVE IT A SCRATCH DATABASE, with the same two rails as
test_quality_review_db.py: DATABASE_URL is overridden for alembic (inside the
api container it names the LIVE database), and the scratch database must start
empty.

    QUALITY_MIGRATION_TEST_DB=postgresql+asyncpg://user:pw@host:5432/scratch \\
        python -m pytest services/camera-mgmt/tests/test_quality_evidence_migration_db.py

WHY. Before 086 nothing knew the object store held quality frames. A
downgrade that only dropped `object_key` would strand them under `quality/`,
where no page could show them and no erasure could remove them. These tests
prove the downgrade instead:
  * copies every stored frame back into `jpeg`, leaves a frame kept in the
    row as it was, and leaves a frame whose object vanished without one
  * deletes everything under `quality/`, orphans included, and nothing else
  * stops with the database untouched when the store is unreachable, or when
    frames are in a store that is no longer configured
  * needs no store at all when no frame was ever put in one

The store is an in-memory stand-in for MinIO, patched into the app's own
client, which is the one the migration uses.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

DB_URL = os.environ.get("QUALITY_MIGRATION_TEST_DB")

pytestmark = pytest.mark.skipif(
    not DB_URL, reason="set QUALITY_MIGRATION_TEST_DB to a scratch database URL")

if DB_URL:
    pytest.importorskip("alembic", reason="alembic is not installed here (it lives in the api image)")
    asyncpg = pytest.importorskip("asyncpg")
    from alembic import command                                  # noqa: E402
    from alembic.config import Config                            # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NOW = datetime.now(timezone.utc).replace(microsecond=0)
SLUG = "gate-a1b2"


def _alembic_url() -> str:
    return DB_URL if "+asyncpg" in DB_URL else DB_URL.replace("postgresql://",
                                                              "postgresql+asyncpg://")


def _cfg():
    os.environ["DATABASE_URL"] = _alembic_url()          # RAIL 1
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", _alembic_url())
    return cfg


async def _fetch(sql, *args):
    conn = await asyncpg.connect(_alembic_url().replace("+asyncpg", ""))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def _q(sql, *args):
    return asyncio.run(_fetch(sql, *args))


def _revision() -> str:
    return _q("SELECT version_num FROM alembic_version")[0]["version_num"]


def _columns() -> set[str]:
    return {r["column_name"] for r in _q(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'quality_review_evidence'")}


@pytest.fixture(scope="module")
def camera():
    tables = _q("SELECT count(*) AS n FROM information_schema.tables "
                "WHERE table_schema = 'public'")[0]["n"]
    if tables:                                          # RAIL 2
        pytest.fail(f"QUALITY_MIGRATION_TEST_DB is not empty ({tables} tables) — refusing to run")
    command.upgrade(_cfg(), "head")
    return _q("INSERT INTO cameras (slug, name, rtsp_url, stage) "
              "VALUES ($1, 'Gate', 'rtsp://10.0.0.1/gate', 'registered') RETURNING id", SLUG)[0]["id"]


@pytest.fixture
def at_head(camera):
    """Each test starts at head with no reviews, and is put back at head."""
    if "object_key" not in _columns():
        command.upgrade(_cfg(), "head")
    _q("DELETE FROM analytics_events")
    yield camera
    if "object_key" not in _columns():
        command.upgrade(_cfg(), "head")
    _q("DELETE FROM analytics_events")


def _review(camera_id, *, object_key=None, jpeg=None) -> uuid.UUID:
    """An AI event, its review, and its evidence row as 086's code writes it."""
    event_id, review_id = uuid.uuid4(), uuid.uuid4()
    _q("INSERT INTO analytics_events (id, camera_id, activity, started_at, expires_at) "
       "VALUES ($1, $2, 'restricted_zone_entry', $3, $4)",
       event_id, camera_id, NOW - timedelta(minutes=5), NOW + timedelta(days=30))
    _q("INSERT INTO quality_reviews (id, kind, event_id, camera_slug, label, occurred_at) "
       "VALUES ($1, 'ai_event', $2, $3, 'restricted_zone_entry', $4)",
       review_id, event_id, SLUG, NOW - timedelta(minutes=5))
    size = len(jpeg) if jpeg is not None else 7
    _q("INSERT INTO quality_review_evidence (review_id, jpeg, object_key, bytes, attempts, stored_at) "
       "VALUES ($1, $2, $3, $4, 0, $5)", review_id, jpeg, object_key, size, NOW)
    return review_id


def _jpeg(review_id):
    return _q("SELECT jpeg FROM quality_review_evidence WHERE review_id = $1", review_id)[0]["jpeg"]


@pytest.fixture
def bucket(monkeypatch):
    """In-memory MinIO, patched into the client the migration imports."""
    from backend.services import object_store

    store: dict[str, bytes] = {}
    monkeypatch.setattr(object_store, "is_configured", lambda: True)
    monkeypatch.setattr(object_store, "get", lambda key: store.get(key))
    monkeypatch.setattr(object_store, "delete_many",
                        lambda keys: sum(1 for k in list(keys) if store.pop(k, None) is not None))
    monkeypatch.setattr(object_store, "list_keys",
                        lambda prefix, limit=1000: sorted(k for k in store if k.startswith(prefix))[:limit])
    return store


def test_downgrade_moves_stored_frames_into_the_row_and_empties_the_prefix(at_head, bucket):
    stored = _review(at_head, object_key=f"quality/{SLUG}/a.jpg")
    bucket[f"quality/{SLUG}/a.jpg"] = b"\xff\xd8stored"
    inline = _review(at_head, jpeg=b"\xff\xd8inline")             # kept in the row before 086
    vanished = _review(at_head, object_key=f"quality/{SLUG}/gone.jpg")
    bucket[f"quality/{SLUG}/orphan.jpg"] = b"no row points here"
    bucket["heatmaps/cam/2026-11-14/s/0900.jpg"] = b"not ours"

    command.downgrade(_cfg(), "085")

    assert _revision() == "085"
    assert "object_key" not in _columns()
    assert _jpeg(stored) == b"\xff\xd8stored"
    assert _jpeg(inline) == b"\xff\xd8inline"
    # The earlier code asks the recording for a frame it does not have.
    assert _jpeg(vanished) is None
    assert sorted(bucket) == ["heatmaps/cam/2026-11-14/s/0900.jpg"]


def test_an_upgrade_after_the_downgrade_counts_the_returned_frames(at_head, bucket):
    rid = _review(at_head, object_key=f"quality/{SLUG}/b.jpg")
    frame = b"\xff\xd8returned"
    bucket[f"quality/{SLUG}/b.jpg"] = frame
    command.downgrade(_cfg(), "085")
    command.upgrade(_cfg(), "head")
    row = _q("SELECT jpeg, object_key, bytes FROM quality_review_evidence WHERE review_id = $1", rid)[0]
    assert (row["jpeg"], row["object_key"], row["bytes"]) == (frame, None, len(frame))


def test_an_unreachable_store_stops_the_downgrade_with_nothing_changed(at_head, bucket, monkeypatch):
    from backend.services import object_store

    rid = _review(at_head, object_key=f"quality/{SLUG}/c.jpg")
    bucket[f"quality/{SLUG}/c.jpg"] = b"\xff\xd8kept"

    def down(*a, **k):
        raise object_store.ObjectStoreError("connection refused")

    monkeypatch.setattr(object_store, "list_keys", down)
    before = _revision()
    with pytest.raises(object_store.ObjectStoreError):
        command.downgrade(_cfg(), "085")

    assert _revision() == before                   # the whole downgrade rolled back
    row = _q("SELECT jpeg, object_key FROM quality_review_evidence WHERE review_id = $1", rid)[0]
    assert (row["jpeg"], row["object_key"]) == (None, f"quality/{SLUG}/c.jpg")
    assert bucket[f"quality/{SLUG}/c.jpg"] == b"\xff\xd8kept"


def test_a_read_failing_midway_stops_the_downgrade_with_nothing_changed(at_head, bucket, monkeypatch):
    from backend.services import object_store

    first = _review(at_head, object_key=f"quality/{SLUG}/d1.jpg")
    _review(at_head, object_key=f"quality/{SLUG}/d2.jpg")
    bucket[f"quality/{SLUG}/d1.jpg"] = b"one"
    bucket[f"quality/{SLUG}/d2.jpg"] = b"two"
    reads = []

    def flaky(key):
        reads.append(key)
        if len(reads) == 2:
            raise object_store.ObjectStoreError("read timeout")
        return bucket.get(key)

    monkeypatch.setattr(object_store, "get", flaky)
    before = _revision()
    with pytest.raises(object_store.ObjectStoreError):
        command.downgrade(_cfg(), "085")

    assert _revision() == before                   # the whole downgrade rolled back
    assert _jpeg(first) is None                    # the copy rolled back with the rest
    assert sorted(bucket) == [f"quality/{SLUG}/d1.jpg", f"quality/{SLUG}/d2.jpg"]


def test_frames_in_a_store_that_is_no_longer_configured_stop_the_downgrade(at_head, monkeypatch):
    from backend.services import object_store

    _review(at_head, object_key=f"quality/{SLUG}/e.jpg")
    monkeypatch.setattr(object_store, "is_configured", lambda: False)
    before = _revision()
    with pytest.raises(RuntimeError, match="no store is configured"):
        command.downgrade(_cfg(), "085")
    assert _revision() == before


def test_no_store_is_needed_when_no_frame_was_put_in_one(at_head, monkeypatch):
    from backend.services import object_store

    rid = _review(at_head, jpeg=b"\xff\xd8inline")
    monkeypatch.setattr(object_store, "is_configured", lambda: False)

    def untouchable(*a, **k):
        raise AssertionError("the store was used although nothing was in it")

    for name in ("get", "list_keys", "delete_many"):
        monkeypatch.setattr(object_store, name, untouchable)
    command.downgrade(_cfg(), "085")
    assert _revision() == "085"
    assert _jpeg(rid) == b"\xff\xd8inline"
