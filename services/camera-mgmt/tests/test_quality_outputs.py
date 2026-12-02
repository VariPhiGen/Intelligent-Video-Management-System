"""What a Quality review decision sends: the message bodies and the Label Studio adapter.

docs/features/qa-event-review-decision-outputs.md, criteria 3, 4 and 5. The
database half (one message per decision, projects, erasure) is in
test_quality_review_db.py.

  * the VMS format carries the decision, the item and the kept frame; with no
    frame it says `frame: unavailable` and why, and still goes
  * the QA-app format is `EventUpdated` with percent boxes, a colon in
    `imgsz` and `status: APPROVED`, and leaves out what VMS cannot fill
  * Label Studio: one task with the frame and the label, Label Studio's own
    reason on failure, the token never in an error
"""
from __future__ import annotations

import base64
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.services.quality import quality_outputs as qo                      # noqa: E402
from backend.services.annotation_delivery import DeliveryError         # noqa: E402
from backend.services.event_delivery.adapters import common, labelstudio  # noqa: E402


def _jpeg(width=1280, height=720, pad=b"\x00" * 64) -> bytes:
    """A JPEG header with a frame size, built here rather than kept as a file."""
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = (b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big")
            + width.to_bytes(2, "big") + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01")
    return b"\xff\xd8" + app0 + sof0 + pad + b"\xff\xd9"


#: A label id. The VMS format carries it as the API does (32 hex); the QA-app
#: format as the legacy QA feed does (str(uuid)).
AID = uuid.UUID("7b4eede7-6a8b-4380-b358-a17bf707b713")


def _env(kind="annotation", **item):
    base = {"kind": kind, "label": "no_helmet", "occurred_at": "2026-11-14T08:00:00Z",
            "box": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4},
            "box_percent": [10.0, 20.0, 30.0, 40.0]}
    if kind == "annotation":
        base.update(annotation_id=AID.hex, frame_size={"width": 1920, "height": 1080},
                    drawn_by="op1", source="operator")
    else:
        base.update(event_id="e1", frame_size=None, zone="Gate", confidence=0.83,
                    object_class="person", source="detector")
    base.update(item)
    return {"schema_version": "1", "message_id": "m-1", "type": "quality.approved",
            "occurred_at": "2026-11-14T09:00:00Z", "accepted_at": "2026-11-14T09:00:00Z",
            "deployment_id": "vms", "subject": {"kind": "quality_review", "id": "r1"},
            "camera": {"id": "c1", "slug": "gate", "name": "Gate"},
            "links": {"playback": None},
            "data": {"review_id": "r1", "decision": "approved", "decided_by": "sup1",
                     "decided_at": "2026-11-14T09:00:00Z", "reason": "clear helmet miss",
                     "sensor_id": "sensor-9", "item": base}}


# ── VMS format (criterion 3) ────────────────────────────────────────────────


def test_the_vms_message_carries_the_decision_the_item_and_the_frame():
    frame = _jpeg()
    body = qo.vms_body({**_env(), "_media": "x"}, frame, "attached", limit=10_000)
    assert body["type"] == "quality.approved" and "_media" not in body
    assert body["data"]["decided_by"] == "sup1" and body["data"]["item"]["label"] == "no_helmet"
    f = body["data"]["frame"]
    assert f["state"] == "attached" and f["content_type"] == "image/jpeg" and f["size"] == len(frame)
    assert base64.b64decode(f["base64"]) == frame


def test_with_no_kept_frame_the_message_says_why_and_still_goes():
    body = qo.vms_body(_env(), None, "erased", limit=10_000)
    assert body["data"]["frame"] == {"state": "unavailable", "reason": "erased"}
    big = qo.vms_body(_env(), _jpeg(pad=b"\x00" * 5000), "attached", limit=1000)
    assert big["data"]["frame"] == {"state": "unavailable", "reason": "too_large"}


def test_body_bytes_sends_the_rendered_body_and_keeps_the_envelope_for_headers():
    env = {**_env(), "_body": {"type": "EventUpdated"}}
    assert json.loads(common.body_bytes(env)) == {"type": "EventUpdated"}
    assert json.loads(common.body_bytes(_env()))["message_id"] == "m-1"


# ── QA-app format (criterion 4) ─────────────────────────────────────────────


