"""Keycloak and MediaMTX probe the ports their own configuration sets.

Both probes hardcode a port that is configured somewhere else: Keycloak's
management port is KC_HTTP_MANAGEMENT_PORT (moved to 9005 because 9000 collides
with MinIO), and MediaMTX's API address is in deploy/mediamtx.yml. If either
moves and the probe does not, the container reports unhealthy while working,
which is the opposite of an honest status. These tests tie each probe to its
source of truth.

Run (from the repo root): python -m pytest tests -q
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class _TolerantLoader(yaml.SafeLoader):
    """SafeLoader that survives compose's own tags (`!reset`, `!override`)."""


_TolerantLoader.add_multi_constructor("!", lambda loader, suffix, node: None)

SERVICES = yaml.load(
    (ROOT / "docker-compose.yml").read_text(), Loader=_TolerantLoader
)["services"]


def _probe(service: str) -> str:
    check = SERVICES[service].get("healthcheck")
    assert check, f"{service} has no healthcheck"
    return " ".join(check["test"])


def test_keycloak_probes_readiness_on_its_management_port():
    port = SERVICES["keycloak"]["environment"]["KC_HTTP_MANAGEMENT_PORT"]
    probe = _probe("keycloak")
    assert f"/dev/tcp/127.0.0.1/{port} " in probe
    assert "GET /health/ready " in probe
    assert SERVICES["keycloak"]["environment"]["KC_HEALTH_ENABLED"] == "true"


def test_mediamtx_probes_the_api_address_it_is_configured_with():
    config = yaml.safe_load((ROOT / "deploy" / "mediamtx.yml").read_text())
    assert config["api"] is True
    probe = _probe("mediamtx")
    assert f"http://{config['apiAddress']}/v3/" in probe
