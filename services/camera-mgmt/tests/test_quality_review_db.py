"""Quality review against a real PostgreSQL — the half a stub cannot reach.

SKIPPED UNLESS YOU GIVE IT A SCRATCH DATABASE, with the same two rails as
test_ai_events_db.py: DATABASE_URL is overridden for alembic (inside the api
container it names the LIVE database), and the scratch database must start
empty.

    QUALITY_TEST_DB=postgresql+asyncpg://user:pw@host:5432/scratch \\
        python -m pytest services/camera-mgmt/tests/test_quality_review_db.py

WHAT IT PROVES, none of which the stub suites can:
  * two decisions against the same revision: exactly one wins, the other is a
    conflict, and only one outbox row exists — the conditional UPDATE under
    READ COMMITTED, not a read-then-write
  * a relabel makes a reviewer's open decision stale
  * approve queues the unchanged legacy payload and clears the expiry; with no
    destination it records "approved, not published" and queues nothing
  * reject restores the ordinary clock, but never undoes a deliberate keep
  * a label whose frame has expired cannot be approved
  * enrolment commits with the annotation or not at all
  * AI events: only new inserts are enrolled, a replay is not, and the
    activity list narrows it
  * the review dies with its annotation or event (CASCADE), and the purge
    counts what was still pending
  * the queue's filters and per-state counts
  * the volume guard (085): one review per object within the window, the
    hourly cap per activity, and what either turned away is counted, not lost
  * the evidence frame (085): captured once, retried on a miss, given up with
    a reason, served from the stored copy, and gone with its event
  * bulk reject reports a stale item as a conflict instead of overwriting it
  * the CSV export follows the filters and neutralises formula cells
  * the settings' activity list is what cameras and PTZ presets have
    configured (DeepStream keys included), not the CPU engine's catalog
  * decision outputs (087): an approval writes ONE outbox row naming every
    Approved destination that takes the item's kind, in the decision's
    transaction, so a race writes one set; a rejection queues one Label Studio
    upload to the label's project (or the default), none when unmapped (and
    the item says why) or off; the item shows each destination's state, a
    removed destination as "not sent"; erasure cancels what has not gone
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

DB_URL = os.environ.get("QUALITY_TEST_DB")

pytestmark = pytest.mark.skipif(
    not DB_URL, reason="set QUALITY_TEST_DB to a scratch database URL")

if DB_URL:
    pytest.importorskip("alembic", reason="alembic is not installed here (it lives in the api image)")
    asyncpg = pytest.importorskip("asyncpg")
    from alembic import command                                  # noqa: E402
    from alembic.config import Config                            # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _alembic_url() -> str:
    return DB_URL if "+asyncpg" in DB_URL else DB_URL.replace("postgresql://",
                                                              "postgresql+asyncpg://")


def _dsn() -> str:
    return _alembic_url().replace("+asyncpg", "")


def _cfg():
    os.environ["DATABASE_URL"] = _alembic_url()          # RAIL 1
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", _alembic_url())
    return cfg


async def _fetch(sql, *args):
    conn = await asyncpg.connect(_dsn())
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def _q(sql, *args):
    return asyncio.run(_fetch(sql, *args))


def _run(fn):
    """Run `fn(engine)` on a fresh engine — an asyncpg pool belongs to one loop."""
    from sqlalchemy.ext.asyncio import create_async_engine

    async def go():
        engine = create_async_engine(_alembic_url())
        try:
            return await fn(engine)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _session(fn):
    from sqlalchemy.ext.asyncio import AsyncSession

    async def go(engine):
        async with AsyncSession(engine, expire_on_commit=False) as s:
            return await fn(s)

    return _run(go)


@pytest.fixture(scope="module")
def cams(monkeypatch_module):
    tables = _q("SELECT count(*) AS n FROM information_schema.tables "
                "WHERE table_schema = 'public'")[0]["n"]
    if tables:                                          # RAIL 2
        pytest.fail(f"QUALITY_TEST_DB is not empty ({tables} tables) — refusing to run")
    command.upgrade(_cfg(), "head")
    cfg = {"regions": {"region_1": {"kind": "zone", "name": "Zone 1", "color": "#4fd1c5",
                                    "points": [[0.1, 0.1], [0.9, 0.1], [0.5, 0.9]],
                                    "direction": None}},
           "activities": [{"type": a, "regions": ["region_1"], "params": {}}
                          for a in ("restricted_zone_entry", "no_person_area")]}
    row = _q("INSERT INTO cameras (slug, name, rtsp_url, stage, analytics_config) "
             "VALUES ('gate-a1b2', 'Gate', 'rtsp://10.0.0.1/gate', 'registered', $1::jsonb) "
             "RETURNING id", json.dumps(cfg))
    # annotations.class_key is a foreign key into the taxonomy.
    for key in ("no_helmet", "no_vest"):
        _q("INSERT INTO label_classes (key, label, color, sort_order, active) "
           "VALUES ($1, $1, '#ffcc00', 0, true) ON CONFLICT (key) DO NOTHING", key)
    return {"gate-a1b2": row[0]["id"]}


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    # The purge's audit entry opens its own session on the app's database;
    # this suite has only the scratch one.
    from backend.services import audit
    recorded = []

    async def _log_event(**kw):
        recorded.append(kw)

    mp.setattr(audit, "log_event", _log_event)
    mp.recorded = recorded
    yield mp
    mp.undo()


@pytest.fixture(autouse=True)
def clean(cams):
    for table in ("event_outbox", "event_destinations",
                  "quality_review_skips", "quality_review_evidence", "quality_reviews",
                  "qa_publish_outbox", "annotations",
                  "analytics_events", "qa_sink_config", "quality_review_config"):
        _q(f"DELETE FROM {table}")
    yield


def _annotation(**over):
    from backend.models import Annotation

    values = dict(id=uuid.uuid4(), camera_slug="gate-a1b2", class_key="no_helmet",
                  captured_at=NOW - timedelta(hours=1), bbox_x=10.0, bbox_y=20.0,
                  bbox_w=30.0, bbox_h=40.0, frame_width=1920, frame_height=1080,
                  image_path="gate-a1b2/x.jpg", dataset_id=None,
                  expires_at=NOW + timedelta(days=1), kept_reason=None,
                  created_by="op1", created_at=NOW)
    values.update(over)
    return Annotation(**values)


def _sink(s):
    from backend.models import QaSinkConfig

    s.add(QaSinkConfig(id=1, enabled=True, bootstrap_servers="kafka.invalid:9092",
                       kafka_topic="vms-review", payload_topic="vms_annotation",
                       severity="low", s3_bucket="frames", s3_prefix="annotations/",
                       class_map={}))


def _enrolled(*, sink=False, **over):
    """One manual label, enrolled the way the save route does it."""
    from backend.services.quality import quality_review as qr

    async def go(s):
        if sink:
            _sink(s)
        row = _annotation(**over)
        s.add(row)
        review = qr.enroll_annotation(s, row, await qr.get_config(s))
        await s.commit()
        return row.id, review.id

    return _session(go)


def _decide(review_id, decision="approve", revision=1, actor="sup1"):
    from backend.services.quality import quality_review as qr

    async def go(s):
        return await qr.decide(s, review_id, decision=decision, revision=revision,
                               reason=None, actor=actor)

    return _session(go)


# ── Deciding ────────────────────────────────────────────────────────────────


def test_two_decisions_against_one_revision_exactly_one_wins(cams):
    from backend.services.quality import quality_review as qr
    from sqlalchemy.ext.asyncio import AsyncSession

    _, rid = _enrolled(sink=True)

    async def both(engine):
        async def one(actor, decision):
            async with AsyncSession(engine, expire_on_commit=False) as s:
                try:
                    await qr.decide(s, rid, decision=decision, revision=1,
                                    reason=None, actor=actor)
                    return "won"
                except qr.Conflict as exc:
                    return f"conflict:{exc.review.state}"
        return await asyncio.gather(one("sup1", "approve"), one("sup2", "reject"))

    results = sorted(_run(both))
    assert results[1] == "won"
    assert results[0].startswith("conflict:") and results[0] != "conflict:pending"
    row = _q("SELECT state, revision FROM quality_reviews WHERE id = $1", rid)[0]
    assert row["revision"] == 2
    outbox = _q("SELECT count(*) AS n FROM qa_publish_outbox")[0]["n"]
    assert outbox == (1 if row["state"] == "approved" else 0)


def test_a_relabel_makes_an_open_decision_stale(cams):
    from backend.services.quality import quality_review as qr

    aid, rid = _enrolled()

    async def relabel(s):
        await qr.bump_revision(s, aid, label="no_vest")
        await s.commit()

    _session(relabel)
    with pytest.raises(qr.Conflict) as exc:
        _decide(rid, revision=1)
    assert exc.value.review.state == "pending"
    assert exc.value.review.label == "no_vest"
    review, _ = _decide(rid, revision=2)
    assert review.state == "approved"


def test_approve_queues_the_unchanged_payload_and_keeps_the_frame(cams):
    from backend.services.quality import qa_sink

    aid, rid = _enrolled(sink=True)
    review, published = _decide(rid)
    assert published is True and review.state == "approved"
    ann = _q("SELECT expires_at, kept_reason FROM annotations WHERE id = $1", aid)[0]
    assert ann["expires_at"] is None
    assert ann["kept_reason"] == qa_sink.KEPT_REASON
    rows = _q("SELECT payload FROM qa_publish_outbox WHERE annotation_id = $1", aid)
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"])
    assert payload["id"] == str(aid)
    assert payload["status"] == "LABELLED"
    assert payload["topic"] == "vms_annotation"


def test_approve_with_no_destination_records_it_and_queues_nothing(cams):
    from backend.services.quality import quality_review as qr

    aid, rid = _enrolled()
    before = _q("SELECT expires_at FROM annotations WHERE id = $1", aid)[0]["expires_at"]
    review, published = _decide(rid)
    assert (review.state, published) == ("approved", False)
    assert _q("SELECT count(*) AS n FROM qa_publish_outbox")[0]["n"] == 0
    ann = _q("SELECT expires_at, kept_reason FROM annotations WHERE id = $1", aid)[0]
    assert ann["expires_at"] == before
    assert ann["kept_reason"] == qr.APPROVED_REASON


def test_reject_restores_the_ordinary_clock_from_capture(cams):
    from backend.config import settings

    captured = NOW - timedelta(hours=1)
    aid, rid = _enrolled(sink=True, captured_at=captured)
    review, published = _decide(rid, decision="reject")
    assert (review.state, published) == ("rejected", False)
    ann = _q("SELECT expires_at, kept_reason FROM annotations WHERE id = $1", aid)[0]
    assert ann["expires_at"] == captured + timedelta(minutes=settings.annotation_ttl_minutes)
    assert ann["kept_reason"] is None
    assert _q("SELECT count(*) AS n FROM qa_publish_outbox")[0]["n"] == 0


def test_reject_never_undoes_a_deliberate_keep(cams):
    aid, rid = _enrolled()
    _q("UPDATE annotations SET expires_at = NULL, kept_reason = 'evidence for case 12' "
       "WHERE id = $1", aid)
    _decide(rid, decision="reject")
    ann = _q("SELECT expires_at, kept_reason FROM annotations WHERE id = $1", aid)[0]
    assert ann["expires_at"] is None
    assert ann["kept_reason"] == "evidence for case 12"


def test_a_label_whose_frame_expired_cannot_be_approved(cams):
    from backend.services.quality import quality_review as qr

    aid, rid = _enrolled(sink=True)
    _q("UPDATE annotations SET expires_at = now() - interval '1 minute' WHERE id = $1", aid)
    with pytest.raises(qr.Unpublishable):
        _decide(rid)
    assert _q("SELECT state FROM quality_reviews WHERE id = $1", rid)[0]["state"] == "pending"
    review, _ = _decide(rid, decision="reject")
    assert review.state == "rejected"


# ── Enrolment ───────────────────────────────────────────────────────────────


def test_enrolment_commits_with_the_annotation_or_not_at_all(cams):
    from backend.services.quality import quality_review as qr

    async def go(s):
        row = _annotation()
        s.add(row)
        qr.enroll_annotation(s, row, await qr.get_config(s))
        await s.flush()
        await s.rollback()

    _session(go)
    assert _q("SELECT count(*) AS n FROM annotations")[0]["n"] == 0
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 0


def _ingest(events, *, review):
    from backend.models import Camera
    from backend.services.events import ai_events as ev
    from backend.services.event_delivery.envelope import CameraRef
    from sqlalchemy import select

    async def go(s):
        cameras = (await s.execute(select(Camera))).scalars().all()
        rows, rejected = ev.prepare([ev.EventIn(**e) for e in events],
                                    {c.slug: c for c in cameras}, now=NOW,
                                    default_retention_minutes=30 * 1440)
        assert not rejected, rejected
        refs = {c.id: CameraRef(c.id, c.slug, c.name or c.slug) for c in cameras}
        return (await ev.record(s, rows, cameras=refs, review=review)).counts

    return _session(go)


def _event(**over):
    e = {"id": str(uuid.uuid4()), "sensor_id": "gate-a1b2", "activity": "restricted_zone_entry",
         "zone": "region_1", "started_at": (NOW - timedelta(minutes=5)).isoformat(),
         "attributes": {"bbox": [0.1, 0.2, 0.3, 0.5]}}
    e.update(over)
    return e


def test_new_ai_events_are_enrolled_once_and_a_replay_is_not(cams):
    from backend.models import QualityReviewConfig

    cfg = QualityReviewConfig(id=1, review_annotations=False, review_ai_events=True,
                              ai_activities=[], review_window_minutes=10080)
    batch = [_event(), _event(activity="no_person_area")]
    assert _ingest(batch, review=cfg)["inserted"] == 2
    assert _ingest(batch, review=cfg)["duplicates"] == 2
    rows = _q("SELECT kind, label, camera_slug, state FROM quality_reviews ORDER BY label")
    assert [(r["kind"], r["label"], r["camera_slug"], r["state"]) for r in rows] == [
        ("ai_event", "no_person_area", "gate-a1b2", "pending"),
        ("ai_event", "restricted_zone_entry", "gate-a1b2", "pending")]


def test_the_activity_list_narrows_ai_event_enrolment(cams):
    from backend.models import QualityReviewConfig

    cfg = QualityReviewConfig(id=1, review_annotations=False, review_ai_events=True,
                              ai_activities=["no_person_area"], review_window_minutes=10080)
    _ingest([_event(), _event(activity="no_person_area")], review=cfg)
    assert [r["label"] for r in _q("SELECT label FROM quality_reviews")] == ["no_person_area"]


def test_no_review_config_enrols_nothing(cams):
    _ingest([_event()], review=None)
    assert _q("SELECT count(*) AS n FROM analytics_events")[0]["n"] == 1
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 0


def test_an_enrolled_ai_event_keeps_its_cameras_retention(cams):
    from backend.models import QualityReviewConfig

    cfg = QualityReviewConfig(id=1, review_annotations=False, review_ai_events=True,
                              ai_activities=[], review_window_minutes=10080)
    e = _event()
    _ingest([e], review=cfg)
    expires = _q("SELECT expires_at FROM analytics_events WHERE id = $1", uuid.UUID(e["id"]))[0]
    assert expires["expires_at"] == datetime.fromisoformat(e["started_at"]) + timedelta(days=30)


# ── The review dies with what it reviews ────────────────────────────────────


def test_a_deleted_annotation_takes_its_review(cams):
    aid, rid = _enrolled()
    _q("DELETE FROM annotations WHERE id = $1", aid)
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 0


def test_the_event_purge_takes_pending_reviews_and_says_how_many(cams, monkeypatch_module):
    from backend.models import QualityReviewConfig
    from backend.services.events import ai_events

    cfg = QualityReviewConfig(id=1, review_annotations=False, review_ai_events=True,
                              ai_activities=[], review_window_minutes=10080)
    _ingest([_event(), _event()], review=cfg)
    _q("UPDATE analytics_events SET expires_at = now() - interval '1 minute'")
    monkeypatch_module.recorded.clear()

    async def purge(s):
        return await ai_events.purge_expired(s)

    assert _session(purge) == 2
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 0
    assert monkeypatch_module.recorded == [{
        "action": "quality_review.expired", "actor_type": "service", "actor": "retention",
        "detail": {"kind": "ai_event", "count": 2}}]


# ── The queue ───────────────────────────────────────────────────────────────


def test_the_queue_filters_and_counts_by_state(cams):
    from backend.models import QualityReviewConfig
    from backend.services.quality import quality_review as qr

    _, decided = _enrolled()
    _enrolled()
    _decide(decided, decision="reject")
    cfg = QualityReviewConfig(id=1, review_annotations=False, review_ai_events=True,
                              ai_activities=[], review_window_minutes=10080)
    _ingest([_event()], review=cfg)

    async def listing(s, **kw):
        base = dict(state=None, kind=None, camera=None, label=None, limit=50, offset=0)
        base.update(kw)
        return await qr.list_reviews(s, **base)

    pending = _session(lambda s: listing(s, state="pending"))
    assert pending["total"] == 2
    assert pending["counts"] == {"pending": 2, "approved": 0, "rejected": 1}
    labels = _session(lambda s: listing(s, kind="annotation"))
    assert labels["total"] == 2
    assert labels["counts"] == {"pending": 1, "approved": 0, "rejected": 1}
    event_item = _session(lambda s: listing(s, kind="ai_event"))["items"][0]
    assert event_item["box"] == pytest.approx({"x": 0.1, "y": 0.2, "width": 0.2, "height": 0.3})
    assert event_item["publish"]["state"] == "none"
    assert event_item["event"]["zone"] == "Zone 1"


# ── The volume guard (085) ──────────────────────────────────────────────────


def _guard(**over):
    from backend.models import QualityReviewConfig

    values = dict(id=1, review_annotations=False, review_ai_events=True, ai_activities=[],
                  review_window_minutes=10080, ai_dedupe_minutes=10, ai_hourly_cap=100,
                  evidence_max_mb=2048)
    values.update(over)
    return QualityReviewConfig(**values)


def _skips():
    return {(r["activity"], r["reason"]): r["count"] for r in _q(
        "SELECT activity, reason, count FROM quality_review_skips")}


def test_one_object_is_queued_once_within_the_window(cams):
    """A track that fires every few seconds is one thing to look at."""
    t = NOW - timedelta(minutes=20)
    batch = [_event(track_id=7, started_at=(t + timedelta(minutes=m)).isoformat())
             for m in (0, 1, 2)]
    _ingest(batch, review=_guard())
    assert _q("SELECT count(*) AS n FROM analytics_events")[0]["n"] == 3   # all stored
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 1
    assert _skips() == {("restricted_zone_entry", "repeat"): 2}


def test_the_same_object_outside_the_window_is_new_work(cams):
    t = NOW - timedelta(minutes=40)
    _ingest([_event(track_id=7, started_at=t.isoformat()),
             _event(track_id=7, started_at=(t + timedelta(minutes=11)).isoformat())],
            review=_guard())
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 2


def test_the_dedupe_key_wins_over_the_track_and_no_identity_never_folds(cams):
    _ingest([_event(track_id=1, dedupe_key="door-3"), _event(track_id=2, dedupe_key="door-3"),
             _event(), _event()], review=_guard())
    keys = sorted((r["group_key"] or "-") for r in _q("SELECT group_key FROM quality_reviews"))
    assert keys == ["-", "-", "door-3"]


def test_folding_can_be_switched_off(cams):
    _ingest([_event(track_id=7), _event(track_id=7)], review=_guard(ai_dedupe_minutes=0))
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 2


def test_the_hourly_cap_is_per_activity_and_counts_the_rest(cams):
    _ingest([_event() for _ in range(5)] + [_event(activity="no_person_area")],
            review=_guard(ai_hourly_cap=3))
    by_label = {r["label"]: r["n"] for r in _q(
        "SELECT label, count(*) AS n FROM quality_reviews GROUP BY label")}
    assert by_label == {"restricted_zone_entry": 3, "no_person_area": 1}
    assert _skips() == {("restricted_zone_entry", "over_cap"): 2}
    # A later batch in the same hour adds to the same counter row.
    _ingest([_event()], review=_guard(ai_hourly_cap=3))
    assert _skips() == {("restricted_zone_entry", "over_cap"): 3}


def test_the_queue_reports_what_was_not_queued(cams):
    from backend.services.quality import quality_review as qr

    _ingest([_event() for _ in range(3)], review=_guard(ai_hourly_cap=1))

    async def listing(s):
        return await qr.list_reviews(s, state=None, kind=None, camera=None, label=None,
                                     limit=50, offset=0)

    out = _session(listing)
    assert out["skipped"] == {"hours": 24, "repeat": 0, "over_cap": 2}
    assert out["facets"] == {"cameras": ["gate-a1b2"], "labels": ["restricted_zone_entry"]}


# ── The evidence frame (085) ────────────────────────────────────────────────


def _snapshots(monkeypatch, answers):
    """Make the NVR answer from `answers`, a list of (blob, reason), in order."""
    from backend.services import nvr_client

    calls = []

    async def fake(slug, at_iso, quality=85):
        calls.append((slug, at_iso))
        return answers.pop(0) if answers else (None, "gap")

    monkeypatch.setattr(nvr_client, "fetch_snapshot", fake)
    return calls


def _capture(now):
    from backend.services.quality import quality_review as qr

    async def go(s):
        return await qr.capture_due(s, now=now)

    return _session(go)


def _evidence():
    return _q("SELECT attempts, next_attempt_at, reason, bytes IS NOT NULL AS stored, "
              "object_key, jpeg IS NOT NULL AS inline FROM quality_review_evidence")


def test_an_enrolled_event_waits_for_its_recording_then_keeps_the_frame(cams, monkeypatch):
    calls = _snapshots(monkeypatch, [(b"\xff\xd8jpeg", "ok")])
    _ingest([_event()], review=_guard())
    ev = _evidence()
    assert len(ev) == 1 and ev[0]["attempts"] == 0 and not ev[0]["stored"]
    # Not due before the first delay: the recording may not exist yet.
    assert _capture(datetime.now(timezone.utc)) == {"stored": 0, "retry": 0, "gave_up": 0}
    assert _capture(datetime.now(timezone.utc) + timedelta(seconds=31))["stored"] == 1
    ev = _evidence()[0]
    assert ev["stored"] and ev["next_attempt_at"] is None
    assert calls == [("gate-a1b2", calls[0][1])]


def test_a_missed_frame_is_retried_then_given_up_with_the_reason(cams, monkeypatch):
    from backend.services.quality import quality_review as qr

    _snapshots(monkeypatch, [])                 # every answer: a gap
    _ingest([_event()], review=_guard())
    when = datetime.now(timezone.utc)
    for n in range(len(qr.CAPTURE_SCHEDULE)):
        when += timedelta(hours=1)
        _capture(when)
    ev = _evidence()[0]
    assert ev["attempts"] == len(qr.CAPTURE_SCHEDULE)
    assert ev["next_attempt_at"] is None and ev["reason"] == "gap" and not ev["stored"]


def test_the_stored_frame_is_served_without_asking_the_recording(cams, monkeypatch):
    from backend.services.quality import quality_review as qr

    _snapshots(monkeypatch, [(b"kept", "ok")])
    _ingest([_event()], review=_guard())
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    calls = _snapshots(monkeypatch, [(b"from-the-recording", "ok")])
    rid = _q("SELECT id FROM quality_reviews")[0]["id"]

    async def look(s):
        return await qr.evidence(s, rid)

    assert _session(look) == (b"kept", "ok")
    assert calls == []


def test_a_frame_fetched_on_first_look_is_kept(cams, monkeypatch):
    from backend.services.quality import quality_review as qr

    _ingest([_event()], review=_guard())
    _snapshots(monkeypatch, [(b"seen", "ok")])
    rid = _q("SELECT id FROM quality_reviews")[0]["id"]

    async def look(s):
        return await qr.evidence(s, rid)

    assert _session(look) == (b"seen", "ok")
    ev = _evidence()[0]
    assert ev["stored"] and ev["next_attempt_at"] is None


def test_the_frame_goes_with_its_event(cams, monkeypatch):
    _snapshots(monkeypatch, [(b"kept", "ok")])
    _ingest([_event()], review=_guard())
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    _q("DELETE FROM analytics_events")
    assert _q("SELECT count(*) AS n FROM quality_review_evidence")[0]["n"] == 0


# ── The object store, the size limit, erasure (086) ─────────────────────────


@pytest.fixture
def bucket(monkeypatch):
    """An in-memory object store standing in for MinIO: what was put, by key."""
    from backend.services import object_store

    store: dict[str, bytes] = {}

    def put(key, data, content_type="image/jpeg"):
        store[key] = bytes(data)
        return key

    def delete_many(keys):
        return sum(1 for k in list(keys) if store.pop(k, None) is not None)

    monkeypatch.setattr(object_store, "is_configured", lambda: True)
    monkeypatch.setattr(object_store, "put", put)
    monkeypatch.setattr(object_store, "get", lambda key: store.get(key))
    monkeypatch.setattr(object_store, "delete_many", delete_many)
    monkeypatch.setattr(object_store, "list_keys",
                        lambda prefix, limit=1000: sorted(k for k in store if k.startswith(prefix))[:limit])
    return store


def _review_ids():
    return [r["id"] for r in _q("SELECT id FROM quality_reviews ORDER BY occurred_at")]


def _look(rid):
    from backend.services.quality import quality_review as qr

    async def go(s):
        return await qr.evidence(s, rid)

    return _session(go)


def test_a_kept_frame_lives_in_the_object_store_not_the_row(cams, monkeypatch, bucket):
    _snapshots(monkeypatch, [(b"\xff\xd8frame", "ok")])
    _ingest([_event()], review=_guard())
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    rid = _review_ids()[0]
    ev = _evidence()[0]
    assert ev["stored"] and not ev["inline"]
    assert ev["object_key"] == f"quality/gate-a1b2/{rid}.jpg"
    assert bucket == {ev["object_key"]: b"\xff\xd8frame"}
    assert _q("SELECT bytes FROM quality_review_evidence")[0]["bytes"] == len(b"\xff\xd8frame")
    calls = _snapshots(monkeypatch, [])
    assert _look(rid) == (b"\xff\xd8frame", "ok") and calls == []


def test_the_object_store_refusing_a_frame_is_a_retry_not_a_loss(cams, monkeypatch, bucket):
    from backend.services import object_store

    def refuse(*a, **kw):
        raise object_store.ObjectStoreError("bucket unavailable")

    monkeypatch.setattr(object_store, "put", refuse)
    _snapshots(monkeypatch, [(b"frame", "ok")])
    _ingest([_event()], review=_guard())
    assert _capture(datetime.now(timezone.utc) + timedelta(minutes=1))["retry"] == 1
    ev = _evidence()[0]
    assert not ev["stored"] and ev["reason"] == "store" and ev["next_attempt_at"] is not None


def test_past_the_limit_decided_frames_go_first_and_each_says_why(cams, monkeypatch, bucket):
    from backend.services.quality import quality_review as qr

    t = NOW - timedelta(minutes=30)
    _snapshots(monkeypatch, [(b"x" * 600_000, "ok") for _ in range(3)])
    _ingest([_event(started_at=(t + timedelta(minutes=m)).isoformat()) for m in (0, 1, 2)],
            review=_guard(ai_dedupe_minutes=0))
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    oldest, middle, newest = _review_ids()
    # The NEWEST is decided: it still goes before the two that are waiting.
    _q("UPDATE quality_reviews SET state = 'rejected' WHERE id = $1", newest)
    # 1 MiB, below what the API accepts, so three 600 kB frames are over it.
    _q("INSERT INTO quality_review_config (id, evidence_max_mb) VALUES (1, 1)")

    async def limit(s):
        return await qr.enforce_limit(s)

    assert _session(limit) == 2
    kept = {r["review_id"]: r for r in _q(
        "SELECT review_id, bytes, reason FROM quality_review_evidence")}
    assert kept[newest]["reason"] == "limit" and kept[newest]["bytes"] is None
    assert kept[oldest]["reason"] == "limit" and kept[oldest]["bytes"] is None
    assert kept[middle]["bytes"] == 600_000
    assert list(bucket) == [f"quality/gate-a1b2/{middle}.jpg"]
    # A removed frame says why, rather than "no recording".
    _snapshots(monkeypatch, [])
    assert _look(oldest) == (None, "limit")


def test_erasure_deletes_kept_frames_in_the_window_and_stops_capture(cams, monkeypatch, bucket):
    from backend.services.quality import quality_review as qr

    inside = NOW - timedelta(minutes=50)
    outside = NOW - timedelta(minutes=10)
    _snapshots(monkeypatch, [(b"inside", "ok"), (b"outside", "ok")])
    _ingest([_event(started_at=inside.isoformat()), _event(started_at=outside.isoformat())],
            review=_guard(ai_dedupe_minutes=0))
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    # One more inside the window, not captured yet.
    _ingest([_event(started_at=(inside + timedelta(minutes=1)).isoformat())],
            review=_guard(ai_dedupe_minutes=0))
    erased, pending, kept = _review_ids()

    async def erase(s):
        # By camera id, the way the erasure request names it.
        return await qr.erase_range(s, str(cams["gate-a1b2"]), inside - timedelta(minutes=5),
                                    inside + timedelta(minutes=5))

    assert _session(erase) == 1                   # frames deleted; the pending one had none
    assert list(bucket) == [f"quality/gate-a1b2/{kept}.jpg"]
    rows = {r["review_id"]: r for r in _q(
        "SELECT review_id, reason, next_attempt_at, bytes FROM quality_review_evidence")}
    for rid in (erased, pending):
        assert rows[rid]["reason"] == "erased" and rows[rid]["next_attempt_at"] is None
    # The reviews stay (they hold no picture), and neither a look nor the
    # capture loop brings a frame back.
    assert len(_review_ids()) == 3
    calls = _snapshots(monkeypatch, [(b"recording", "ok")])
    assert _look(erased) == (None, "erased")
    assert _capture(datetime.now(timezone.utc) + timedelta(hours=2))["stored"] == 0
    assert calls == []


def test_erasure_the_store_did_not_carry_out_is_a_failure_and_a_retry_finishes_it(
        cams, monkeypatch, bucket):
    """`delete_many` logs a refused key and returns normally, so an erasure
    that believed it would report frames deleted that are still in the
    bucket. It must say failed, and a retry must delete them."""
    from backend.services import object_store
    from backend.services.quality import quality_review as qr

    at = NOW - timedelta(minutes=50)
    _snapshots(monkeypatch, [(b"inside", "ok")])
    _ingest([_event(started_at=at.isoformat())], review=_guard(ai_dedupe_minutes=0))
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    (rid,) = _review_ids()
    key = f"quality/gate-a1b2/{rid}.jpg"
    assert key in bucket

    async def erase(s):
        return await qr.erase_range(s, str(cams["gate-a1b2"]), at - timedelta(minutes=5),
                                    at + timedelta(minutes=5))

    monkeypatch.setattr(object_store, "delete_many", lambda keys: 0)   # refused, quietly
    assert _session(erase) is None
    assert key in bucket
    # The page already says why there is no frame; the record says failed.
    assert _look(rid) == (None, "erased")

    monkeypatch.setattr(object_store, "delete_many",
                        lambda keys: sum(1 for k in list(keys) if bucket.pop(k, None) is not None))
    assert _session(erase) == 0                   # no frame left to count, and none in the store
    assert key not in bucket


def test_erasure_of_an_unknown_camera_is_nothing_not_a_failure(cams, bucket):
    from backend.services.quality import quality_review as qr

    async def erase(s):
        return await qr.erase_range(s, "no-such-camera", NOW - timedelta(hours=1), NOW)

    assert _session(erase) == 0


def test_event_retention_deletes_the_objects_before_the_rows(cams, monkeypatch, bucket):
    from backend.services.events import ai_events

    _snapshots(monkeypatch, [(b"kept", "ok")])
    _ingest([_event()], review=_guard())
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    assert len(bucket) == 1
    _q("UPDATE analytics_events SET expires_at = now() - interval '1 minute'")

    async def purge(s):
        return await ai_events.purge_expired(s)

    assert _session(purge) == 1
    assert bucket == {}


def test_the_orphan_sweep_removes_unowned_objects_and_spares_a_capture_in_flight(cams, monkeypatch, bucket):
    from backend.services.quality import quality_review as qr

    _snapshots(monkeypatch, [(b"kept", "ok")])
    _ingest([_event()], review=_guard(ai_dedupe_minutes=0))
    _capture(datetime.now(timezone.utc) + timedelta(minutes=1))
    gone = _review_ids()[0]
    # A cascade the code did not see: the event deleted straight in SQL.
    _q("DELETE FROM analytics_events")
    # And a frame being stored right now: object written, row not yet.
    _ingest([_event()], review=_guard(ai_dedupe_minutes=0))
    in_flight = _review_ids()[0]
    bucket[f"quality/gate-a1b2/{in_flight}.jpg"] = b"in-flight"

    async def sweep(s):
        return await qr.sweep_orphans(s)

    assert _session(sweep) == 1
    assert list(bucket) == [f"quality/gate-a1b2/{in_flight}.jpg"]
    assert f"quality/gate-a1b2/{gone}.jpg" not in bucket


def test_deleting_a_camera_removes_its_frames_from_the_store(cams, bucket):
    from backend.services.quality import quality_review as qr

    bucket["quality/gate-a1b2/a.jpg"] = b"1"
    bucket["quality/yard-x/b.jpg"] = b"2"
    asyncio.run(qr.purge_camera("gate-a1b2"))
    assert list(bucket) == ["quality/yard-x/b.jpg"]


def test_two_ingests_at_once_never_queue_past_the_cap(cams):
    """The advisory lock: without it both batches read "0 queued" and enrol
    three each. With it the second waits for the first and sees its three."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.models import Camera
    from backend.services.events import ai_events as ev
    from backend.services.event_delivery.envelope import CameraRef

    config = _guard(ai_hourly_cap=3, ai_dedupe_minutes=0)

    async def both(engine):
        async def one():
            async with AsyncSession(engine, expire_on_commit=False) as s:
                cameras = (await s.execute(select(Camera))).scalars().all()
                rows, rejected = ev.prepare([ev.EventIn(**_event()) for _ in range(5)],
                                            {c.slug: c for c in cameras}, now=NOW,
                                            default_retention_minutes=30 * 1440)
                assert not rejected
                refs = {c.id: CameraRef(c.id, c.slug, c.name or c.slug) for c in cameras}
                await ev.record(s, rows, cameras=refs, review=config)
        await asyncio.gather(one(), one())

    _run(both)
    assert _q("SELECT count(*) AS n FROM analytics_events")[0]["n"] == 10
    assert _q("SELECT count(*) AS n FROM quality_reviews")[0]["n"] == 3
    assert _skips() == {("restricted_zone_entry", "over_cap"): 7}


