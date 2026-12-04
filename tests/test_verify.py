"""Exercise verifier exit status in disposable repositories, without a stack.

A green verifier is an agent's permission to stop checking. Missing tools and
missing comparison history must therefore fail at the CLI boundary.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts/verify.sh", tmp_path / "scripts/verify.sh")
    git(tmp_path, "init", "-b", "production")
    git(tmp_path, "config", "user.email", "verifier@example.invalid")
    git(tmp_path, "config", "user.name", "Verifier test")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "baseline")
    git(tmp_path, "switch", "-c", "feature")
    return tmp_path


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout


def verify(repo, *args, **env):
    # STRICT is dropped from the inherited environment: these tests run
    # verify.sh inside a verify.sh run, and `STRICT=1 scripts/verify.sh static`
    # would otherwise turn every expected SKIP below into a FAIL. A test that
    # wants strict mode passes STRICT itself.
    inherited = {k: v for k, v in os.environ.items() if k != "STRICT"}
    return subprocess.run(
        ["/bin/bash", str(repo / "scripts/verify.sh"), *args], cwd=repo,
        env={**inherited, "BASE": "production", **env},
        capture_output=True, text=True, timeout=20,
    )


def test_unknown_service_fails(repo):
    result = verify(repo, "service", "nvrr")
    assert result.returncode != 0
    assert "FAIL  service nvrr" in result.stdout
    assert "RESULT: PASS" not in result.stdout


@pytest.mark.parametrize("mode", [("service", "nvr"), ("static",)])
def test_missing_python_prerequisites_fail(repo, mode):
    (repo / "services/nvr/tests").mkdir(parents=True)
    # Let the ledger succeed so it cannot mask a skipped prerequisite check.
    python = repo / "python-without-pytest"
    python.write_text('#!/bin/sh\n[ "$1" != "-c" ]\n')
    python.chmod(0o755)
    result = verify(repo, *mode, PYTHON=str(python))
    assert result.returncode != 0
    assert "RESULT: FAIL" in result.stdout


@pytest.mark.parametrize("mode,tool", [("frontend", "npm"), ("e2e", "docker"), ("e2e", "npx")])
def test_missing_command_prerequisites_fail(repo, mode, tool):
    bindir = repo / "bin"
    bindir.mkdir()
    (bindir / "dirname").symlink_to(shutil.which("dirname"))
    if tool == "npx":
        # Resolved, not "/bin/true": macOS has only /usr/bin/true, and a
        # dangling link made this case report "docker not" instead.
        (bindir / "docker").symlink_to(shutil.which("true"))
    result = verify(repo, mode, PATH=str(bindir))
    assert result.returncode != 0
    assert f"{tool} not" in result.stdout
    assert "RESULT: FAIL" in result.stdout


@pytest.mark.parametrize("mode", ["quick", "--list"])
def test_missing_baseline_fails_even_with_a_clean_committed_change(repo, mode):
    path = repo / "services/nvr/change.py"
    path.parent.mkdir(parents=True)
    path.write_text("# committed feature\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "feature")
    assert not git(repo, "status", "--porcelain")
    result = verify(repo, mode, BASE="missing-base")
    assert result.returncode != 0
    assert "Cannot compare HEAD with BASE=missing-base" in result.stderr
    assert "services : none" not in result.stdout
    assert "RESULT: PASS" not in result.stdout


def test_valid_baseline_includes_committed_staged_and_untracked_changes(repo):
    path = repo / "services/nvr/change.py"
    path.parent.mkdir(parents=True)
    path.write_text("# committed feature\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "feature")
    (repo / "frontend-react").mkdir()
    (repo / "frontend-react/change.ts").write_text("// staged\n")
    git(repo, "add", "frontend-react")
    (repo / "tests").mkdir()
    (repo / "tests/test_change.py").write_text("# untracked\n")
    result = verify(repo, "--list")
    assert result.returncode == 0, result.stderr
    assert "services : nvr" in result.stdout
    assert "frontend : yes" in result.stdout
    assert "static   : yes" in result.stdout


def test_verifier_changes_select_its_regression_suite(repo):
    with (repo / "scripts/verify.sh").open("a") as stream:
        stream.write("\n# modified\n")
    result = verify(repo, "--list")
    assert result.returncode == 0
    assert "static   : yes" in result.stdout


def test_empty_plan_is_an_intentional_skip(repo):
    result = verify(repo)
    assert result.returncode == 0
    assert "SKIP  quick" in result.stdout


def test_e2e_wrapper_logs_survive_playwright_output_cleanup(repo):
    # Simulate Playwright deleting its output, and docker collecting logs. No
    # daemon, browser or product process is involved.
    bindir = repo / "bin"
    bindir.mkdir()
    for name, body in {
        "docker": "echo collected\n",
        "npx": 'rm -rf test-results\n',
        # Answers verify.sh's "is the browser installed" probe with yes.
        "node": "exit 0\n",
    }.items():
        path = bindir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    scripts = repo / "e2e/scripts"
    scripts.mkdir(parents=True)
    for name in ("up.sh", "down.sh"):
        path = scripts / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    (repo / "e2e/node_modules").mkdir()
    (repo / "e2e/test-results").mkdir()
    result = verify(repo, "e2e", PATH=f"{bindir}:{os.environ['PATH']}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (repo / "e2e/test-results").exists()
    logs = list((repo / "e2e/logs").glob("verify-*/stack.log"))
    assert len(logs) == 1
    assert logs[0].read_text() == "collected\n"
    assert logs[0].with_name("ps.txt").read_text() == "collected\n"


def test_e2e_installs_when_node_modules_exists_but_the_browser_does_not(repo):
    # A run that died between `npm ci` and the browser download leaves
    # node_modules behind. Checking only for node_modules then skipped the
    # install forever, and every journey failed with "Executable doesn't exist".
    bindir = repo / "bin"
    bindir.mkdir()
    calls = repo / "calls.txt"
    for name, body in {
        "docker": "true\n",
        "node": "exit 1\n",                    # the browser is not there
        "npm": f'echo "npm $*" >> {calls}\n',
        "npx": f'echo "npx $*" >> {calls}\n',
    }.items():
        path = bindir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    scripts = repo / "e2e/scripts"
    scripts.mkdir(parents=True)
    for name in ("up.sh", "down.sh"):
        path = scripts / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    (repo / "e2e/node_modules").mkdir()
    result = verify(repo, "e2e", PATH=f"{bindir}:{os.environ['PATH']}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS  e2e install" in result.stdout
    assert "npx playwright install chromium" in calls.read_text()

# ── PASS means tests ran ────────────────────────────────────────────────────


def fake_python(repo, summary, rc=0):
    """An interpreter whose `-c` checks succeed and whose pytest prints
    `summary` — enough to drive the verifier's reading of a run."""
    path = repo / "fake-python"
    path.write_text(
        "#!/bin/sh\n"
        '[ "$1" = "-c" ] && exit 0\n'
        f"echo '{summary}'\n"
        f"exit {rc}\n")
    path.chmod(0o755)
    return str(path)


