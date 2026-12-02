"""The release an appliance runs reaches System health (GET /api/version).

`./vms` computes it with `git describe` on the host, because .dockerignore keeps
.git out of the build context; compose passes it to the api image as a build
arg; the image keeps it as VMS_VERSION. A break anywhere in that chain makes
every site report "unknown" with nothing failing, so each link is pinned here.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _vms_version_block() -> str:
    src = (ROOT / "vms").read_text()
    m = re.search(r'^if \[ -z "\$\{VMS_VERSION:-\}" \]; then\n.*?^fi$', src, re.S | re.M)
    assert m, "vms no longer sets VMS_VERSION; update this test"
    assert src.index(m.group(0)) < src.index('exec docker compose'), "set after the exec"
    return m.group(0)


def _describe(cwd: Path, **env) -> str:
    script = _vms_version_block() + '\nprintf %s "${VMS_VERSION}"'
    run_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    run_env.pop("VMS_VERSION", None)
    run_env.update(env)
    return subprocess.run(["bash", "-euo", "pipefail", "-c", script], cwd=cwd, env=run_env,
                          capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                       cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "f").write_text("1")
    git("add", "f")
    git("commit", "-qm", "one")
    git("tag", "-a", "v2026.11.26", "-m", "v2026.11.26")
    return tmp_path, git


def test_a_tagged_checkout_reports_its_tag(repo):
    path, _ = repo
    assert _describe(path) == "v2026.11.26"


def test_commits_past_the_tag_and_local_edits_are_visible(repo):
    path, git = repo
    (path / "f").write_text("2")
    git("commit", "-qam", "two")
    assert re.fullmatch(r"v2026\.11\.26-1-g[0-9a-f]{7,}", _describe(path))
    (path / "f").write_text("3")
    assert _describe(path).endswith("-dirty")


def test_only_release_tags_count(repo):
    path, git = repo
    git("tag", "-a", "nightly", "-m", "not a release")
    assert _describe(path) == "v2026.11.26"


def test_a_checkout_without_git_leaves_it_empty(tmp_path):
    # The UI then says unknown. The ceiling stops git finding a repository
    # above the scratch directory.
    assert _describe(tmp_path, GIT_CEILING_DIRECTORIES=str(tmp_path.parent)) == ""


def test_a_version_from_the_shell_wins(repo):
    path, _ = repo
    assert _describe(path, VMS_VERSION="v2026.12.01") == "v2026.12.01"


def test_compose_passes_it_to_the_api_build():
    api = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]["api"]
    assert api["build"]["args"]["VMS_VERSION"] == "${VMS_VERSION:-}"


def test_the_api_image_keeps_it_after_every_expensive_layer():
    # Declared after the last RUN and COPY, a new version rebuilds one layer
    # rather than reinstalling every Python and npm package.
    lines = (ROOT / "services/camera-mgmt/Dockerfile.backend").read_text().splitlines()
    arg = lines.index('ARG VMS_VERSION=""')
    assert lines[arg + 1] == "ENV VMS_VERSION=$VMS_VERSION"
    assert all(not ln.startswith(("RUN", "COPY")) for ln in lines[arg:])
