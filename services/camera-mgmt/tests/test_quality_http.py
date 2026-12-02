"""The Quality page's API: who may reach it, and what it refuses.

THE AUTHORISATION TESTS ARE THE POINT. The items are frames of identifiable
people, and approving one can send it off the appliance, so every route checks
`qa_review` itself — the frame included. Changing the switches decides what the
appliance holds back and for how long, so that is admin-only. A regression that
dropped either gate would not break any other test in this suite.

WHAT IS NOT HERE: what reached the tables, and the decision race. The conftest
`db` is a StubSession; those live in test_quality_review_db.py.
"""
from __future__ import annotations

import uuid

import pytest

BASE = "/api/quality"
RID = str(uuid.uuid4())

READS = [
    ("GET", f"{BASE}/config"),
    ("GET", f"{BASE}/reviews"),
    ("GET", f"{BASE}/reviews/{RID}"),
    ("GET", f"{BASE}/reviews/{RID}/image"),
]
DECIDE = ("POST", f"{BASE}/reviews/{RID}/decision")
BULK = ("POST", f"{BASE}/reviews/bulk-reject")
EXPORT = ("GET", f"{BASE}/reviews/export.csv")
BODY = {"decision": "approve", "revision": 1}
BULK_BODY = {"items": [{"id": RID, "revision": 1}]}


def _grant(monkeypatch, role, capability="qa_review"):
    from backend.services import policy

    cache = {r: dict(caps) for r, caps in policy._cache.items()}
    cache[role][capability] = True
    monkeypatch.setattr(policy, "_cache", cache)


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", READS + [DECIDE, BULK, EXPORT, ("PUT", f"{BASE}/config"),
                                         ("GET", f"{BASE}/activities")])
async def test_unauthenticated_is_refused(client, method, path):
    response = await client.request(method, path, json=BULK_BODY if (method, path) == BULK else BODY)
    assert response.status_code in (401, 403)


@pytest.mark.asyncio
@pytest.mark.parametrize("roles", [("operator",), ("supervisor",), ("viewer",), ("dpo",)])
@pytest.mark.parametrize("method,path", READS + [DECIDE, BULK, EXPORT])
async def test_no_default_role_but_admin_holds_qa_review(client, mint, roles, method, path):
    """Admin-only until granted: the people who draw boxes must not approve
    their own, and supervisor holding data_collection is not enough."""
    response = await client.request(method, path, json=BULK_BODY if (method, path) == BULK else BODY,
                                    headers=mint(roles=list(roles)))
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_the_frame_is_gated_like_the_rest(client, mint, monkeypatch):
    """playback_search alone opens annotation frames elsewhere; it must not
    open this one."""
    _grant(monkeypatch, "operator", "playback_search")
    response = await client.get(f"{BASE}/reviews/{RID}/image", headers=mint(roles=["operator"]))
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_a_granted_role_can_read_and_decide(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor")
    headers = mint(roles=["supervisor"])
    listing = await client.get(f"{BASE}/reviews", headers=headers)
    assert listing.status_code == 200
    assert set(listing.json()) == {"items", "total", "counts", "facets", "skipped", "storage"}
    assert listing.json()["counts"] == {"pending": 0, "approved": 0, "rejected": 0}
    # Reaches the handler: the stub has no such review.
    decided = await client.post(f"{BASE}/reviews/{RID}/decision", json=BODY, headers=headers)
    assert decided.status_code == 404


@pytest.mark.asyncio
async def test_a_granted_reviewer_still_cannot_change_the_switches(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor")
    response = await client.put(f"{BASE}/config", headers=mint(roles=["supervisor"]),
                                json={"review_annotations": True})
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_the_configured_activity_list_is_for_admins_like_the_settings(client, mint, monkeypatch):
    """It serves the settings' checklist, so a reviewer granted qa_review (who
    cannot change the settings) does not need it."""
    _grant(monkeypatch, "supervisor")
    refused = await client.get(f"{BASE}/activities", headers=mint(roles=["supervisor"]))
    assert refused.status_code == 403
    allowed = await client.get(f"{BASE}/activities", headers=mint(roles=["admin"]))
    assert allowed.status_code == 200
    assert allowed.json() == []          # the stub database has no cameras


@pytest.mark.asyncio
async def test_a_fresh_appliance_reads_every_switch_off(client, mint):
    response = await client.get(f"{BASE}/config", headers=mint(roles=["admin"]))
    assert response.status_code == 200
    body = response.json()
    assert body["review_annotations"] is False
    assert body["review_ai_events"] is False
    assert body["ai_activities"] == []
    assert body["review_window_minutes"] == 10080


@pytest.mark.asyncio
async def test_admin_saves_the_switches(client, mint, db):
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]), json={
        "review_annotations": True, "review_ai_events": True,
        "ai_activities": [" no_helmet ", "no_helmet", "loitering"],
        "review_window_minutes": 2880, "evidence_max_mb": 5000})
    assert response.status_code == 200
    body = response.json()
    assert body["ai_activities"] == ["no_helmet", "loitering"]
    assert body["evidence_max_mb"] == 5000
    assert set(body["storage"]) == {"used_bytes", "max_bytes", "frames", "object_store"}
    assert body["updated_by"] == "tester"
    assert db.commits >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"review_window_minutes": 59},
    {"review_window_minutes": 129601},
    {"evidence_max_mb": 99},
    {"evidence_max_mb": 102401},
    {"ai_activities": [""]},
    {"ai_activities": ["x" * 65]},
    {"surprise": True},
])
async def test_bad_switches_are_refused(client, mint, body):
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]), json=body)
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"decision": "maybe", "revision": 1},
    {"decision": "approve"},
    {"decision": "approve", "revision": 0},
    {"decision": "reject", "revision": 1, "reason": "x" * 1001},
    {"decision": "approve", "revision": 1, "extra": 1},
])
async def test_bad_decisions_are_refused_before_anything_is_read(client, mint, body):
    response = await client.post(f"{BASE}/reviews/{RID}/decision", json=body,
                                 headers=mint(roles=["admin"]))
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["state=done", "kind=photo", "limit=0", "limit=201", "offset=-1"])
async def test_bad_filters_are_refused(client, mint, query):
    response = await client.get(f"{BASE}/reviews?{query}", headers=mint(roles=["admin"]))
    assert response.status_code == 422