def test_a_suite_that_skipped_everything_is_a_skip_not_a_pass(repo):
    (repo / "services/nvr/tests").mkdir(parents=True)
    python = fake_python(repo, "SKIPPED [3] tests/x_db.py: set X_TEST_DB\n3 skipped in 0.1s")
    result = verify(repo, "service", "nvr", PYTHON=python)
    assert result.returncode == 0, result.stdout
    assert "SKIP  service nvr" in result.stdout
    assert "nothing ran: 3 skipped" in result.stdout
    assert "PASS  service nvr" not in result.stdout


def test_a_pass_says_how_much_ran_and_how_much_was_skipped(repo):
    (repo / "services/nvr/tests").mkdir(parents=True)
    python = fake_python(repo, "12 passed, 4 skipped in 0.3s")
    result = verify(repo, "service", "nvr", PYTHON=python)
    assert result.returncode == 0
    assert "PASS  service nvr" in result.stdout
    assert "12 passed, 4 skipped" in result.stdout


def test_a_failing_suite_still_fails_whatever_it_printed(repo):
    (repo / "services/nvr/tests").mkdir(parents=True)
    python = fake_python(repo, "1 failed, 9 passed in 0.3s", rc=1)
    result = verify(repo, "service", "nvr", PYTHON=python)
    assert result.returncode != 0
    assert "FAIL  service nvr" in result.stdout


# ── db mode ─────────────────────────────────────────────────────────────────


def _db_suite(repo, svc="camera-mgmt"):
    tests = repo / f"services/{svc}/tests"
    tests.mkdir(parents=True)
    (tests / "test_x_db.py").write_text('import os\nDB = os.environ.get("X_TEST_DB")\n')


def test_db_mode_without_its_python_dependencies_fails(repo):
    _db_suite(repo)
    python = repo / "python-without-asyncpg"
    python.write_text('#!/bin/sh\n[ "$1" != "-c" ]\n')
    python.chmod(0o755)
    result = verify(repo, "db", PYTHON=str(python))
    assert result.returncode != 0
    assert "needs pytest, asyncpg and alembic" in result.stdout