def test_the_qa_app_format_for_a_manual_label_matches_event_updated():
    assert qo.qa_event_updated(_env(), None) == {
        "type": "EventUpdated",
        "id": str(AID),                     # the legacy feed's form: the QA app's primary key
        "sensor_id": "sensor-9",
        "status": "APPROVED",
        "created_at": "2026-11-14T08:00:00Z",
        "updated_at": "2026-11-14T09:00:00Z",
        "approved_by": "sup1",
        "count": 1,
        "imgsz": "1920:1080",                                 # colon, as the consumer splits it
        "absolute_bbox": [{"xywh": [10.0, 20.0, 30.0, 40.0], "class_name": "no_helmet",
                           "subcategory": "no_helmet", "confidence": 1.0}],
    }


def test_the_qa_app_format_for_an_ai_event_takes_the_size_from_the_frame():
    out = qo.qa_event_updated(_env("ai_event", label="restricted_zone_entry"), _jpeg(1280, 720))
    assert out["id"] == "e1" and out["imgsz"] == "1280:720"
    # The detector's confidence, never a made-up 1.0.
    assert out["absolute_bbox"][0]["confidence"] == 0.83


def test_the_qa_app_format_never_invents_what_it_cannot_know():
    out = qo.qa_event_updated(_env("ai_event", confidence=None, box_percent=None), None)
    assert "imgsz" not in out                                 # no frame, no size
    assert out["absolute_bbox"] == []
    assert not any(k in out for k in ("org_img", "org_img_local", "video_url"))


def test_jpeg_size_reads_the_frame_header_and_refuses_garbage():
    assert qo.jpeg_size(_jpeg(640, 480)) == (640, 480)
    assert qo.jpeg_size(b"not a jpeg at all") is None


# ── Settings shapes ─────────────────────────────────────────────────────────


def test_a_labels_project_wins_over_the_default_and_none_means_not_uploaded():
    cfg = {"projects": {"no_helmet": 7}, "default_project": 3}
    assert qo.project_for(cfg, "no_helmet") == 7
    assert qo.project_for(cfg, "no_vest") == 3
    assert qo.project_for({"projects": {}}, "no_vest") is None


def test_saved_outputs_are_read_back_with_defaults():
    assert qo.approve_out([{"destination_id": "d1"}, {"format": "vms"}]) == [
        {"destination_id": "d1", "format": "vms", "kinds": ["annotation", "ai_event"]}]
    assert qo.reject_out(None) == {"enabled": False, "destination_id": None,
                                   "kinds": ["annotation", "ai_event"]}


@pytest.mark.asyncio
async def test_prepare_renders_per_destination(monkeypatch):
    frame = _jpeg(pad=b"\x00" * 800_000)

    async def load(env):
        return frame, "attached"

    monkeypatch.setattr(qo, "load_frame", load)
    hook = _env()
    assert await qo.prepare(hook, SimpleNamespace(kind="webhook", quality_format="vms")) == (None, "attached")
    assert hook["_body"]["data"]["frame"]["state"] == "attached"
    # Kafka's default message limit: a frame that would not fit is reported, not sent.
    kafka = _env()
    assert await qo.prepare(kafka, SimpleNamespace(kind="kafka", quality_format="vms")) == (None, "too_large")
    qa = _env()
    await qo.prepare(qa, SimpleNamespace(kind="kafka", quality_format="qa_event_updated"))
    assert qa["_body"]["type"] == "EventUpdated"
    ls = _env()
    assert await qo.prepare(ls, SimpleNamespace(kind="labelstudio")) == (frame, "attached")
    assert "_body" not in ls


# ── Label Studio adapter (criterion 5) ──────────────────────────────────────

TOKEN = "ls-secret-token-123"


def _stub(monkeypatch, handler):
    seen = []

    def wrapped(request):
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(labelstudio.netguard, "client",
                        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(wrapped)))
    monkeypatch.setattr(labelstudio, "decrypt", lambda v: TOKEN if v else None)
    return seen


def _dest(project=7, **cfg):
    return SimpleNamespace(kind="labelstudio", secret_enc="enc", project=project,
                           config={"url": "https://ls.example.test/", "default_project": None,
                                   "projects": {}, "timeout_s": 5, **cfg})


def _rejected():
    env = _env()
    env["type"] = "quality.rejected"
    env["data"]["decision"] = "rejected"
    return env