# ── Slice 2: export, bulk reject, filters, volume settings ──────────────────


@pytest.mark.asyncio
async def test_the_export_needs_its_own_capability_on_top_of_review(client, mint, monkeypatch):
    """One file carries every reviewer's name and reason off the appliance."""
    _grant(monkeypatch, "supervisor")
    response = await client.get(f"{BASE}/reviews/export.csv", headers=mint(roles=["supervisor"]))
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_export_alone_without_review_is_not_enough(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor", "qa_review_export")
    response = await client.get(f"{BASE}/reviews/export.csv", headers=mint(roles=["supervisor"]))
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_a_reviewer_granted_export_gets_a_csv(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor")
    from backend.services import policy
    policy._cache["supervisor"]["qa_review_export"] = True
    response = await client.get(f"{BASE}/reviews/export.csv", headers=mint(roles=["supervisor"]))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.text.splitlines()[0] == (
        "id,kind,camera,label,occurred_at,state,decided_by,decided_at,reason,queued_at")


@pytest.mark.asyncio
async def test_a_granted_reviewer_can_bulk_reject(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor")
    response = await client.post(f"{BASE}/reviews/bulk-reject", json=BULK_BODY,
                                 headers=mint(roles=["supervisor"]))
    assert response.status_code == 200
    # The stub has no such review: reported, not silently ignored.
    assert response.json() == {"rejected": [], "conflicts": [], "missing": [RID]}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"items": []},
    {"items": [{"id": RID, "revision": 1}] * 201},
    {"items": [{"id": RID}]},
    {"items": [{"id": RID, "revision": 1}], "decision": "approve"},
])
async def test_bulk_reject_refuses_a_malformed_body(client, mint, monkeypatch, body):
    """Reject only, bounded, and every item names the revision it saw."""
    _grant(monkeypatch, "supervisor")
    response = await client.post(f"{BASE}/reviews/bulk-reject", json=body,
                                 headers=mint(roles=["supervisor"]))
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_an_inverted_time_filter_is_refused(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor")
    response = await client.get(
        f"{BASE}/reviews?since=2026-11-13T10:00:00Z&until=2026-11-13T09:00:00Z",
        headers=mint(roles=["supervisor"]))
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [
    {"ai_hourly_cap": 0}, {"ai_hourly_cap": 10001},
    {"ai_dedupe_minutes": -1}, {"ai_dedupe_minutes": 1441},
])
async def test_the_volume_settings_are_bounded(client, mint, over):
    body = {"review_annotations": False, "review_ai_events": True, "ai_activities": [],
            "review_window_minutes": 10080, **over}
    response = await client.put(f"{BASE}/config", json=body, headers=mint(roles=["admin"]))
    assert response.status_code == 422


