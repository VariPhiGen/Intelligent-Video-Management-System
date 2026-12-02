"""Personal bookmarks. Playback permission is required; notes never retain footage."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import PlaybackBookmark
from ..security import Principal
from ..services.policy import require_capability
from ..services import audit, bookmark_store, camera_store

router = APIRouter(prefix="/playback/bookmarks", tags=["playback-bookmarks"])
_reader = require_capability("playback_search")


class BookmarkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    note: str = Field(default="", max_length=4000)

    @field_validator("title")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("Enter a bookmark title")
        return value.strip()


class BookmarkCreate(BookmarkBody):
    camera: str = Field(min_length=1, max_length=255)
    at: float = Field(ge=0, le=4102444800, allow_inf_nan=False)


def payload(row):
    return {"id": str(row.id), "camera": row.camera_slug, "at": row.at_epoch,
            "title": row.title, "note": row.note, "created_at": row.created_at.isoformat()}


@router.get("")
async def list_bookmarks(camera: str = Query(..., min_length=1, max_length=255),
                         principal: Principal = Depends(_reader), db: AsyncSession = Depends(get_db)):
    rows = await bookmark_store.for_owner(db, principal.subject, camera, limit=1001)
    return {"bookmarks": [payload(row) for row in rows[:1000]], "truncated": len(rows) > 1000}


@router.post("", status_code=201)
async def create_bookmark(body: BookmarkCreate, request: Request,
                          principal: Principal = Depends(_reader), db: AsyncSession = Depends(get_db)):
    camera = await camera_store.registered_by_slug(db, body.camera)
    if camera is None:
        raise HTTPException(404, "Camera not found")
    row = PlaybackBookmark(owner=principal.subject, camera_slug=body.camera,
                           at_epoch=body.at, title=body.title, note=body.note)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await audit.record(request, principal, "playback.bookmark_created", target=body.camera,
                       detail={"bookmark_id": str(row.id), "at": body.at})
    return payload(row)


async def owned(db, bookmark_id, principal):
    row = await bookmark_store.get(db, bookmark_id)
    if row is None or row.owner != principal.subject:
        raise HTTPException(404, "Bookmark not found")
    return row


@router.patch("/{bookmark_id}")
async def update_bookmark(bookmark_id: uuid.UUID, body: BookmarkBody, request: Request,
                          principal: Principal = Depends(_reader), db: AsyncSession = Depends(get_db)):
    row = await owned(db, bookmark_id, principal)
    row.title, row.note = body.title, body.note
    await db.commit()
    await audit.record(request, principal, "playback.bookmark_updated", detail={"bookmark_id": str(row.id)})
    return payload(row)


@router.delete("/{bookmark_id}", status_code=204)
async def delete_bookmark(bookmark_id: uuid.UUID, request: Request,
                          principal: Principal = Depends(_reader), db: AsyncSession = Depends(get_db)):
    row = await owned(db, bookmark_id, principal)
    await db.delete(row)
    await db.commit()
    await audit.record(request, principal, "playback.bookmark_deleted", detail={"bookmark_id": str(bookmark_id)})
    return Response(status_code=204)
