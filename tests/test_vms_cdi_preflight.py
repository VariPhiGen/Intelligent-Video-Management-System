"""`./vms` refuses to recreate GPU containers against a stale CDI spec.

A CDI spec names the driver's libraries by full version. After a driver
upgrade it still names the old files, and the next recreate of any GPU
container fails with "failed to fulfil mount request … no such file or
directory", after compose has already recreated the container's
dependencies. On 2026-12-02 a routine `./vms up -d --build api` failed that
way eight days after a driver upgrade. `preflight_cdi_driver` checks before
compose runs, regenerates the spec when it may, and keeps the old one.

The functions are cut out of `vms` and run under bash with fake `nvidia-smi`,
`docker`, `sudo`, `id` and `nvidia-ctk` on PATH. No GPU or docker is needed.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "vms").read_text(encoding="utf-8")

OLD, NEW = "570.211.01", "595.99.02"
# What the fake `docker compose config --services` reports.
SERVICES = ["postgres", "redis", "mediamtx", "api", "nvr", "frames",
            "analytics", "motion", "smartsearch", "caddy"]
GPU_SERVICES = list(yaml.safe_load(
    (ROOT / "docker-compose.gpu-cdi.yml").read_text(encoding="utf-8"))["services"])


def _functions() -> str:
    m = re.search(r"^# dockerd's default CDI spec dirs.*?^preflight_cdi_driver\(\) \{\n.*?^}\n",
                  SRC, re.S | re.M)
    assert m, "vms no longer defines the CDI preflight functions; update this test"
    return m.group(0)


def _spec(driver: str, all_device: bool = True) -> str:
    name = "all" if all_device else "0"
    return (f"cdiVersion: 0.5.0\nkind: nvidia.com/gpu\ndevices:\n- name: {name}\n"
            f"containerEdits:\n  mounts:\n"
            f"  - hostPath: /usr/lib/x86_64-linux-gnu/libcuda.so.{driver}\n"
            f"  - hostPath: /usr/lib/x86_64-linux-gnu/libEGL_nvidia.so.{driver}\n")


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


PASSWORDLESS_SUDO = '[ "$1" = "-n" ] && exit 0\nexec "$@"\n'


@pytest.fixture
def host(tmp_path):
    """A fake host: one spec dir, driver NEW, no passwordless sudo, not root."""
    cdi = tmp_path / "cdi"
    cdi.mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # `docker info` reports the spec dir; `docker compose … config --services`
    # lists the services. CDI_DIRS="" stands for a daemon that reports none.
    _exe(bin_ / "docker", f'''case "$1" in
  info) printf '%s\\n' "${{CDI_DIRS-{cdi}}}" ;;
  compose) printf '%s\\n' {" ".join(SERVICES)} ;;
esac
''')
    _exe(bin_ / "nvidia-smi", f'echo "{NEW}"\n')
    _exe(bin_ / "id", 'echo 1000\n')
    _exe(bin_ / "sudo", 'exit 1\n')
    # Writes $CTK_SPEC to --output=<file>, like the real one writes a spec for
    # the running driver.
    _exe(bin_ / "nvidia-ctk", f'''for a in "$@"; do case "$a" in --output=*) out="${{a#--output=}}";; esac; done
printf '%s' "$CTK_SPEC" > "$out"
echo "$*" >> "{tmp_path}/ctk.log"
''')

    def run(fn: str = "preflight_cdi_driver", gpu: str = "cdi", **env):
        e = {"PATH": f"{bin_}:/usr/bin:/bin", "CTK_SPEC": _spec(NEW), **env}
        script = (_functions() + f"gpu={gpu}; files=(-f docker-compose.yml)\n"
                  + fn + "\necho PROCEEDED\n")
        return subprocess.run(["bash", "-euo", "pipefail", "-c", script],
                              cwd=ROOT, env=e, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, check=False)

    host = type("Host", (), {})()
    host.cdi, host.bin, host.run, host.log = cdi, bin_, run, tmp_path / "ctk.log"
    return host


def _proceeded(r) -> bool:
    return r.returncode == 0 and "PROCEEDED" in r.stdout


def test_lists_only_nvidia_specs_that_never_name_the_running_driver(host):
    (host.cdi / "stale.yaml").write_text(_spec(OLD))
    (host.cdi / "current.yaml").write_text(_spec(NEW))
    (host.cdi / "other-vendor.yaml").write_text("kind: vendor.com/fpga\nlib.so.1.2.3\n")
    (host.cdi / "unversioned.yaml").write_text("kind: nvidia.com/gpu\nlibcuda.so.1\n")
    r = host.run(f'cdi_stale_specs {NEW} "{host.cdi}"')
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [str(host.cdi / "stale.yaml"), "PROCEEDED"]


def test_a_current_spec_lets_the_command_through_untouched(host):
    (host.cdi / "nvidia.yaml").write_text(_spec(NEW))
    r = host.run()
    assert _proceeded(r), r.stderr
    assert not host.log.exists()


def test_a_stale_spec_stops_before_compose_and_says_how_to_fix_it(host):
    """No root, no passwordless sudo, no terminal: nothing to ask and nothing
    allowed, so stop. Carrying on would mean a half-done deploy."""
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run()
    assert r.returncode == 1
    assert "PROCEEDED" not in r.stdout
    assert OLD in r.stderr and NEW in r.stderr
    assert f"sudo nvidia-ctk cdi generate --output={host.cdi / 'nvidia.yaml'}" in r.stderr
    assert "--no-deps" in r.stderr
    assert not host.log.exists()
    assert (host.cdi / "nvidia.yaml").read_text() == _spec(OLD)


def test_passwordless_sudo_regenerates_the_spec_and_keeps_the_old_one(host):
    _exe(host.bin / "sudo", PASSWORDLESS_SUDO)
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run()
    assert _proceeded(r), r.stderr
    assert (host.cdi / "nvidia.yaml").read_text() == _spec(NEW)
    assert (host.cdi / f"nvidia.yaml.vms-bak-{OLD}").read_text() == _spec(OLD)
    assert "--format=yaml" in host.log.read_text()
    # Nothing else is left in the spec dir for dockerd to parse.
    assert sorted(p.name for p in host.cdi.iterdir()) == \
        ["nvidia.yaml", f"nvidia.yaml.vms-bak-{OLD}"]


def test_a_json_spec_is_regenerated_as_json(host):
    _exe(host.bin / "sudo", PASSWORDLESS_SUDO)
    (host.cdi / "nvidia.json").write_text(
        f'{{"kind":"nvidia.com/gpu","devices":[{{"name":"all"}}],"x":"libcuda.so.{OLD}"}}')
    new = f'{{"kind":"nvidia.com/gpu","devices":[{{"name":"all"}}],"x":"libcuda.so.{NEW}"}}'
    r = host.run(CTK_SPEC=new)
    assert _proceeded(r), r.stderr
    assert (host.cdi / "nvidia.json").read_text() == new
    assert "--format=json" in host.log.read_text()


@pytest.mark.parametrize("generated", [_spec(OLD), _spec(NEW, all_device=False)],
                         ids=["still-names-old-driver", "no-all-device"])
def test_a_regeneration_that_is_not_usable_leaves_the_old_spec_and_stops(host, generated):
    """nvidia-ctk exiting 0 is not proof. A spec that does not name the running
    driver, or no longer defines nvidia.com/gpu=all (what
    docker-compose.gpu-cdi.yml asks for), is not swapped in."""
    _exe(host.bin / "sudo", PASSWORDLESS_SUDO)
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run(CTK_SPEC=generated)
    assert r.returncode == 1
    assert "regeneration failed" in r.stderr
    assert sorted(p.name for p in host.cdi.iterdir()) == ["nvidia.yaml"]
    assert (host.cdi / "nvidia.yaml").read_text() == _spec(OLD)


def test_a_daemon_that_reports_no_spec_dirs_is_checked_against_the_defaults(host):
    """Docker before 25 has no CDISpecDirs in `docker info`. Skipping the check
    there would fail silently; dockerd's default dirs are checked instead."""
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run(f'cdi_default_dirs=("{host.cdi}"); preflight_cdi_driver', CDI_DIRS="")
    assert r.returncode == 1
    assert str(host.cdi / "nvidia.yaml") in r.stderr


