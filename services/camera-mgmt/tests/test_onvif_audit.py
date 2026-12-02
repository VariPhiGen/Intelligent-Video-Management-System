"""Do the ONVIF maintenance actions leave a trace?

Until 2026-11-23 they did not. routers/camera_onvif.py audited encoder, imaging
and OSD changes, but re-entering a camera's credentials (which can also change
the address the VMS dials), rebooting it (which drops its recording for a
minute or two) and setting its clock (which moves the timestamps burned into
its footage) wrote nothing. Each one changes or power-cycles a real device.

These pin, with the database and the device stubbed:

  * each action writes exactly one audit row naming the camera;
  * the credentials row lists what changed and never carries the username or
    the password;
  * a camera that refused the command writes no row, the same rule as the
    encoder, imaging and OSD routes: the trail records what happened.

Same shape as test_search_audit.py: call the endpoint directly and assert only
on what reached the audit service.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.routers import camera_onvif as onvif_router  # noqa: E402
from backend.services.onvif import onvif_media  # noqa: E402

SLUG = "gate-a1b2"
USER, PASSWORD = "svc-onvif", "s3cret-pw"


class _DB:
    def __init__(self): self.commits = 0
    async def commit(self): self.commits += 1


def _camera(**kw):
    base = dict(id=uuid.uuid4(), slug=SLUG, ip="10.0.0.5", onvif_port=80,
                onvif_use_https=False, enc_username=None, enc_password=None,
                vendor=None, model=None, firmware=None, ptz_capabilities=None,
                enabled=True)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def wired(monkeypatch):
    """Device and database stubbed; the audit service is captured."""
    audits = []
    cam = _camera()
    device = SimpleNamespace(fail=None)

    async def get_cam(camera_id, db): return cam
    async def principal(request): return SimpleNamespace(roles=["admin"])
    async def record(request, prin, action, *, target=None, detail=None):
        audits.append({"action": action, "target": target, "detail": detail})

    def answer(value):
        async def call(*a, **kw):
            if device.fail is not None:
                raise device.fail
            return value
        return call

    monkeypatch.setattr(onvif_router, "_get_camera_or_404", get_cam)
    monkeypatch.setattr(onvif_router, "get_principal", principal)
    monkeypatch.setattr(onvif_router.audit_svc, "record", record)
    # The reboot and clock routes read stored credentials; the stub stands in
    # for "verified and decryptable", which has its own 409 coverage.
    monkeypatch.setattr(onvif_router, "_onvif_target_or_409",
                        lambda c: (c.ip, c.onvif_port, USER, PASSWORD))
    monkeypatch.setattr(onvif_router, "encrypt", lambda v: f"enc:{v}")
    monkeypatch.setattr(onvif_router.onvif_device, "verify_device",
                        answer({"vendor": "Acme", "model": "X1", "firmware": "1.0"}))
    monkeypatch.setattr(onvif_router.onvif_ptz, "probe", answer({"supported": False}))
    monkeypatch.setattr(onvif_router.onvif_device, "reboot",
                        answer({"status": "rebooting", "message": None}))
    monkeypatch.setattr(onvif_router.onvif_device, "sync_time",
                        answer({"skew_before_seconds": -42.5}))

    return SimpleNamespace(audits=audits, cam=cam, db=_DB(), device=device,
                           req=SimpleNamespace(headers={}, query_params={}))


def _credentials(**kw):
    base = dict(username=USER, password=PASSWORD, ip=None, onvif_port=None,
                onvif_use_https=None)
    base.update(kw)
    return SimpleNamespace(**base)


# ── Credential entry ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_re_entering_credentials_is_audited_without_them(wired):
    await onvif_router.set_onvif_credentials(
        wired.cam.id, _credentials(), wired.req, wired.db)
    assert wired.audits == [{
        "action": "camera.config_changed", "target": SLUG,
        "detail": {"section": "onvif_credentials", "changed": ["credentials"],
                   "ip": "10.0.0.5", "onvif_port": 80, "onvif_use_https": False},
    }]
    # The row is exported off the box (CERT-In); a credential must never ride it.
    assert USER not in repr(wired.audits)
    assert PASSWORD not in repr(wired.audits)


@pytest.mark.asyncio
async def test_an_address_repair_names_what_moved(wired):
    """The same save can re-point the VMS at a different device; the row has
    to say so, or "why does this camera now dial another host" is unanswerable."""
    await onvif_router.set_onvif_credentials(
        wired.cam.id, _credentials(ip="10.0.0.9", onvif_port=8080, onvif_use_https=True),
        wired.req, wired.db)
    (row,) = wired.audits
    assert row["detail"]["changed"] == ["credentials", "ip", "onvif_port", "onvif_use_https"]
    assert row["detail"]["ip"] == "10.0.0.9"
    assert row["detail"]["onvif_port"] == 8080
    assert row["detail"]["onvif_use_https"] is True


@pytest.mark.asyncio
async def test_credentials_the_camera_rejects_are_not_stored_or_audited(wired):
    wired.device.fail = onvif_media.OnvifError("401", auth=True)
    with pytest.raises(HTTPException) as exc:
        await onvif_router.set_onvif_credentials(
            wired.cam.id, _credentials(ip="10.0.0.9"), wired.req, wired.db)
    assert exc.value.status_code == 409
    assert wired.audits == []
    assert wired.db.commits == 0
    assert wired.cam.ip == "10.0.0.5"


# ── Reboot ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_reboot_is_audited(wired):
    await onvif_router.reboot_camera(wired.cam.id, wired.req, wired.db)
    assert wired.audits == [
        {"action": "camera.reboot_requested", "target": SLUG, "detail": None}]


@pytest.mark.asyncio
async def test_a_reboot_the_camera_refused_is_not_audited(wired):
    wired.device.fail = onvif_media.OnvifError("unreachable")
    with pytest.raises(HTTPException) as exc:
        await onvif_router.reboot_camera(wired.cam.id, wired.req, wired.db)
    assert exc.value.status_code == 502
    assert wired.audits == []


# ── Clock sync ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_clock_sync_is_audited_with_the_skew_it_corrected(wired):
    await onvif_router.sync_camera_time(wired.cam.id, wired.req, wired.db)
    assert wired.audits == [{
        "action": "camera.time_synced", "target": SLUG,
        "detail": {"skew_before_seconds": -42.5},
    }]


@pytest.mark.asyncio
async def test_a_clock_sync_the_camera_refused_is_not_audited(wired):
    wired.device.fail = onvif_media.OnvifError("401", auth=True)
    with pytest.raises(HTTPException) as exc:
        await onvif_router.sync_camera_time(wired.cam.id, wired.req, wired.db)
    assert exc.value.status_code == 409
    assert wired.audits == []