def test_db_mode_with_no_server_and_no_docker_fails(repo):
    _db_suite(repo)
    bindir = repo / "bin"
    bindir.mkdir()
    for tool in ("dirname", "basename", "ls", "mktemp", "rm", "tee", "grep", "sort"):
        (bindir / tool).symlink_to(shutil.which(tool))
    python = fake_python(repo, "1 passed")
    env = {k: v for k, v in os.environ.items() if k != "PG_TEST_ADMIN_URL"}
    result = subprocess.run(
        ["/bin/bash", str(repo / "scripts/verify.sh"), "db"], cwd=repo,
        env={**env, "BASE": "production", "PATH": str(bindir), "PYTHON": python},
        capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert "docker not available (or set PG_TEST_ADMIN_URL)" in result.stdout


def test_db_mode_with_no_suites_is_a_reported_skip(repo):
    result = verify(repo, "db", PYTHON=fake_python(repo, "1 passed"))
    assert result.returncode == 0
    assert "SKIP  db" in result.stdout


def test_a_changed_service_with_db_suites_plans_them(repo):
    _db_suite(repo)
    result = verify(repo, "--list")
    assert result.returncode == 0, result.stderr
    assert "db       : camera-mgmt" in result.stdout


def test_strict_mode_turns_a_skip_into_a_failure(repo):
    (repo / "services/nvr/tests").mkdir(parents=True)
    python = fake_python(repo, "3 skipped in 0.1s")
    result = verify(repo, "service", "nvr", PYTHON=python, STRICT="1")
    assert result.returncode != 0
    assert "SKIP  service nvr" in result.stdout
    assert "RESULT: FAIL (STRICT=1" in result.stdout


def test_static_mode_reports_the_configuration_reference_on_its_own_line(repo):
    shutil.copy2(ROOT / "scripts/config_reference.py", repo / "scripts/config_reference.py")
    result = verify(repo, "static", PYTHON=sys.executable)
    assert re.search(r"(PASS|FAIL)  config reference", result.stdout), result.stdout


def test_a_config_change_plans_the_static_checks(repo):
    config = repo / "services/camera-mgmt/backend/config.py"
    config.parent.mkdir(parents=True)
    config.write_text("# changed\n")
    result = verify(repo, "--list")
    assert result.returncode == 0, result.stderr
    assert re.search(r"static\s*:\s*yes", result.stdout), result.stdout


# ── lint mode ───────────────────────────────────────────────────────────────


def test_lint_without_its_linters_fails(repo):
    # A lint run that could not lint must not read as a clean tree.
    bindir = repo / "bin"
    bindir.mkdir()
    (bindir / "dirname").symlink_to(shutil.which("dirname"))
    python = fake_python(repo, "No module named ruff", rc=1)
    result = verify(repo, "lint", PYTHON=python, PATH=str(bindir))
    assert result.returncode != 0
    assert "FAIL  python lint" in result.stdout
    assert "ruff not installed" in result.stdout
    assert "FAIL  shell lint" in result.stdout
    assert "shellcheck not installed" in result.stdout
    assert "tests/requirements-lint.txt" in result.stdout


def test_lint_runs_ruff_and_shellcheck_over_the_tracked_scripts(repo):
    # shellcheck-py installs beside the interpreter, off PATH; the fake stands
    # there and records what it was asked to check.
    python = fake_python(repo, "All checks passed!")
    seen = repo / "shellcheck-args"
    fake = repo / "shellcheck"
    fake.write_text(f'#!/bin/sh\necho "$@" > "{seen}"\n')
    fake.chmod(0o755)
    (repo / "vms").write_text("#!/usr/bin/env bash\n")
    (repo / "notes.txt").write_text("not a script\n")
    git(repo, "add", "vms", "notes.txt")
    bindir = repo / "bin"
    bindir.mkdir()
    for tool in ("dirname", "git"):
        (bindir / tool).symlink_to(shutil.which(tool))
    result = verify(repo, "lint", PYTHON=python, PATH=str(bindir))
    assert result.returncode == 0, result.stdout
    assert "PASS  python lint" in result.stdout
    assert "PASS  shell lint" in result.stdout
    assert seen.read_text().split() == ["-S", "warning", "scripts/verify.sh", "vms"]


def test_a_failing_linter_fails_the_run(repo):
    python = fake_python(repo, "F821 Undefined name", rc=1)
    # `-m ruff --version` must succeed for ruff to count as installed.
    Path(python).write_text(
        "#!/bin/sh\n"
        '[ "$1" = "-c" ] && exit 0\n'
        '[ "$3" = "--version" ] && exit 0\n'
        "echo 'F821 Undefined name'\nexit 1\n")
    result = verify(repo, "lint", PYTHON=python)
    assert result.returncode != 0
    assert "FAIL  python lint" in result.stdout


@pytest.mark.parametrize("path,expected", [
    ("services/nvr/storage/index.py", "yes"),
    ("deploy/mosquitto/entrypoint.sh", "yes"),
    ("ruff.toml", "yes"),
    ("frontend-react/src/main.tsx", "no"),
])
def test_quick_mode_plans_lint_by_file_type(repo, path, expected):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# changed\n")
    result = verify(repo, "--list")
    assert result.returncode == 0, result.stderr
    assert f"lint     : {expected}" in result.stdout


# ── Which journeys a change needs ───────────────────────────────────────────


@pytest.mark.parametrize("path,expected", [
    ("services/nvr/storage/index.py", "j6-recording j7-playback"),
    ("frontend-react/src/pages/quality/QualityPage.tsx", "j11-quality-review"),
    ("services/camera-mgmt/backend/services/events/ai_events.py", "j10-ai-opt-in j11-quality-review"),
    ("services/camera-mgmt/backend/services/events/entry_exit.py", "j10-ai-opt-in j11-quality-review"),
    ("services/camera-mgmt/backend/services/quality/quality_review.py", "j11-quality-review"),
    ("services/camera-mgmt/backend/services/quality/image_label.py", "j11-quality-review"),
    ("services/camera-mgmt/backend/services/search/search_scope.py",
     "j8-search-isolation j10-ai-opt-in j3-onboarding j4-camera-status j9-camera-deletion"),
    ("services/camera-mgmt/backend/services/analytics/detection_engine.py",
     "j8-search-isolation j10-ai-opt-in j11-quality-review j3-onboarding j4-camera-status j9-camera-deletion"),
    ("services/camera-mgmt/backend/services/onvif/onvif_probe.py", "j3-onboarding j4-camera-status j9-camera-deletion"),
    ("services/camera-mgmt/backend/services/discovery/scan_manager.py", "j3-onboarding j4-camera-status j9-camera-deletion"),
    ("services/camera-mgmt/backend/services/ptz/ptz_control.py", "j3-onboarding j4-camera-status j9-camera-deletion"),
    ("services/camera-mgmt/backend/services/annotations/annotation_store.py", "j11-quality-review"),
    ("services/camera-mgmt/backend/routers/camera_analytics.py",
     "j12-analytics-stale-save j3-onboarding j4-camera-status j9-camera-deletion"),
    ("services/camera-mgmt/backend/services/analytics/analytics_revision.py",
     "j12-analytics-stale-save j3-onboarding j4-camera-status j9-camera-deletion"),
    ("frontend-react/src/pages/config/analytics/analyticsTarget.ts", "j12-analytics-stale-save j1-login"),
    ("frontend-react/src/pages/config/tabs/AnalyticsTab.tsx", "j12-analytics-stale-save j1-login"),
    ("e2e/tests/j5-live-view.spec.ts", "j5-live-view"),
    ("e2e/support/api.ts", "all"),
    ("services/camera-mgmt/migrations/versions/999_x.py", "all"),
    ("services/camera-mgmt/tests/test_x.py", "none"),
    ("frontend-react/src/pages/live/LivePage.test.tsx", "none"),
    ("README.md", "none"),
])
def test_the_e2e_plan_maps_a_change_to_its_journeys(repo, path, expected):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# changed\n")
    result = verify(repo, "e2e-plan")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


def test_the_e2e_plan_fails_without_a_baseline(repo):
    result = verify(repo, "e2e-plan", BASE="missing-base")
    assert result.returncode != 0


def test_every_journey_is_reachable_from_the_e2e_plan():
    """A journey no path maps to runs only nightly, never on the PR that
    breaks it. Adding a spec means adding its paths to plan_e2e()."""
    plan = (ROOT / "scripts/verify.sh").read_text()
    body = plan[plan.index("plan_e2e() {"):plan.index("print_plan() {")]
    missing = [spec.name for spec in sorted((ROOT / "e2e/tests").glob("*.spec.ts"))
               if spec.name.removesuffix(".spec.ts") not in body]
    assert not missing, (
        f"not named in plan_e2e() in scripts/verify.sh: {missing} — map the "
        "product paths each one exercises, so a PR touching them runs it")


def test_every_path_the_e2e_plan_names_exists():
    """A pattern naming a moved or deleted file matches nothing, so changes to
    the file's new home quietly fall through to a broader rule and its journey
    stops running on the PRs that touch it. A glob pattern is checked as far
    as the directory holding its first wildcard."""
    plan = (ROOT / "scripts/verify.sh").read_text()
    body = plan[plan.index("plan_e2e() {"):plan.index("print_plan() {")]
    patterns = set(re.findall(r"\b(?:services|frontend-react)/[\w./*-]+", body))
    missing = [p for p in sorted(patterns)
               if not (ROOT / p.split("*", 1)[0].rpartition("/")[0]
                       if "*" in p else ROOT / p).exists()]
    assert not missing, (
        f"plan_e2e() in scripts/verify.sh names paths that do not exist: "
        f"{missing} — update the pattern to the file's new path")
