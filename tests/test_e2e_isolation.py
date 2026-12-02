"""The E2E stack must be able to start on any machine that runs this code.

That includes a machine already running a live VMS, and one already running
another E2E stack. Three things used to prevent it, each one global to the
Docker host and therefore invisible to the compose project name:

  1. Fixed container names. docker-compose.yml pins `container_name: vms_*`, so
     `up` on a host with a VMS failed with "name already in use".
  2. Fixed host ports outside the overlay's control. MinIO publishes
     127.0.0.1:9000/9001, and the frontend hardcoded live HLS on 8988.
  3. Hardcoded names in the harness (`docker exec vms_postgres`), which would
     silently act on someone else's stack had (1) not failed first.

These tests read the files structurally, so they fail on the NEXT service or
script that brings one of those back. That is the actual failure mode, since
the base file and the overlay are edited by different people at different
times.

Run (from the repo root): python -m pytest tests -q
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docker-compose.yml"
BRIDGE = ROOT / "docker-compose.bridge.yml"
OVERLAY = ROOT / "e2e" / "docker-compose.e2e.yml"
E2E_ENV = ROOT / "e2e" / "e2e.env"

# The only host ports a browser on the host needs: the SPA/api, Keycloak's
# login pages, and live HLS. Each one is a variable in e2e.env.
BROWSER_PORT_VARS = {"api": "API_PORT", "keycloak": "KEYCLOAK_PORT", "mediamtx": "HLS_PUBLIC_PORT"}


@dataclass
class Tagged:
    """A compose-tagged value (`!reset`, `!override`), kept rather than dropped."""
    tag: str
    value: Any


class _TagLoader(yaml.SafeLoader):
    pass


def _construct_tagged(loader, suffix, node):
    if isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    else:
        value = loader.construct_scalar(node) or None
    return Tagged(suffix, value)


_TagLoader.add_multi_constructor("!", _construct_tagged)


def _services(path: Path) -> dict:
    with path.open() as fh:
        return (yaml.load(fh, Loader=_TagLoader) or {}).get("services", {}) or {}


def _env(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


BASE_SERVICES = _services(BASE)
BRIDGE_SERVICES = _services(BRIDGE)
OVERLAY_SERVICES = _services(OVERLAY)
ENV = _env(E2E_ENV)
ACTIVE_PROFILES = set(filter(None, ENV.get("COMPOSE_PROFILES", "").split(",")))


def _is_reset(value) -> bool:
    return isinstance(value, Tagged) and value.tag == "reset"


def _active_in_e2e(name: str) -> bool:
    profiles = (BASE_SERVICES.get(name) or {}).get("profiles") or []
    return not profiles or bool(set(profiles) & ACTIVE_PROFILES)


# ── 1. Container names ───────────────────────────────────────────────────────

def test_every_fixed_product_container_name_is_reset_in_the_overlay():
    pinned = sorted(n for n, s in BASE_SERVICES.items() if (s or {}).get("container_name"))
    assert pinned, "expected docker-compose.yml to pin container names; update this test"
    missing = [n for n in pinned
               if not _is_reset((OVERLAY_SERVICES.get(n) or {}).get("container_name"))]
    assert not missing, (
        "These services pin a container_name in docker-compose.yml that the E2E "
        "overlay does not reset. An E2E stack would then collide with a live VMS on "
        f"the same host. Add `container_name: !reset null` for: {missing}"
    )


def test_e2e_fixtures_do_not_pin_container_names():
    pinned = {n: s["container_name"] for n, s in OVERLAY_SERVICES.items()
              if n not in BASE_SERVICES and (s or {}).get("container_name")}
    assert not pinned, (
        f"E2E-only services pin container names {pinned}. Two E2E stacks on one "
        "host would collide. Let compose name them <project>-<service>-1."
    )


# ── 2. Host ports ────────────────────────────────────────────────────────────

def _published(name: str) -> list:
    """Host ports the E2E stack publishes for a service, after the overlay."""
    overlay = (OVERLAY_SERVICES.get(name) or {}).get("ports")
    if overlay is not None:
        if isinstance(overlay, Tagged):
            return [] if overlay.tag == "reset" else list(overlay.value or [])
        return list(overlay)  # plain list: compose MERGES it with the base/bridge
    bridge = (BRIDGE_SERVICES.get(name) or {}).get("ports")
    base = (BASE_SERVICES.get(name) or {}).get("ports")
    return list(base or []) + list(bridge or [])


def test_only_browser_facing_ports_are_published():
    offenders = {}
    for name in sorted(set(BASE_SERVICES) | set(OVERLAY_SERVICES)):
        if name in BASE_SERVICES and not _active_in_e2e(name):
            continue
        ports = _published(name)
        if not ports:
            continue
        var = BROWSER_PORT_VARS.get(name)
        if var is None or not all(f"${{{var}" in str(p) for p in ports):
            offenders[name] = ports
    assert not offenders, (
        "The E2E stack publishes host ports that are not one of "
        f"{sorted(BROWSER_PORT_VARS.values())}: {offenders}. A fixed host port "
        "makes E2E fail on any machine where something else holds it. Reach the "
        "service with `docker exec` instead, or reset its ports in the overlay."
    )


def test_the_hls_port_is_published_from_the_variable_the_api_reports():
    ports = _published("mediamtx")
    assert ports and all(str(p).startswith("${HLS_PUBLIC_PORT") and str(p).endswith(":8988")
                         for p in ports), ports
    api_env = (BASE_SERVICES["api"] or {}).get("environment") or {}
    assert str(api_env.get("HLS_PUBLIC_PORT", "")).startswith("${HLS_PUBLIC_PORT"), (
        "the api must read HLS_PUBLIC_PORT, or /api/auth/config reports a port "
        "that is not the one published"
    )
    assert ENV.get("HLS_PUBLIC_PORT") and ENV["HLS_PUBLIC_PORT"] != "8988", (
        "e2e.env must move live HLS off the appliance port"
    )


def test_browser_ports_are_set_in_e2e_env_and_distinct():
    values = [ENV.get(v) for v in BROWSER_PORT_VARS.values()]
    assert all(values), f"e2e.env must set {sorted(BROWSER_PORT_VARS.values())}"
    assert len(set(values)) == len(values), values


# ── 2b. Image tags ───────────────────────────────────────────────────────────

def _overlay_image(name: str):
    return (OVERLAY_SERVICES.get(name) or {}).get("image")


def test_locally_built_images_get_project_scoped_tags():
    """A tag is global to the Docker host. A base-file `build:` with a fixed
    `image:` tag would let an E2E build overwrite the image a live VMS runs."""
    clobbering = []
    for name, svc in BASE_SERVICES.items():
        svc = svc or {}
        if not (svc.get("build") and svc.get("image")) or not _active_in_e2e(name):
            continue
        image = _overlay_image(name)
        if not (isinstance(image, str) and image.startswith("${E2E_PROJECT")):
            clobbering.append(f"{name} (base tag {svc['image']!r})")
    assert not clobbering, (
        "These services build an image under a fixed tag that the E2E overlay "
        "does not re-tag per project. An E2E build would overwrite the tag a "
        f"live VMS on the same host uses: {clobbering}"
    )


def test_services_reusing_a_local_build_use_the_e2e_projects_image():
    """minio_init runs on the api image. The base file names it by the default
    project's tag, which an E2E-only machine has never built."""
    local_tags = {f"variphi-vms-{n}" for n in BASE_SERVICES}
    wrong = []
    for name, svc in BASE_SERVICES.items():
        svc = svc or {}
        if svc.get("build") or svc.get("image") not in local_tags or not _active_in_e2e(name):
            continue
        image = _overlay_image(name)
        if not (isinstance(image, str) and image.startswith("${E2E_PROJECT")):
            wrong.append(f"{name} (uses {svc['image']!r})")
    assert not wrong, (
        f"These services run another service's locally built image by its "
        f"default-project tag: {wrong}. Point them at ${{E2E_PROJECT}}-<service>."
    )


