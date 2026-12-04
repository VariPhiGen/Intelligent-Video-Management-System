"""MediaMTX runs under an init that reaps orphaned processes.

MediaMTX starts external commands (runOn*) for camera paths. When one of those
commands wraps ffmpeg in a shell, stopping the path can orphan ffmpeg. An
orphan is re-parented to the container's PID 1. Without `init: true`, PID 1 is
/mediamtx, which never reaps a process it did not start, so every orphan stays
a zombie. The zombies piled up until the container ran out of PIDs, at which
point no stream could start and every camera showed OFFLINE although each one
was up. The comment on `init:` in docker-compose.yml has the full mechanism.

`init: true` is easy to lose in a later edit, and the failure takes weeks to
show, so this test pins it. It also checks that no overlay turns it off.

Run (from the repo root): python -m pytest tests -q
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class _TolerantLoader(yaml.SafeLoader):
    """SafeLoader that survives compose's own tags (`!reset`, `!override`)."""


def _tag(loader, suffix, node):
    # Keep the tag visible, so an overlay that says `init: !reset ...` is
    # caught as a reset rather than read as a missing key.
    return f"!{suffix}"


_TolerantLoader.add_multi_constructor("!", _tag)


def _services(path: Path) -> dict:
    return (yaml.load(path.read_text(encoding="utf-8"), Loader=_TolerantLoader)
            or {}).get("services") or {}


def test_mediamtx_runs_under_docker_init():
    service = _services(ROOT / "docker-compose.yml")["mediamtx"]
    assert service.get("init") is True, (
        "mediamtx must keep `init: true`. Without a reaper as PID 1, orphaned "
        "runOn* children become zombies until the container runs out of PIDs."
    )


OVERLAYS = sorted(
    p for p in [*ROOT.glob("docker-compose.*.yml"),
                ROOT / "e2e" / "docker-compose.e2e.yml"]
    if p.exists()
)


@pytest.mark.parametrize("overlay", OVERLAYS, ids=lambda p: p.name)
def test_no_overlay_turns_the_mediamtx_reaper_off(overlay: Path):
    service = _services(overlay).get("mediamtx")
    if service is None or "init" not in service:
        return  # inherits the base file's `init: true`
    assert service["init"] is True, (
        f"{overlay.relative_to(ROOT)} overrides mediamtx `init`, which removes "
        "the zombie reaper the base file sets."
    )
