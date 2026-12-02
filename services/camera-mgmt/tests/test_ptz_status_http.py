"""GET /cameras/{id}/ptz/status: the zoom readout survives a GetStatus fault.

Through the real app (conftest's `client`), with the camera stubbed at onvif_ptz: nothing here reaches a camera or
the network.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.asyncio

CAM = uuid.uuid4()
FULL_CAPS = {"supported": True, "profile_token": "prof1",
             "absolute": {"pan_tilt": True, "zoom": True}, "continuous": {"pan_tilt": True, "zoom": True}}


async def test_status_keeps_the_last_zoom_when_getstatus_faults(client, mint, monkeypatch):
    from backend.routers import ptz as ptz_router
    from backend.services.onvif import onvif_media, onvif_ptz
    from backend.services.ptz import ptz_calibrate
    cam = SimpleNamespace(id=CAM, slug="dome", ptz_calibration={"x": 1})

    async def target(camera_id, db):
        return cam, ("10.0.0.5", 80, "u", "p"), "prof1", FULL_CAPS
    answers = [{"pan": 0.1, "tilt": 0.2, "zoom": 0.4}, onvif_media.OnvifError("fault")]

    async def get_status(*a, **kw):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(ptz_router, "_ptz_target", target)
    monkeypatch.setattr(onvif_ptz, "get_status", get_status)
    monkeypatch.setattr(ptz_calibrate, "zoom_scale", lambda cal, z: {"mag": None if z is None else round(1 + z * 10, 1)})
    monkeypatch.setattr(ptz_calibrate, "angle_model", lambda cal: None)
    op = mint(roles=["operator"])
    first = (await client.get(f"/api/cameras/{CAM}/ptz/status", headers=op)).json()
    assert first["zoom_scale"]["mag"] == 5.0 and first["zoom_stale"] is False
    second = (await client.get(f"/api/cameras/{CAM}/ptz/status", headers=op)).json()
    # the pan/tilt readout must not pretend: status stays null, only the magnification is carried over, flagged
    assert second["status"] is None and second["zoom_scale"]["mag"] == 5.0 and second["zoom_stale"] is True