# ── 3. Nothing in the harness hardcodes a container name ─────────────────────

HARNESS = [
    *sorted((ROOT / "e2e" / "scripts").glob("*.sh")),
    *sorted((ROOT / "e2e" / "support").glob("*.ts")),
    *sorted((ROOT / "e2e" / "tests").glob("*.ts")),
    ROOT / "scripts" / "verify.sh",
]
# `vms-e2e-rtsp-cam` is an IMAGE name, shared by every stack on purpose, and
# `vms-e2e-tc-` is a temp-dir prefix. Neither is a container.
_HARDCODED = re.compile(r"\bvms_(?!internal\b)[a-z_]+\b|\bvms-e2e-(?!rtsp-cam\b|rtsp-cam'|tc-|b\b)[a-z0-9-]+")


def test_the_harness_never_names_a_container_literally():
    hits = []
    for path in HARNESS:
        for i, line in enumerate(path.read_text().splitlines(), 1):
            code = line.split("#", 1)[0] if path.suffix == ".sh" else line
            if code.lstrip().startswith(("*", "//")):
                continue
            for m in _HARDCODED.finditer(code):
                hits.append(f"{path.relative_to(ROOT)}:{i}: {m.group(0)}")
    assert not hits, (
        "Container names must be derived from the compose project "
        "(support/env.ts container(), up.sh ctr()), never written literally:\n  "
        + "\n  ".join(hits)
    )