@pytest.mark.parametrize("smi", ['echo "Failed to initialize NVML: Driver/library version mismatch"; exit 18',
                                 'exit 9'])
def test_an_unreadable_driver_version_is_not_a_reason_to_stop(host, smi):
    """Between a driver upgrade and the reboot nvidia-smi fails outright, and a
    spec regenerated then would capture the half-installed state."""
    _exe(host.bin / "nvidia-smi", smi + "\n")
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run()
    assert _proceeded(r), r.stderr


@pytest.mark.parametrize("fn,gpu", [("VMS_SKIP_PREFLIGHT=1 preflight_cdi_driver", "cdi"),
                                    ("preflight_cdi_driver", "legacy")])
def test_skipped_when_bypassed_or_not_on_cdi(host, fn, gpu):
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run(fn, gpu=gpu)
    assert _proceeded(r), r.stderr


def test_a_command_that_starts_no_gpu_container_goes_through_untouched(host):
    """`--no-deps` and only non-GPU services: nothing this command starts
    mounts the driver, so a stale spec is no reason to block it."""
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run("preflight_cdi_driver -d --build --no-deps motion caddy")
    assert _proceeded(r), r.stderr
    assert "starts no GPU container" in r.stderr
    assert not host.log.exists()
    assert (host.cdi / "nvidia.yaml").read_text() == _spec(OLD)


