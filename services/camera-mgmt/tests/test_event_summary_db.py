"""Aggregates and pagination against an empty disposable SUMMARY_TEST_DB."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

URL = os.environ.get("SUMMARY_TEST_DB")
pytestmark = pytest.mark.skipif(not URL, reason="requires empty SUMMARY_TEST_DB")


def test_counts_cover_all_pages_and_obey_filters_retention_and_registration(monkeypatch):
    import asyncpg
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from backend.models import AnalyticsEvent, Camera
    from backend.services.events import ai_events, event_summary

    async def check_empty():
        conn = await asyncpg.connect(URL.replace("+asyncpg", ""))
        try:
            assert await conn.fetchval("SELECT count(*) FROM information_schema.tables WHERE table_schema='public'") == 0, "Refusing a non-empty test database"
        finally:
            await conn.close()
    asyncio.run(check_empty())
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("DATABASE_URL", URL)
    cfg = Config(str(root / "alembic.ini")); cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(cfg, "head")

    async def exercise():
        engine = create_async_engine(URL)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                cams = [Camera(slug=slug, name=slug, rtsp_url=f"rtsp://example.invalid/{slug}", stage=stage)
                        for slug, stage in [("gate", "registered"), ("yard", "registered"), ("hidden", "discovered")]]
                db.add_all(cams); await db.flush()
                now = datetime.now(timezone.utc)
                start = now - timedelta(hours=3)
                for i in range(72):
                    cam = cams[0 if i < 60 or i == 70 else 1 if i < 70 else 2]
                    db.add(AnalyticsEvent(id=uuid.uuid4(), camera_id=cam.id,
                        activity="restricted_zone_entry" if i % 2 == 0 else "person_fallen",
                        started_at=start + timedelta(minutes=i), expires_at=now + timedelta(days=1) if i != 70 else now - timedelta(seconds=1)))
                await db.commit()
                summary = await event_summary.summarize(db, ai_events.EventFilter(limit=1))
                assert summary["total"] == 70
                assert summary["camera_count"] == summary["activity_count"] == 2
                assert next(a for a in summary["activities"] if a["key"] == "person_fallen")["label"] == "Person fallen"
                assert sum(b["count"] for b in summary["buckets"]) == 70
                assert sum(a["count"] for a in summary["activities"]) == 70
                assert [c["count"] for c in summary["cameras"]] == [60, 10]
                assert len(summary["buckets"]) <= 49
                events, cursor = await ai_events.list_events(db, ai_events.EventFilter(limit=50), {})
                assert len(events) == 50 and cursor is not None
                scoped = await event_summary.summarize(db, ai_events.EventFilter(camera_ids=[cams[0].id], activity="restricted_zone_entry"))
                assert scoped["total"] == 30
                window = await event_summary.summarize(db, ai_events.EventFilter(frm=start + timedelta(minutes=10), to=start + timedelta(minutes=19)))
                assert window["total"] == 10  # inclusive boundaries, matching the log
                empty = await event_summary.summarize(db, ai_events.EventFilter(activity="does_not_exist"))
                assert empty["total"] == 0 and empty["latest_at"] is None
                assert empty["buckets"] and all(b["count"] == 0 for b in empty["buckets"])
        finally:
            await engine.dispose()
    asyncio.run(exercise())