def test_the_frontend_does_not_hardcode_the_hls_port():
    api_ts = (ROOT / "frontend-react" / "src" / "lib" / "api.ts").read_text()
    assert ":8988/" not in api_ts, (
        "hlsSrc() must use the port /api/auth/config reports (liveConfig.ts), "
        "not a literal 8988"
    )


# ── 4. Builds can use a faster Debian mirror ─────────────────────────────────

def _dockerfile(svc: dict) -> Path | None:
    build = svc.get("build")
    if not build:
        return None
    if isinstance(build, str):
        build = {"context": build}
    return ROOT / build.get("context", ".") / build.get("dockerfile", "Dockerfile")


def test_every_apt_using_e2e_image_accepts_apt_mirror():
    """On a host where deb.debian.org crawled at 21 KB/s, one image's apt step
    ran for over 35 minutes. APT_MIRROR is the escape hatch, and it only works
    if every image that runs apt declares it before its first apt-get, and the
    overlay passes it through."""
    problems = []
    for name, svc in sorted(BASE_SERVICES.items()):
        svc = svc or {}
        path = _dockerfile(svc)
        if path is None or not path.exists():
            continue
        text = path.read_text()
        if "apt-get" not in text:
            continue
        first_apt = text.index("apt-get")
        arg = text.find("ARG APT_MIRROR")
        if arg == -1 or arg > first_apt:
            problems.append(f"{path.relative_to(ROOT)}: no ARG APT_MIRROR before the first apt-get")
        if not _active_in_e2e(name):
            continue
        build = (OVERLAY_SERVICES.get(name) or {}).get("build") or {}
        args = build.get("args") if isinstance(build, dict) else None
        if not (isinstance(args, dict) and str(args.get("APT_MIRROR", "")).startswith("${APT_MIRROR")):
            problems.append(f"{name}: overlay does not pass build.args.APT_MIRROR")
    assert not problems, "\n  ".join(["APT_MIRROR is not wired everywhere:", *problems])


def test_apt_mirror_is_empty_by_default():
    """CI must build exactly what production builds unless someone opts in."""
    assert ENV.get("APT_MIRROR", None) == "", "e2e.env must declare APT_MIRROR empty"


# ── 5. The network sits where the relay trusts it ────────────────────────────

import ipaddress
import subprocess

PICK = ROOT / "e2e" / "scripts" / "pick-subnet.sh"


