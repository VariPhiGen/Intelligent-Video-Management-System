"""Defaults written in two places must say the same thing.

A shipped default often lives twice: in a service's own config file, and as the
`${VAR:-default}` fallback in docker-compose.yml. The environment wins over the
file, so on an appliance the COMPOSE value is the one that runs, while the
config file is the one a reader trusts. Nothing else ties the two together, and
a change to one (a89fff5 moved the frame rate from 2 to 5 FPS in three places)
leaves the other silently describing a different product.

pyyaml only, like test_compose_topology.py: no docker needed.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SERVICES = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]


def compose_default(service: str, var: str) -> str:
    """The fallback in `VAR: ${VAR:-default}` for one service."""
    raw = str(SERVICES[service]["environment"][var])
    m = re.fullmatch(r"\$\{" + re.escape(var) + r":-([^}]*)\}", raw)
    assert m, f"{service}.{var} is {raw!r}, not ${{{var}:-<default>}}"
    return m.group(1)


def env_example() -> dict[str, str]:
    """`VAR=value` lines from .env.example, ignoring comments."""
    out = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def test_the_frames_sample_rate_default_matches_its_config_file():
    """services/frames/tests/test_config.py pins config.yaml to CaptureConfig;
    this pins compose to config.yaml, which closes the loop."""
    shipped = yaml.safe_load(
        (ROOT / "services/frames/config.yaml").read_text(encoding="utf-8")
    )["capture"]["sample_fps"]
    assert float(compose_default("frames", "FRAMES_SAMPLE_FPS")) == float(shipped)


def test_smart_search_expects_the_rate_the_broker_actually_runs_at():
    """Smart Search does not sample: SEARCH_SAMPLE_FPS is only the rate its
    /health reports as `expected_source_fps`, and that field exists to make a
    real mismatch visible. It stayed at 2 when frames moved to 5, so the one
    check meant to reveal a mismatch was reporting one that did not exist."""
    assert (float(compose_default("smartsearch", "SEARCH_SAMPLE_FPS"))
            == float(compose_default("frames", "FRAMES_SAMPLE_FPS")))


def test_the_analytics_nested_containment_default_matches_its_config_file():
    """The documented no-rebuild off switch only works if compose passes the
    variable through at all — it did not, so ANALYTICS_NESTED_CONTAINMENT=0 in
    .env reached nothing. Reading it here is what proves it is passed."""
    shipped = yaml.safe_load(
        (ROOT / "services/analytics/config.yaml").read_text(encoding="utf-8")
    )["detect"]["nested_containment"]
    assert (float(compose_default("analytics", "ANALYTICS_NESTED_CONTAINMENT"))
            == float(shipped))


def test_the_analytics_detect_confidence_default_matches_its_config_file():
    shipped = yaml.safe_load(
        (ROOT / "services/analytics/config.yaml").read_text(encoding="utf-8")
    )["detect"]["confidence"]
    assert (float(compose_default("analytics", "ANALYTICS_DETECT_CONFIDENCE"))
            == float(shipped))


def test_the_sample_env_file_agrees_with_the_compose_defaults():
    """.env.example is what a first install copies to .env, and an explicit
    value there WINS over the compose fallback — so a stale line here quietly
    ships a different product than the one docker-compose.yml describes."""
    sample = env_example()
    for service, var in (("frames", "FRAMES_SAMPLE_FPS"),
                         ("smartsearch", "SEARCH_SAMPLE_FPS")):
        if var in sample:
            assert float(sample[var]) == float(compose_default(service, var)), var


def test_every_redis_url_default_follows_the_published_valkey_port():
    """REDIS_HOST_PORT moves Valkey's loopback port; REDIS_URL is how every
    host-network service finds it. With the URL's fallback hard-coded to 6380,
    an appliance that moved the port in .env kept working only while its
    containers were never recreated. The next `./vms up -d --build api` started
    an api that dialled an empty 6380 and crash-looped "Cannot connect to
    Redis" (2026-12-02). Both now come from the one variable."""
    ports = SERVICES["redis"]["ports"]
    assert ports == ["127.0.0.1:${REDIS_HOST_PORT:-6380}:6379"], ports
    users = [name for name, svc in SERVICES.items()
             if "REDIS_URL" in (svc.get("environment") or {})]
    assert users, "no service reads REDIS_URL any more; update this test"
    # Compared whole: compose_default's `[^}]*` cannot span the nested ${}.
    for name in users:
        assert SERVICES[name]["environment"]["REDIS_URL"] == \
            "${REDIS_URL:-redis://127.0.0.1:${REDIS_HOST_PORT:-6380}/0}", name


def test_the_sample_env_file_moves_valkey_by_port_not_by_url():
    """.env.example is copied to .env on first run, and an explicit REDIS_URL
    there wins over the compose fallback, so shipping one would pin every new
    install to 6380 whatever REDIS_HOST_PORT later says."""
    sample = env_example()
    assert "REDIS_URL" not in sample
    assert sample.get("REDIS_HOST_PORT") == "6380"
