"""Third-party code enters this repository through three doors: workflow
actions, Python requirements and npm manifests. These tests keep each one
closed the way it was closed on 2026-11-15.

They read files and nothing else, so they cannot go red for a reason outside
the change under review.

Run (from the repo root): python -m pytest tests -q
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
DEPENDABOT = ROOT / ".github" / "dependabot.yml"


def tracked(*patterns: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", "--", *patterns], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def test_every_action_is_pinned_to_a_commit_with_its_version_beside_it():
    # A tag (v4) or a branch can be repointed by whoever controls the action,
    # and the workflow would then run different code with this repository's
    # token. cla.yml holds write permission, so that one is not hypothetical.
    # The trailing "# vX.Y.Z" is what Dependabot rewrites and a reviewer reads.
    assert WORKFLOWS
    uses = []
    for path in WORKFLOWS:
        for line in path.read_text().splitlines():
            found = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)(.*)$", line)
            if found and not found.group(1).startswith("./"):
                uses.append((path.name, found.group(1), found.group(2)))
    assert uses
    for name, ref, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), (name, ref)
        assert re.fullmatch(r"\s+# v\d+(\.\d+){0,2}", rest), (name, ref, rest)


def dependabot_directories() -> dict[str, set[str]]:
    if not DEPENDABOT.exists():
        # .publicignore removes it from the public tree, where the repository
        # is generated from this one and an update there could not be merged.
        pytest.skip("no .github/dependabot.yml in this tree")
    covered: dict[str, set[str]] = {}
    for entry in yaml.safe_load(DEPENDABOT.read_text())["updates"]:
        dirs = entry.get("directories") or [entry["directory"]]
        covered.setdefault(entry["package-ecosystem"], set()).update(
            d.strip("/") for d in dirs)
    return covered


def test_every_requirements_directory_is_watched():
    # A new service is the case this exists for: its requirements.txt would
    # otherwise never receive an update, and nobody would notice the absence.
    wanted = {str(Path(f).parent) for f in tracked("*requirements*.txt")}
    assert wanted
    assert wanted <= dependabot_directories().get("pip", set()), (
        sorted(wanted - dependabot_directories().get("pip", set())))


def test_every_npm_manifest_is_watched():
    wanted = {str(Path(f).parent) for f in tracked("package.json", "*/package.json")
              if "node_modules" not in f and not f.startswith("e2e/fixtures/")}
    assert wanted
    assert wanted <= dependabot_directories().get("npm", set()), (
        sorted(wanted - dependabot_directories().get("npm", set())))


def test_the_actions_themselves_are_watched():
    assert "" in dependabot_directories().get("github-actions", set())


def test_the_exactly_pinned_services_stay_exact():
    # tests.yml installs these with their real requirements because a pinned
    # install cannot drift; mqtt-modbus sat in that job with ranges until
    # 2026-11-15. camera-mgmt is not listed: three of its lines are still
    # ranges (aiomqtt, numpy, opencv-python-headless), which is its own change.
    for service in ("nvr", "mqtt-modbus"):
        path = ROOT / "services" / service / "requirements.txt"
        lines = [ln.split("#", 1)[0].strip() for ln in path.read_text().splitlines()]
        loose = [ln for ln in lines if ln and "==" not in ln]
        assert not loose, (service, loose)


def test_no_runtime_dependency_group_hides_a_major_version():
    # A group with no update-types takes major versions too. The first grouped
    # PR for the pinned services bumped 27 packages, six of them across a major
    # version, in one diff nobody could review. python-tooling is exempt: it is
    # the test and lint tools, which never ship.
    if not DEPENDABOT.exists():
        pytest.skip("no .github/dependabot.yml in this tree")
    checked = 0
    for entry in yaml.safe_load(DEPENDABOT.read_text())["updates"]:
        if entry["package-ecosystem"] not in ("pip", "npm"):
            continue
        for name, group in (entry.get("groups") or {}).items():
            if name == "python-tooling":
                continue
            checked += 1
            assert "major" not in group.get("update-types", ["major"]), name
    assert checked >= 2


def test_no_requirements_range_is_narrowed_by_an_update():
    # Dependabot's default for a range is to raise its floor to the newest
    # release, even when the range already allows it. #236 did that to numpy
    # in camera-mgmt and produced a requirement pip could not satisfy.
    if not DEPENDABOT.exists():
        pytest.skip("no .github/dependabot.yml in this tree")
    checked = 0
    for entry in yaml.safe_load(DEPENDABOT.read_text())["updates"]:
        if (entry["package-ecosystem"] != "pip"
                or entry.get("open-pull-requests-limit") == 0):
            continue
        checked += 1
        assert entry.get("versioning-strategy") == "increase-if-necessary", (
            entry.get("directories") or entry["directory"])
    assert checked >= 2


def test_a_held_npm_package_still_receives_minor_and_patch_releases():
    # An npm hold exists to defer a migration. Without update-types it would
    # also stop every later fix for that package, silently.
    if not DEPENDABOT.exists():
        pytest.skip("no .github/dependabot.yml in this tree")
    rules = [rule
             for entry in yaml.safe_load(DEPENDABOT.read_text())["updates"]
             if entry["package-ecosystem"] == "npm"
             for rule in entry.get("ignore") or []]
    assert rules
    for rule in rules:
        assert rule.get("update-types") == ["version-update:semver-major"], rule


def test_asyncssh_is_held_back_only_while_cryptography_is():
    # dependabot.yml ignores asyncssh because its newer releases need
    # cryptography 48+, which camera-mgmt does not pin yet. An ignore entry is
    # silent: once cryptography moves, nothing would ever propose asyncssh
    # again. This fails at that moment, so the entry leaves in the same change.
    if not DEPENDABOT.exists():
        pytest.skip("no .github/dependabot.yml in this tree")
    ignored = {rule["dependency-name"]
               for entry in yaml.safe_load(DEPENDABOT.read_text())["updates"]
               for rule in entry.get("ignore") or []}
    reqs = (ROOT / "services/camera-mgmt/requirements.txt").read_text()
    major = int(re.search(r"^cryptography==(\d+)\.", reqs, re.M).group(1))
    assert ("asyncssh" in ignored) == (major < 48), (
        f"cryptography is pinned at {major}.x; asyncssh "
        f"{'is' if 'asyncssh' in ignored else 'is not'} ignored in dependabot.yml")