def _relay_api_grant() -> list:
    """The CIDRs deploy/mediamtx.yml allows to call the control API."""
    with (ROOT / "deploy" / "mediamtx.yml").open() as fh:
        conf = yaml.safe_load(fh)
    nets = []
    for user in conf.get("authInternalUsers") or []:
        if any(p.get("action") == "api" for p in user.get("permissions") or []):
            nets += [ipaddress.ip_network(ip, strict=False) for ip in user.get("ips") or []]
    return nets


def _inside_grant(cidr: str) -> bool:
    net = ipaddress.ip_network(cidr)
    return any(net.version == g.version and net.subnet_of(g) for g in _relay_api_grant())


def test_the_e2e_network_is_pinned_inside_the_relays_api_grant():
    """Left to Docker, a busy host allocated 192.168.64.0/20 and MediaMTX refused
    every api call. up.sh never failed before because Docker had always
    happened to pick 172.x."""
    with OVERLAY.open() as fh:
        nets = (yaml.load(fh, Loader=_TagLoader) or {}).get("networks") or {}
    config = ((nets.get("vms_internal") or {}).get("ipam") or {}).get("config") or []
    assert config, "the overlay must pin vms_internal's subnet (ipam.config)"
    subnet = str(config[0].get("subnet", ""))
    m = re.fullmatch(r"\$\{E2E_SUBNET:-([0-9./]+)\}", subnet)
    assert m, f"subnet must be ${{E2E_SUBNET:-<default>}}, got {subnet!r}"
    assert _inside_grant(m.group(1)), (
        f"default {m.group(1)} is outside the relay's api grant {_relay_api_grant()}"
    )


def _pick(used: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([str(PICK)], input="\n".join(used) + "\n",
                          capture_output=True, text=True, timeout=60)


def test_pick_subnet_avoids_every_used_range_and_stays_in_the_grant():
    # The host that found the bug: every 172.17-31 /16 taken, plus LAN routes.
    used = [f"172.{b}.0.0/16" for b in range(17, 32)] + ["192.168.0.0/24", "192.168.16.0/20"]
    r = _pick(used)
    assert r.returncode == 0, r.stderr
    chosen = ipaddress.ip_network(r.stdout.strip())
    assert chosen.prefixlen == 24 and _inside_grant(str(chosen))
    assert not any(chosen.overlaps(ipaddress.ip_network(u)) for u in used), chosen
    assert str(chosen) == "172.16.255.0/24"


def test_pick_subnet_prefers_the_top_of_the_range_and_skips_partial_overlaps():
    assert _pick([]).stdout.strip() == "172.31.255.0/24"
    # A /23 covers .254 and .255, so the first free /24 is .253.
    assert _pick(["172.31.254.0/23"]).stdout.strip() == "172.31.253.0/24"


def test_pick_subnet_fails_loudly_when_nothing_is_free():
    r = _pick(["172.16.0.0/12"])
    assert r.returncode == 1 and "E2E_SUBNET" in r.stderr and not r.stdout.strip()


# ── the published copy of the E2E workflow ───────────────────────────────────
# .github/ is published to the open-core repository, which has no self-hosted
# runners. A job pinned to them there queues forever every night.

WORKFLOW = ROOT / ".github" / "workflows" / "e2e.yml"
PUBLIC_REPO = "VariPhiGen/Intelligent-Video-Management-System"


def test_self_hosted_e2e_jobs_skip_the_public_repository():
    with WORKFLOW.open() as fh:
        jobs = (yaml.safe_load(fh) or {}).get("jobs") or {}
    self_hosted = {name: job for name, job in jobs.items()
                   if "self-hosted" in (job.get("runs-on") or [])}
    assert self_hosted, "no self-hosted job found; update this test"
    for name, job in self_hosted.items():
        guard = str(job.get("if") or "")
        assert PUBLIC_REPO in guard and "!=" in guard, (
            f"job {name!r} runs on self-hosted runners but has no "
            f"`if: github.repository != '{PUBLIC_REPO}'`; in the public "
            f"repository it would queue forever")
