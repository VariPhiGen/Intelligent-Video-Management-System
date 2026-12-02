"""scripts/e2e-remote.sh refuses to test anything but the pushed commit.

The script runs the E2E workflow on GitHub Actions for the current branch.
Actions can only see what is pushed, so the dangerous failure is a quiet one:
testing an older commit and reporting it as this one. Each refusal below is
checked in a disposable repository with a fake `gh`; nothing reaches GitHub.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "production", str(origin)],
                   check=True, capture_output=True)
    work = tmp_path / "work"
    (work / "scripts").mkdir(parents=True)
    for name in ("e2e-remote.sh", "verify.sh"):
        shutil.copy2(ROOT / "scripts" / name, work / "scripts" / name)
    git(work, "init", "-b", "production")
    git(work, "config", "user.email", "remote@example.invalid")
    git(work, "config", "user.name", "Remote test")
    git(work, "add", ".")
    git(work, "commit", "-m", "baseline")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "production")
    git(work, "switch", "-c", "feature")
    return work


def fake_gh(repo):
    """A gh that is signed in and records what it was asked, and nothing else.

    Outside the repository: inside it, the script would rightly see it as an
    uncommitted file."""
    bindir = repo.parent / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text('#!/bin/sh\necho "$@" >> "$(dirname "$0")/gh.calls"\nexit 0\n')
    gh.chmod(0o755)
    (bindir / "gh.calls").write_text("")
    return bindir


def run(repo, *args, path=None):
    env = {**os.environ}
    if path is not None:
        env["PATH"] = f"{path}:{os.environ['PATH']}"
    return subprocess.run(["/bin/bash", str(repo / "scripts/e2e-remote.sh"), *args],
                          cwd=repo, env=env, capture_output=True, text=True, timeout=30)


def test_without_gh_it_says_so(repo):
    bindir = repo.parent / "empty-bin"
    bindir.mkdir()
    for tool in ("dirname", "git"):
        (bindir / tool).symlink_to(shutil.which(tool))
    result = subprocess.run(["/bin/bash", str(repo / "scripts/e2e-remote.sh")], cwd=repo,
                            env={**os.environ, "PATH": str(bindir)},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "GitHub CLI (gh) is not installed" in result.stderr


def test_uncommitted_changes_are_refused(repo):
    bindir = fake_gh(repo)
    (repo / "change.txt").write_text("not committed\n")
    result = run(repo, "all", path=bindir)
    assert result.returncode != 0
    assert "uncommitted changes" in result.stderr
    assert "workflow run" not in (bindir / "gh.calls").read_text()


def test_a_branch_that_was_never_pushed_is_refused(repo):
    bindir = fake_gh(repo)
    result = run(repo, "all", path=bindir)
    assert result.returncode != 0
    assert "is not on origin" in result.stderr


def test_unpushed_commits_are_refused(repo):
    bindir = fake_gh(repo)
    git(repo, "push", "-q", "origin", "feature")
    (repo / "later.txt").write_text("committed, not pushed\n")
    git(repo, "add", "later.txt")
    git(repo, "commit", "-m", "later")
    result = run(repo, "all", path=bindir)
    assert result.returncode != 0
    assert "differs from origin/feature" in result.stderr
    assert "workflow run" not in (bindir / "gh.calls").read_text()


def test_spec_names_are_validated_before_anything_is_triggered(repo):
    bindir = fake_gh(repo)
    git(repo, "push", "-q", "origin", "feature")
    result = run(repo, "j11; rm -rf /", path=bindir)
    assert result.returncode != 0
    assert "specs must be" in result.stderr
    assert "workflow run" not in (bindir / "gh.calls").read_text()
