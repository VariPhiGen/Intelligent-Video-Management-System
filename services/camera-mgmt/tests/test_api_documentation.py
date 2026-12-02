"""The reference describes real routes without changing their runtime contract."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.openapi.utils import get_openapi

pytestmark = pytest.mark.asyncio

RID = "00000000-0000-4000-8000-000000000001"
DECISION = f"/api/quality/reviews/{RID}/decision"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_reference_remains_readable_without_a_token(client, path):
    response = await client.get(path)
    assert response.status_code == 200
    if path.endswith(".json"):
        assert response.json()["info"]["title"] == "VMS API"
    else:
        assert "/openapi.json" in response.text


async def test_documentation_preserves_routes_inputs_and_existing_response_models(app):
    raw = get_openapi(title=app.title, version=app.version, routes=app.routes)
    documented = app.openapi()
    assert set(documented["paths"]) == set(raw["paths"])
    for path, methods in raw["paths"].items():
        for method, operation in methods.items():
            updated = documented["paths"][path][method]
            for key in ("parameters", "requestBody", "operationId"):
                assert updated.get(key) == operation.get(key), (path, method, key)
    assert documented["components"]["schemas"] == raw["components"]["schemas"]
    assert (documented["paths"]["/api/cameras"]["get"]["responses"]["200"]
            == raw["paths"]["/api/cameras"]["get"]["responses"]["200"])


async def test_reviewed_operations_have_security_errors_and_preserve_validation(app):
    schema = app.openapi()
    assert schema["components"]["securitySchemes"]["VMSBearer"]["scheme"] == "bearer"
    cases = [
        ("/api/cameras", "get", [], {"200", "401", "422"}),
        ("/api/analytics/events", "get", ["ai_analytics"],
         {"200", "400", "401", "403", "404", "422"}),
        ("/api/quality/reviews/{review_id}/decision", "post", ["qa_review"],
         {"200", "401", "403", "404", "409", "422"}),
    ]
    for path, method, capabilities, statuses in cases:
        operation = schema["paths"][path][method]
        assert operation["security"] == [{"VMSBearer": []}]
        assert operation["x-required-capabilities"] == capabilities
        assert statuses <= set(operation["responses"])
    # Do not imply a bearer token grants a service-only callback or require one
    # for discovery. Unreviewed operations retain their original metadata.
    assert "security" not in schema["paths"]["/api/auth/config"]["get"]
    assert "security" not in schema["paths"]["/api/analytics/events"]["post"]


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/cameras", None),
    ("GET", "/api/analytics/events", None),
    ("POST", DECISION, {"decision": "reject", "revision": 1}),
])
async def test_documented_bearer_requests_still_require_auth(client, method, path, body):
    assert (await client.request(method, path, json=body)).status_code == 401


async def test_guide_read_examples_and_permission_boundaries(client, mint):
    viewer = mint(roles=["viewer"])
    cameras = await client.get("/api/cameras?skip=0&limit=100", headers=viewer)
    assert cameras.status_code == 200 and cameras.json() == []
    assert (await client.get("/api/analytics/events", headers=viewer)).status_code == 403
    assert (await client.post(DECISION, headers=viewer,
                             json={"decision": "reject", "revision": 1})).status_code == 403
    events = await client.get("/api/analytics/events", headers=mint(roles=["admin"]),
                             params={"from": "2026-11-01T00:00:00Z",
                                     "to": "2026-11-02T00:00:00Z", "limit": 50})
    assert events.status_code == 200
    assert events.json() == {"events": [], "next_before": None}


async def test_decision_returns_review_not_publish_envelope_and_preserves_extra_fields(
    client, mint, monkeypatch, app,
):
    from backend.services.quality import quality_review as service

    row = SimpleNamespace(id=uuid.UUID(RID), kind="ai_event", camera_slug="sample-camera",
                          label="sample-activity", occurred_at=datetime.now(timezone.utc),
                          state="rejected", revision=2, decided_by="reviewer",
                          decided_at=None, reason="Incorrect event", created_at=None,
                          output_note=None, annotation_id=None, event_id=uuid.uuid4())
    result = service.shape(row)
    result["future_optional_field"] = "preserved"

    async def decide(db, review_id, **kwargs):
        assert review_id == row.id
        assert kwargs["decision"] == "reject" and kwargs["revision"] == 1
        return row, False

    async def get_one(db, review_id):
        return result

    monkeypatch.setattr(service, "decide", decide)
    monkeypatch.setattr(service, "get_one", get_one)
    response = await client.post(DECISION, headers=mint(roles=["admin"]), json={
        "decision": "reject", "revision": 1, "reason": "Incorrect event",
    })
    assert response.status_code == 200 and response.json() == result
    schema = app.openapi()["paths"]["/api/quality/reviews/{review_id}/decision"]["post"]
    required = schema["responses"]["200"]["content"]["application/json"]["schema"]["required"]
    assert set(required) <= result.keys()


@pytest.mark.parametrize("expired", [False, True])
async def test_decision_documents_both_conflict_detail_shapes(client, mint, monkeypatch, expired):
    from backend.services.quality import quality_review as service

    fresh = SimpleNamespace(state="pending")

    async def decide(*args, **kwargs):
        raise service.Unpublishable() if expired else service.Conflict(fresh)

    monkeypatch.setattr(service, "decide", decide)
    monkeypatch.setattr(service, "shape", lambda row: {"id": RID, "revision": 2})
    response = await client.post(DECISION, headers=mint(roles=["admin"]),
                                 json={"decision": "approve", "revision": 1})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert isinstance(detail, str if expired else dict)
    if not expired:
        assert set(detail) == {"error", "review"}


async def test_inventory_and_schema_follow_installed_extensions(app):
    from backend import extensions

    paths = app.openapi()["paths"]
    root = Path(extensions.__file__).parent
    for name, path in [("compliance", "/api/dsr"), ("identity", "/api/users"),
                       ("ptz_patrols", "/api/ptz/plans/{camera_id}")]:
        assert (path in paths) == (root / name / "__init__.py").exists()
    inventory = Path(__file__).resolve().parents[3] / "docs/guides/api-inventory.md"
    # The private guide is intentionally absent in open-core. The extension
    # assertions above still run there; no private document is required to boot.
    if inventory.exists():
        rows = re.findall(r"^\| `(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)` \| `([^`]+)` \|",
                          inventory.read_text(), re.MULTILINE)
        actual = {(method.upper(), path) for path, ops in paths.items() for method in ops
                  if method in {"get", "post", "put", "patch", "delete", "head", "options"}}
        assert len(rows) == len(set(rows))
        assert set(rows) == actual
