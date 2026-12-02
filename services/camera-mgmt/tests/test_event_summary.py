from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from backend.services.events import event_summary


@pytest.mark.parametrize("span", [0, 60, 3600, 86400, 30 * 86400, 36500 * 86400])
def test_histogram_resolution_is_bounded(span):
    step = event_summary.bucket_seconds(span)
    assert step >= 60
    assert span / step <= event_summary.MAX_BUCKETS


@pytest.mark.asyncio
async def test_summary_requires_analytics_permission(client, mint, monkeypatch):
    service = AsyncMock(return_value={"total": 700})
    monkeypatch.setattr(event_summary, "summarize", service)
    url = "/api/analytics/events/summary"
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers=mint(["viewer"]))).status_code == 403
    response = await client.get(url, headers=mint(["operator"]))
    assert response.status_code == 200
    assert response.json()["total"] == 700
    assert service.await_count == 1


@pytest.mark.asyncio
async def test_summary_validates_dates_and_camera(client, mint, monkeypatch):
    service = AsyncMock(return_value={"total": 0})
    monkeypatch.setattr(event_summary, "summarize", service)
    headers = mint(["operator"])
    url = "/api/analytics/events/summary"
    assert (await client.get(url, params={"from": "2026-11-01T00:00:00"}, headers=headers)).status_code == 400
    assert (await client.get(url, params={"from": "2026-11-02T00:00:00Z", "to": "2026-11-01T00:00:00Z"}, headers=headers)).status_code == 400
    assert (await client.get(url, params={"camera": "missing"}, headers=headers)).status_code == 404
    assert not service.called
    response = await client.get(url, params={"activity": "intrusion", "from": "2026-11-01T00:00:00Z"}, headers=headers)
    assert response.status_code == 200
    filters = service.call_args.args[1]
    assert filters.activity == "intrusion"
    assert filters.frm == datetime(2026, 11, 1, tzinfo=timezone.utc)


class _Captured(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("to", [None, datetime(2026, 11, 1, 12, tzinfo=timezone.utc)])
async def test_without_a_start_the_summary_covers_the_last_24_hours(monkeypatch, to):
    from datetime import timedelta
    from backend.services.events import ai_events
    seen = {}

    def capture(filters):
        seen["filters"] = filters
        raise _Captured

    monkeypatch.setattr(ai_events, "events_query", capture)
    before = datetime.now(timezone.utc)
    with pytest.raises(_Captured):
        await event_summary.summarize(object(), ai_events.EventFilter(to=to))
    frm = seen["filters"].frm
    if to is not None:
        assert frm == to - timedelta(hours=24)
    else:
        assert before - timedelta(hours=24) <= frm <= datetime.now(timezone.utc) - timedelta(hours=24)


@pytest.mark.asyncio
async def test_an_explicit_start_is_kept(monkeypatch):
    from backend.services.events import ai_events
    seen = {}

    def capture(filters):
        seen["filters"] = filters
        raise _Captured

    monkeypatch.setattr(ai_events, "events_query", capture)
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with pytest.raises(_Captured):
        await event_summary.summarize(object(), ai_events.EventFilter(frm=start))
    assert seen["filters"].frm == start