# ── What a decision sends (087) ─────────────────────────────────────────────

DEST = str(uuid.uuid4())
OUTPUTS = {"on_approve": [{"destination_id": DEST, "format": "qa_event_updated", "kinds": ["annotation"]}],
           "on_reject": {"enabled": True, "destination_id": str(uuid.uuid4()), "kinds": ["ai_event"]}}


@pytest.mark.asyncio
async def test_only_an_admin_changes_what_a_decision_sends(client, mint, monkeypatch):
    _grant(monkeypatch, "supervisor")
    response = await client.put(f"{BASE}/config", headers=mint(roles=["supervisor"]), json=OUTPUTS)
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_a_fresh_appliance_sends_nothing_on_a_decision(client, mint):
    body = (await client.get(f"{BASE}/config", headers=mint(roles=["admin"]))).json()
    assert body["on_approve"] == []
    assert body["on_reject"] == {"enabled": False, "destination_id": None,
                                 "kinds": ["annotation", "ai_event"]}


@pytest.mark.asyncio
async def test_admin_saves_outputs_as_destination_ids_only(client, mint, monkeypatch):
    from backend.services.quality import quality_outputs

    async def ok(db, on_approve, on_reject):
        return None

    monkeypatch.setattr(quality_outputs, "validate", ok)
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]), json=OUTPUTS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["on_approve"] == OUTPUTS["on_approve"]
    assert body["on_reject"] == OUTPUTS["on_reject"]
    # Ids, formats and kinds: nothing a destination keeps secret.
    assert set(body["on_approve"][0]) == {"destination_id", "format", "kinds"}


@pytest.mark.asyncio
async def test_saving_without_outputs_keeps_the_saved_ones(client, mint, db, monkeypatch):
    from backend.models import QualityReviewConfig
    from backend.services.quality import quality_review as qr

    saved = QualityReviewConfig(id=1, review_annotations=True, review_ai_events=False, ai_activities=[],
                                review_window_minutes=10080, ai_dedupe_minutes=10, ai_hourly_cap=100,
                                evidence_max_mb=2048, on_approve=OUTPUTS["on_approve"], on_reject={})

    async def get(cls, ident, **kw):
        return saved

    monkeypatch.setattr(db, "get", get)
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]),
                                json={"review_annotations": False})
    assert response.status_code == 200, response.text
    assert response.json()["on_approve"] == OUTPUTS["on_approve"]


@pytest.mark.asyncio
async def test_a_destination_that_does_not_exist_is_refused_with_a_reason(client, mint):
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]), json=OUTPUTS)
    assert response.status_code == 422
    assert "no longer exists" in response.json()["detail"]
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]),
                                json={"on_reject": {"enabled": True}})
    assert response.status_code == 422
    assert "Choose a Label Studio destination" in response.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"on_approve": [{"destination_id": DEST, "format": "xml"}]},
    {"on_approve": [{"destination_id": DEST, "kinds": []}]},
    {"on_approve": [{"destination_id": DEST, "kinds": ["video"]}]},
    {"on_approve": [{"destination_id": DEST}, {"destination_id": DEST}]},
    {"on_approve": [{"destination_id": "not-a-uuid"}]},
    {"on_reject": {"enabled": True, "project": 3}},
])
async def test_bad_outputs_are_refused(client, mint, body):
    response = await client.put(f"{BASE}/config", headers=mint(roles=["admin"]), json=body)
    assert response.status_code == 422