# ── Bulk reject and export ──────────────────────────────────────────────────


def test_bulk_reject_reports_a_stale_item_instead_of_overwriting_it(cams):
    from backend.services.quality import quality_review as qr

    _, fresh = _enrolled()
    _, stale = _enrolled()
    _decide(stale, decision="approve")          # someone else got there first

    async def bulk(s):
        return await qr.bulk_reject(s, [(fresh, 1), (stale, 1), (uuid.uuid4(), 1)],
                                    reason="glare", actor="sup1")

    out = _session(bulk)
    assert [r["id"] for r in out["rejected"]] == [fresh]
    assert out["conflicts"] == [str(stale)] and len(out["missing"]) == 1
    states = {r["id"]: r["state"] for r in _q("SELECT id, state FROM quality_reviews")}
    assert states == {fresh: "rejected", stale: "approved"}


def test_the_export_follows_the_filters_and_neutralises_formulas(cams):
    from backend.services.quality import quality_review as qr

    _, rid = _enrolled()
    _enrolled(class_key="no_vest")
    from backend.services.quality import quality_review as _qr

    async def reject(s):
        return await _qr.decide(s, rid, decision="reject", revision=1,
                                reason="=HYPERLINK(\"x\")", actor="sup1")

    _session(reject)

    async def rows(s, **kw):
        base = dict(state=None, kind=None, camera=None, label=None, since=None, until=None)
        base.update(kw)
        return [r async for r in qr.export_rows(s, **base)]

    everything = _session(rows)
    assert len(everything) == 2
    rejected = _session(lambda s: rows(s, state="rejected"))
    assert len(rejected) == 1
    row = dict(zip(qr.EXPORT_COLUMNS, rejected[0]))
    assert row["reason"] == "'=HYPERLINK(\"x\")" and row["decided_by"] == "sup1"
    assert _session(lambda s: rows(s, since=NOW + timedelta(days=1))) == []


