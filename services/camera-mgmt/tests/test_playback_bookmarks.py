import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

URL = "/api/playback/bookmarks"


@pytest.mark.asyncio
async def test_requires_playback_permission(client, mint):
    assert (await client.get(URL, params={"camera": "gate"})).status_code == 401
    assert (await client.get(URL, params={"camera": "gate"}, headers=mint(["viewer"]))).status_code == 403


@pytest.mark.asyncio
async def test_create_edit_delete_and_owner_isolation(client, mint, db, monkeypatch):
    camera = SimpleNamespace(id=uuid.uuid4())
    found = SimpleNamespace(scalar_one_or_none=lambda: camera,
                            scalars=lambda: SimpleNamespace(first=lambda: camera))
    monkeypatch.setattr(db, "execute", AsyncMock(return_value=found))
    alice = mint(["operator"], subject="alice")
    bob = mint(["operator"], subject="bob")
    response = await client.post(URL, headers=alice, json={"camera": "gate", "at": 1700000000, "title": "  Gate arrival  ", "note": "White van"})
    assert response.status_code == 201, response.text
    bookmark = response.json()
    assert bookmark["title"] == "Gate arrival"
    assert bookmark["note"] == "White van"
    path = f"{URL}/{bookmark['id']}"
    assert (await client.patch(path, headers=bob, json={"title": "stolen"})).status_code == 404
    assert (await client.delete(path, headers=bob)).status_code == 404
    updated = await client.patch(path, headers=alice, json={"title": "Reviewed", "note": "Confirmed"})
    assert updated.status_code == 200
    assert updated.json()["note"] == "Confirmed"
    assert (await client.delete(path, headers=alice)).status_code == 204
    assert (await client.delete(path, headers=alice)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [{"title": " "}, {"at": -1}, {"note": "x" * 4001}, {"owner": "bob"}])
async def test_invalid_bookmarks_are_rejected(client, mint, over):
    response = await client.post(URL, headers=mint(["operator"]), json={
        "camera": "gate", "at": 1700000000, "title": "Gate", **over,
    })
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_cannot_bookmark_an_unknown_camera(client, mint):
    response = await client.post(URL, headers=mint(["operator"]), json={"camera": "missing", "at": 1700000000, "title": "Gate"})
    assert response.status_code == 404