@pytest.mark.asyncio
async def test_label_studio_gets_one_task_with_the_frame_and_the_label(monkeypatch):
    def handler(request):
        if request.url.path == "/api/projects":
            return httpx.Response(200, json={"results": []})
        assert request.url.path == "/api/projects/7/import"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(201, json={"task_count": 1, "task_ids": [512]})

    seen = _stub(monkeypatch, handler)
    frame = _jpeg()
    assert await labelstudio.send(_dest(), _rejected(), frame) == "task 512"
    [task] = json.loads(seen[-1].content)
    d = task["data"]
    assert d["image"] == "data:image/jpeg;base64," + base64.b64encode(frame).decode()
    assert (d["label"], d["verdict"], d["review_id"], d["camera"]) == (
        "no_helmet", "false_positive", "r1", "Gate")
    assert d["box_percent"] == [10.0, 20.0, 30.0, 40.0]


@pytest.mark.asyncio
async def test_label_studio_falls_back_to_the_legacy_token_header(monkeypatch):
    def handler(request):
        auth = request.headers.get("Authorization", "")
        if request.url.path == "/api/token/refresh":
            return httpx.Response(401, json={"detail": "not a refresh token"})
        if request.url.path == "/api/projects":
            return httpx.Response(200 if auth.startswith("Token ") else 401, json={})
        assert auth == f"Token {TOKEN}"
        return httpx.Response(201, json={"task_count": 1})

    _stub(monkeypatch, handler)
    assert await labelstudio.send(_dest(), _rejected(), _jpeg()) == "project 7"


@pytest.mark.asyncio
async def test_label_studio_refusing_the_token_is_permanent_and_never_echoes_it(monkeypatch):
    _stub(monkeypatch, lambda r: httpx.Response(401, json={"detail": f"bad token {TOKEN}"}))
    with pytest.raises(DeliveryError) as exc:
        await labelstudio.send(_dest(), _rejected(), _jpeg())
    assert exc.value.permanent and str(exc.value) == "Label Studio rejected the token"
    assert TOKEN not in str(exc.value)


@pytest.mark.asyncio
async def test_label_studio_says_why_a_project_was_refused(monkeypatch):
    def handler(request):
        if request.url.path == "/api/projects":
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"detail": "Not found."})

    _stub(monkeypatch, handler)
    with pytest.raises(DeliveryError) as exc:
        await labelstudio.send(_dest(), _rejected(), _jpeg())
    assert exc.value.permanent and str(exc.value) == "Label Studio has no project 7: Not found."


@pytest.mark.asyncio
async def test_a_label_studio_outage_is_retried_with_its_reason(monkeypatch):
    def handler(request):
        if request.url.path == "/api/projects":
            return httpx.Response(200, json={})
        return httpx.Response(503, json={"detail": "maintenance"}, headers={"Retry-After": "30"})

    _stub(monkeypatch, handler)
    with pytest.raises(DeliveryError) as exc:
        await labelstudio.send(_dest(), _rejected(), _jpeg())
    assert not exc.value.permanent and exc.value.retry_after == 30
    assert str(exc.value) == "Label Studio returned HTTP 503: maintenance"


@pytest.mark.asyncio
async def test_label_studio_without_a_project_or_a_frame_fails_saying_so(monkeypatch):
    seen = _stub(monkeypatch, lambda r: httpx.Response(200, json={}))
    with pytest.raises(DeliveryError, match="No Label Studio project for this label"):
        await labelstudio.send(_dest(project=None), _rejected(), _jpeg())
    env = {**_rejected(), "_frame_reason": "erased"}
    with pytest.raises(DeliveryError, match=r"No kept frame to upload \(erased\)"):
        await labelstudio.send(_dest(), env, None)
    assert not any(r.url.path.endswith("/import") for r in seen)


@pytest.mark.asyncio
async def test_the_connection_test_checks_the_token_and_the_default_project(monkeypatch):
    def handler(request):
        if request.url.path == "/api/projects/3":
            return httpx.Response(404, json={"detail": "Not found."})
        return httpx.Response(200, json={})

    _stub(monkeypatch, handler)
    env = {"type": "alert.raised", "message_id": "t", "camera": {"id": "0"}, "data": {}}
    assert await labelstudio.send(_dest(default_project=None), env, None) == "connected"
    with pytest.raises(DeliveryError, match="no project 3"):
        await labelstudio.send(_dest(default_project=3), env, None)