def test_the_activity_list_is_what_cameras_configure_not_the_catalog(cams):
    """A DeepStream activity is configured on a camera but is not in the CPU
    engine's catalog; it must be offered. A catalog type no camera uses must
    not be. Presets count, a camera still in discovery does not."""
    from backend.services.quality import quality_review as qr

    cam_id = cams["gate-a1b2"]
    _q("INSERT INTO ptz_presets (id, camera_id, token, name, analytics_config) "
       "VALUES (gen_random_uuid(), $1, 'p1', 'Gate view', $2::jsonb)", cam_id,
       json.dumps({"regions": {}, "activities": [{"type": "unauthorised_access", "regions": []}]}))
    second = _q("INSERT INTO cameras (slug, name, rtsp_url, stage, analytics_config) "
                "VALUES ('yard-9z9z', 'Yard', 'rtsp://10.0.0.2/yard', 'registered', $1::jsonb) RETURNING id",
                json.dumps({"activities": [{"type": "restricted_zone_entry"}, {"type": ""}]}))[0]["id"]
    staged = _q("INSERT INTO cameras (slug, name, rtsp_url, stage, analytics_config) "
                "VALUES ('staged-0000', 'Staged', 'rtsp://10.0.0.3/s', 'discovered', $1::jsonb) RETURNING id",
                json.dumps({"activities": [{"type": "only_on_a_staged_row"}]}))[0]["id"]
    try:
        async def go(s):
            return await qr.configured_activities(s)
        got = {a["key"]: a for a in _session(go)}
        assert set(got) == {"restricted_zone_entry", "no_person_area", "unauthorised_access"}
        assert got["restricted_zone_entry"]["cameras"] == 2
        assert got["unauthorised_access"] == {"key": "unauthorised_access", "label": None, "cameras": 1}
        assert got["restricted_zone_entry"]["label"]          # the catalog's label, where it has one
        catalog = {r["key"] for r in _q("SELECT key FROM analytics_activity_types")}
        assert "stray_parking" in catalog and "stray_parking" not in got
    finally:
        _q("DELETE FROM ptz_presets WHERE camera_id = $1", cam_id)
        _q("DELETE FROM cameras WHERE id = ANY($1::uuid[])", [second, staged])


