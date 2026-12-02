"""GET /api/version — the release this API image was built from.

System health shows it, so "which version is this site on?" needs no shell on
the appliance. It is signed-in only, unlike /health: an exact version tells an
outsider which fixes the appliance lacks. An image built without a version
reports null, which the UI shows as unknown, never a guess.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio


async def test_the_version_needs_a_signed_in_user(client, monkeypatch):
    monkeypatch.setenv("VMS_VERSION", "v2026.11.26")
    r = await client.get("/api/version")
    assert r.status_code == 401
    assert "v2026" not in r.text


@pytest.mark.parametrize("built, reported", [
    ("v2026.11.26", "v2026.11.26"),
    ("v2026.11.26-3-gabc1234-dirty", "v2026.11.26-3-gabc1234-dirty"),
    ("", None),          # built without ./vms, or from a checkout with no tags
    ("  ", None),
    (None, None),
])
async def test_any_signed_in_user_reads_the_build_version(client, mint, monkeypatch,
                                                          built, reported):
    if built is None:
        monkeypatch.delenv("VMS_VERSION", raising=False)
    else:
        monkeypatch.setenv("VMS_VERSION", built)
    r = await client.get("/api/version", headers=mint(["viewer"]))
    assert r.status_code == 200
    assert r.json() == {"version": reported}