@pytest.mark.parametrize("args", [
    "-d",                                # every service
    "-d motion",                         # dependencies start too
    "-d --no-deps",                      # no service named: every service
    "-d --no-deps -t 10",                # a flag's value is not a service
    "-d --no-deps --attach motion",      # nor is this one's
    "-d --no-deps motoin",               # unknown name: cannot tell
    "-d --no-deps motion api",           # one GPU service is enough
    *[f"-d --no-deps {s}" for s in GPU_SERVICES],
])
def test_a_command_that_may_start_a_gpu_container_is_checked(host, args):
    (host.cdi / "nvidia.yaml").write_text(_spec(OLD))
    r = host.run(f"preflight_cdi_driver {args}")
    assert r.returncode == 1, (args, r.stderr)


def _scan(*argv: str) -> list[str]:
    """Run vms's subcommand scanner and return the arguments it passes on."""
    m = re.search(r'^subcmd=""\n.*?^done\n', SRC, re.S | re.M)
    assert m, "vms no longer scans for the subcommand this way; update this test"
    script = m.group(0) + 'printf "%s\\n" "$subcmd" ${sub_args[@]+"${sub_args[@]}"}\n'
    r = subprocess.run(["bash", "-euo", "pipefail", "-c", script, "vms", *argv],
                       capture_output=True, text=True, check=True)
    return r.stdout.splitlines()


def test_the_preflight_gets_the_arguments_after_the_subcommand():
    assert _scan("-p", "x", "-f", "a.yml", "up", "-d", "--no-deps", "motion") == \
        ["up", "-d", "--no-deps", "motion"]
    assert _scan("up") == ["up"]


def test_it_runs_on_every_command_that_can_start_a_container():
    m = re.search(r"^  up \| start \| restart\)(.*);;$", SRC, re.M)
    assert m and 'preflight_cdi_driver ${sub_args[@]+"${sub_args[@]}"}' in m.group(1)
    assert SRC.index(m.group(0)) < SRC.index("exec docker compose")
    assert os.access(ROOT / "vms", os.X_OK)


def test_vms_runs_under_the_bash_macos_ships():
    # CI's runners have bash 5, so the tests above pass there even when `vms`
    # uses a bash 4 builtin; macOS's /bin/bash is 3.2, where that builtin is
    # "command not found" and `./vms up` exits 127. mapfile did exactly that.
    code = "\n".join(line for line in SRC.splitlines() if not line.lstrip().startswith("#"))
    for builtin in ("mapfile", "readarray"):
        assert not re.search(rf"\b{builtin}\b", code), f"vms uses {builtin}, which bash 3.2 lacks"