# ── Decision outputs (087) ──────────────────────────────────────────────────


def _destination(kind="webhook", name=None, config=None, enabled=True):
    cfg = config or ({"url": "https://hooks.example.test/qa", "auth": "none", "ca_pem": None,
                      "timeout_s": 15} if kind == "webhook" else
                     {"bootstrap": "kafka.example.test:9092", "topic": "qa", "security": "plaintext",
                      "sasl_mechanism": "PLAIN", "username": None, "ca_pem": None} if kind == "kafka" else
                     {"url": "https://ls.example.test", "default_project": None,
                      "projects": {"no_helmet": 7}, "timeout_s": 20})
    return _q("INSERT INTO event_destinations (id, name, kind, config, enabled, media, allow_insecure, "
              "rate_per_min) VALUES (gen_random_uuid(), $1, $2, $3::jsonb, $4, false, false, 60) "
              "RETURNING id", name or f"{kind}-{uuid.uuid4().hex[:6]}", kind, json.dumps(cfg),
              enabled)[0]["id"]


def _outputs(on_approve=(), on_reject=None):
    _q("INSERT INTO quality_review_config (id, review_annotations, review_ai_events, on_approve, on_reject) "
       "VALUES (1, true, true, $1::jsonb, $2::jsonb) ON CONFLICT (id) DO UPDATE "
       "SET on_approve = EXCLUDED.on_approve, on_reject = EXCLUDED.on_reject",
       json.dumps(list(on_approve)), json.dumps(on_reject or {}))


