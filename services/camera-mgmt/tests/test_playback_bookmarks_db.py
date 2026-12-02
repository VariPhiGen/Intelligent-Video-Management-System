"""Run only against an empty disposable database supplied as BOOKMARK_TEST_DB."""
import asyncio
import os
from pathlib import Path

import pytest

URL = os.environ.get("BOOKMARK_TEST_DB")
pytestmark = pytest.mark.skipif(not URL, reason="requires an empty BOOKMARK_TEST_DB")


def test_migration_bookmark_isolation_and_camera_deletion(monkeypatch):
    import asyncpg
    from alembic import command
    from alembic.config import Config
    from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
    from starlette.requests import Request
    from backend.models import Camera
    from backend.routers import bookmarks
    from backend.security import Principal
    from fastapi import HTTPException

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

    async def no_audit(*args, **kwargs):
        pass
    monkeypatch.setattr(bookmarks.audit, "record", no_audit)

    async def exercise():
        engine = create_async_engine(URL)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                cam = Camera(slug="gate", name="Gate", rtsp_url="rtsp://example.invalid/gate", stage="registered")
                db.add(cam); await db.commit()
                alice = Principal("alice", frozenset({"operator"}), "user")
                bob = Principal("bob", frozenset({"operator"}), "user")
                request = Request({"type": "http", "headers": []})
                made = await bookmarks.create_bookmark(bookmarks.BookmarkCreate(camera="gate", at=1700000000, title="Gate", note="Arrival"), request, alice, db)
                assert len((await bookmarks.list_bookmarks("gate", alice, db))["bookmarks"]) == 1
                assert (await bookmarks.list_bookmarks("gate", bob, db))["bookmarks"] == []
                import uuid
                with pytest.raises(HTTPException) as denied:
                    await bookmarks.delete_bookmark(uuid.UUID(made["id"]), request, bob, db)
                assert denied.value.status_code == 404
                await db.delete(cam); await db.commit()
                assert (await bookmarks.list_bookmarks("gate", alice, db))["bookmarks"] == []
        finally:
            await engine.dispose()
    asyncio.run(exercise())
    command.downgrade(cfg, "082")
    command.upgrade(cfg, "head")