def _messages():
    return [dict(r) | {"envelope": json.loads(r["envelope"]), "routes": json.loads(r["routes"])}
            for r in _q("SELECT seq, type, subject_id, message_id, envelope, routes, occurred_at "
                        "FROM event_outbox WHERE type LIKE 'quality.%' ORDER BY seq")]


def test_approving_writes_one_message_for_every_approved_destination(cams):
    hook, kafka = _destination("webhook", "Plant hook"), _destination("kafka", "Plant Kafka")
    only_ai = _destination("webhook", "AI only")
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["annotation", "ai_event"]},
              {"destination_id": str(kafka), "format": "qa_event_updated", "kinds": ["annotation"]},
              {"destination_id": str(only_ai), "format": "vms", "kinds": ["ai_event"]}])
    aid, rid = _enrolled()
    review, _ = _decide(rid, actor="sup1")
    msgs = _messages()
    assert len(msgs) == 1
    m = msgs[0]
    assert (m["type"], m["subject_id"]) == ("quality.approved", str(rid))
    # Every destination that takes manual labels, with its format; none other.
    assert {(r["destination"]["name"], r["destination"]["quality_format"]) for r in m["routes"]} == {
        ("Plant hook", "vms"), ("Plant Kafka", "qa_event_updated")}
    # Secrets travel encrypted in the snapshot, as Event integrations does.
    assert all("secret_enc" in r["destination"] for r in m["routes"])
    d = m["envelope"]["data"]
    assert (d["decision"], d["decided_by"], d["review_id"]) == ("approved", "sup1", str(rid))
    # The API's form of a label id (32 hex), so a receiver can look it up.
    assert d["item"]["annotation_id"] == uuid.UUID(str(aid)).hex and d["item"]["label"] == "no_helmet"
    assert d["item"]["box_percent"] == [round(10 / 1920 * 100, 4), round(20 / 1080 * 100, 4),
                                       round(30 / 1920 * 100, 4), round(40 / 1080 * 100, 4)]
    assert "frame" not in d                      # read when sent, never stored in the outbox
    # The message's time is the decision's, so a week-old label is not "expired" on arrival.
    assert m["occurred_at"] == review.decided_at


def test_a_race_writes_one_set_of_messages(cams):
    from backend.services.quality import quality_review as qr
    from sqlalchemy.ext.asyncio import AsyncSession

    hook = _destination("webhook")
    ls = _destination("labelstudio")
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["annotation"]}],
             {"enabled": True, "destination_id": str(ls), "kinds": ["annotation"]})
    _, rid = _enrolled()

    async def both(engine):
        async def one(actor, decision):
            async with AsyncSession(engine, expire_on_commit=False) as s:
                try:
                    await qr.decide(s, rid, decision=decision, revision=1, reason=None, actor=actor)
                except qr.Conflict:
                    pass
        await asyncio.gather(one("sup1", "approve"), one("sup2", "reject"), one("sup3", "approve"))

    _run(both)
    state = _q("SELECT state FROM quality_reviews WHERE id = $1", rid)[0]["state"]
    msgs = _messages()
    assert len(msgs) == 1
    assert msgs[0]["type"] == f"quality.{state}"


def test_rejecting_uploads_to_the_labels_project_or_the_default(cams):
    ls = _destination("labelstudio", config={"url": "https://ls.example.test", "default_project": 3,
                                              "projects": {"no_helmet": 7}, "timeout_s": 20})
    _outputs(on_reject={"enabled": True, "destination_id": str(ls), "kinds": ["annotation", "ai_event"]})
    _, mapped = _enrolled()
    _, fallback = _enrolled(class_key="no_vest")
    _decide(mapped, decision="reject")
    _decide(fallback, decision="reject")
    got = {m["subject_id"]: (m["type"], [r["destination"]["project"] for r in m["routes"]])
           for m in _messages()}
    assert got == {str(mapped): ("quality.rejected", [7]), str(fallback): ("quality.rejected", [3])}


def test_a_label_with_no_project_is_not_uploaded_and_the_item_says_so(cams):
    from backend.services.quality import quality_outputs

    ls = _destination("labelstudio")             # no_helmet → 7, no default
    _outputs(on_reject={"enabled": True, "destination_id": str(ls), "kinds": ["annotation"]})
    _, rid = _enrolled(class_key="no_vest")
    review, _ = _decide(rid, decision="reject")
    assert review.state == "rejected"            # the decision stands
    assert _messages() == []
    assert _q("SELECT output_note FROM quality_reviews WHERE id = $1", rid)[0]["output_note"] == \
        quality_outputs.NO_PROJECT


def test_rejections_send_nothing_when_off_or_for_a_kind_not_chosen(cams):
    ls = _destination("labelstudio")
    _outputs(on_reject={"enabled": False, "destination_id": str(ls), "kinds": ["annotation"]})
    _, off = _enrolled()
    _decide(off, decision="reject")
    _outputs(on_reject={"enabled": True, "destination_id": str(ls), "kinds": ["ai_event"]})
    _, other_kind = _enrolled()
    _decide(other_kind, decision="reject")
    _outputs()                                   # nothing configured
    _, nothing = _enrolled()
    _decide(nothing)
    assert _messages() == []


def test_an_ai_event_decision_carries_the_detectors_box(cams):
    hook = _destination("webhook")
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["ai_event"]}])
    _ingest([_event()], review=_guard(ai_dedupe_minutes=0))
    rid = _q("SELECT id FROM quality_reviews")[0]["id"]
    _decide(rid)
    item = _messages()[0]["envelope"]["data"]["item"]
    assert item["kind"] == "ai_event" and item["source"] == "detector"
    assert item["box_percent"] == [10.0, 20.0, 20.0, 30.0]
    assert item["zone"] == "Zone 1"            # stored by name, as ingest resolves it


def test_the_item_shows_each_destinations_state_and_a_removed_one_as_not_sent(cams):
    from backend.services.quality import quality_review as qr
    from backend.services.event_delivery import routing

    hook, gone = _destination("webhook", "Plant hook"), _destination("webhook", "Old hook")
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["annotation"]},
              {"destination_id": str(gone), "format": "vms", "kinds": ["annotation"]}])
    _, rid = _enrolled()
    _decide(rid)

    async def item(s):
        return await qr.get_one(s, rid)

    queued = _session(item)["outputs"]
    assert sorted((o["destination"], o["state"]) for o in queued) == [
        ("Old hook", "pending"), ("Plant hook", "pending")]
    # Removed after the decision was queued: its message must fail visibly.
    _q("DELETE FROM event_destinations WHERE id = $1", gone)

    async def route(s):
        return await routing.route_once(s, now=datetime.now(timezone.utc))

    _session(route)
    lines = {o["destination"]: o for o in _session(item)["outputs"]}
    assert lines["Plant hook"]["state"] == "pending" and lines["Plant hook"]["text"] == "Queued"
    assert lines["Old hook"]["state"] == "failed"
    assert "off or removed" in lines["Old hook"]["last_error"]
    # A decision message is not part of the site's pull feed.
    assert _q("SELECT feed_seq FROM event_outbox")[0]["feed_seq"] is None


def test_erasure_cancels_decision_messages_that_have_not_gone(cams):
    from backend.services.quality import quality_outputs
    from backend.services.event_delivery import routing

    hook = _destination("webhook")
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["annotation"]}])
    inside, outside = NOW - timedelta(hours=3), NOW - timedelta(minutes=20)
    _, routed = _enrolled(captured_at=inside)
    _, unrouted = _enrolled(captured_at=inside + timedelta(minutes=1))
    _, kept = _enrolled(captured_at=outside)
    _decide(routed)

    async def route(s):
        return await routing.route_once(s, now=datetime.now(timezone.utc))

    _session(route)
    _decide(unrouted)
    _decide(kept)

    async def erase(s):
        return await quality_outputs.cancel_range(s, str(cams["gate-a1b2"]), inside - timedelta(minutes=5),
                                                  inside + timedelta(minutes=5))

    assert _session(erase) == 2
    _session(route)                              # a cancelled row routes to nobody
    states = {r["subject_id"]: r["state"] for r in _q(
        "SELECT o.subject_id, d.state FROM event_outbox o JOIN event_deliveries d ON d.outbox_seq = o.seq")}
    assert states == {str(routed): "suppressed", str(kept): "pending"}

    async def item(s, rid):
        from backend.services.quality import quality_review as qr
        return (await qr.get_one(s, rid))["outputs"]

    for rid in (routed, unrouted):
        [line] = _session(lambda s, rid=rid: item(s, rid))
        assert line["state"] == "suppressed" and "erased" in line["last_error"]
    # By slug too, and an unknown camera is nothing, not a failure.
    async def by_slug(s):
        return await quality_outputs.cancel_range(s, "nobody-0000", inside, outside)
    assert _session(by_slug) == 0


def test_the_sender_delivers_a_decision_with_the_labels_own_frame(cams, monkeypatch):
    """Decision → router → sender, with only the network replaced: the webhook
    gets the VMS-format body with the still the label was drawn on, keyed by
    the message id it can deduplicate on, and the item then reads "Sent"."""
    import backend.db
    from backend.services import nvr_client
    from backend.services.quality import quality_review as qr
    from backend.services.event_delivery import routing, sender
    from backend.services.event_delivery.adapters import common
    from sqlalchemy.ext.asyncio import async_sessionmaker

    hook = _destination("webhook", "Plant hook")
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["annotation"]}])
    aid, rid = _enrolled()
    _decide(rid, actor="sup1")
    still = b"\xff\xd8 the drawn-on still \xff\xd9"
    asked = []

    async def fetch(annotation_hex):
        asked.append(annotation_hex)
        return still

    monkeypatch.setattr(nvr_client, "fetch_annotation_image", fetch)
    seen = []

    async def adapter(dest, env, frame):
        seen.append((dest.name, env["message_id"], json.loads(common.body_bytes(env))))
        return "ok"

    monkeypatch.setitem(sender.ADAPTERS, "webhook", adapter)

    async def go(engine):
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(sender, "AsyncSessionLocal", factory)
        monkeypatch.setattr(backend.db, "AsyncSessionLocal", factory)
        async with factory() as s:
            await routing.route_once(s, now=datetime.now(timezone.utc))
        await sender.send_once()
        await sender.send_once()                 # nothing left: sent once
        async with factory() as s:
            return (await qr.get_one(s, rid))["outputs"]

    outputs = _run(go)
    assert asked == [aid.hex]
    [(name, message_id, body)] = seen
    assert name == "Plant hook"
    assert message_id == str(_q("SELECT message_id FROM event_outbox WHERE subject_id = $1", str(rid))[0]["message_id"])
    assert body["type"] == "quality.approved" and body["data"]["decided_by"] == "sup1"
    assert body["data"]["frame"]["state"] == "attached"
    assert base64.b64decode(body["data"]["frame"]["base64"]) == still
    assert not any(k.startswith("_") for k in body)
    assert [(o["destination"], o["state"], o["text"]) for o in outputs] == [("Plant hook", "sent", "Sent")]


def test_a_rejected_labels_still_outlives_a_label_studio_outage(cams, monkeypatch):
    """Rejecting puts a label back on the clock from capture, so one rejected
    three days after it was drawn is already past its 48-hour expiry. The
    upload failed once (Label Studio down), the hourly sweep ran, and the
    retry found no still: the false positive was lost and the item vanished.
    The decision now holds the still for as long as its messages can go."""
    import backend.db
    from backend.services import nvr_client
    from backend.services.quality import quality_review as qr
    from backend.services.annotations import annotation_store
    from backend.services.annotation_delivery import DeliveryError
    from backend.services.event_delivery import routing, sender
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    ls = _destination("labelstudio", "Plant LS")
    _outputs(on_reject={"enabled": True, "destination_id": str(ls), "kinds": ["annotation"]})
    aid, rid = _enrolled(captured_at=NOW - timedelta(days=3))
    _decide(rid, decision="reject")
    still = b"\xff\xd8 the drawn-on still \xff\xd9"
    deleted = []

    async def fetch(annotation_hex):
        return None if annotation_hex in deleted else still

    async def delete(annotation_hex):
        deleted.append(annotation_hex)
        return True

    monkeypatch.setattr(nvr_client, "fetch_annotation_image", fetch)
    monkeypatch.setattr(nvr_client, "delete_annotation", delete)
    attempts = []

    async def adapter(dest, env, frame):
        attempts.append(frame)
        if len(attempts) == 1:
            raise DeliveryError("Label Studio returned HTTP 503")
        return "task 41"

    monkeypatch.setitem(sender.ADAPTERS, "labelstudio", adapter)

    async def go(engine):
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(sender, "AsyncSessionLocal", factory)
        monkeypatch.setattr(backend.db, "AsyncSessionLocal", factory)
        async with factory() as s:
            await routing.route_once(s, now=datetime.now(timezone.utc))
        await sender.send_once()                 # Label Studio is down
        async with factory() as s:
            purged = await annotation_store.purge_expired(s)
        async with factory() as s:               # the retry is due
            await s.execute(text("UPDATE event_deliveries SET next_attempt_at = now()"))
            await s.execute(text("UPDATE event_destinations SET next_send_at = NULL"))  # rate slot
            await s.commit()
        await sender.send_once()
        async with factory() as s:
            review = await qr.get_one(s, rid)    # None: the sweep took it
            return purged, review and review["outputs"]

    purged, outputs = _run(go)
    assert purged == 0 and deleted == []
    assert attempts == [still, still]
    assert [(o["destination"], o["state"], o["provider_ref"]) for o in outputs] == [
        ("Plant LS", "sent", "task 41")]
    # Held to the delivery deadline, not put back on the expired capture clock.
    held = _q("SELECT a.expires_at, d.deadline_at FROM annotations a, event_deliveries d "
              "WHERE a.id = $1", aid)[0]
    assert held["expires_at"] >= held["deadline_at"]


def test_holding_a_still_for_its_messages_never_shortens_its_life(cams):
    """A deliberate keep (no expiry) stays a keep, and a decision that sends
    nothing leaves the ordinary clock alone."""
    from backend.config import settings

    ls = _destination("labelstudio")
    _outputs(on_reject={"enabled": True, "destination_id": str(ls), "kinds": ["annotation"]})
    kept, kept_rid = _enrolled()
    _q("UPDATE annotations SET expires_at = NULL, kept_reason = 'evidence for case 12' "
       "WHERE id = $1", kept)
    _decide(kept_rid, decision="reject")
    assert _q("SELECT expires_at FROM annotations WHERE id = $1", kept)[0]["expires_at"] is None

    captured = NOW - timedelta(hours=1)
    unmapped, unmapped_rid = _enrolled(class_key="no_vest", captured_at=captured)   # no project
    _decide(unmapped_rid, decision="reject")
    assert _q("SELECT expires_at FROM annotations WHERE id = $1", unmapped)[0]["expires_at"] == \
        captured + timedelta(minutes=settings.annotation_ttl_minutes)


def test_the_legacy_line_never_says_nothing_is_sent_when_an_output_takes_it(cams):
    """With no QA sink, the legacy line used to read "no QA destination" /
    "approved, not published". With an approval output for the item's kind
    that would be false, so it steps aside and `outputs` says where it went."""
    from backend.services.quality import quality_review as qr

    hook = _destination("webhook")
    _, waiting = _enrolled()
    _, sent = _enrolled()

    async def item(s, rid):
        return await qr.get_one(s, rid)

    assert _session(lambda s: item(s, waiting))["publish"]["state"] == "no_destination"
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["annotation"]}])
    assert _session(lambda s: item(s, waiting))["publish"]["state"] == "none"
    _decide(sent)
    got = _session(lambda s: item(s, sent))
    assert got["publish"]["state"] == "none" and got["outputs"][0]["state"] == "pending"
    # An output for AI events only does not cover a manual label.
    _outputs([{"destination_id": str(hook), "format": "vms", "kinds": ["ai_event"]}])
    assert _session(lambda s: item(s, waiting))["publish"]["state"] == "no_destination"
