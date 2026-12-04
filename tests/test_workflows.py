"""Shell that only fails on a real run, checked by reading the workflows.

Run (from the repo root): python -m pytest tests -q
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
# open-core.yml is private release machinery (.publicignore). The public tree
# runs these same tests without it, so a floor that counts workflows counts it
# only where it exists: it adds one pip-installing job with a virtualenv and
# one cancelling group. Hard-coded floors failed the first public CI run after
# the 2026-12-02 publish.
HAS_OPEN_CORE = (ROOT / ".github" / "workflows" / "open-core.yml").exists()


def run_steps():
    for path in WORKFLOWS:
        for job, spec in yaml.safe_load(path.read_text())["jobs"].items():
            for step in spec.get("steps", []):
                if "run" in step:
                    yield f"{path.name}:{job}:{step.get('name', '?')}", step["run"]


def test_no_pipefail_step_pipes_a_long_producer_into_head():
    # `producer | head -N` under `set -o pipefail`: head exits once it has its
    # lines, the producer dies of SIGPIPE (exit 141) and the step fails. It
    # passes while the output fits the pipe buffer, so it breaks only on the
    # large case. notices.yml's "Report drift" did exactly this on 2026-11-15:
    # a 225-line diff failed a step that only reports, and the regenerated
    # file was never uploaded.
    steps = list(run_steps())
    assert steps
    for where, script in steps:
        if "pipefail" not in script:
            continue
        code = "\n".join(ln.split(" #", 1)[0] for ln in script.splitlines()
                         if not ln.lstrip().startswith("#"))
        assert not re.search(r"\|\s*head\b", code), where


def test_the_cla_check_runs_in_the_public_repository_only():
    # The private repository has no cla-signatures branch and no signing
    # token, so the job fails there on every pull request. It must stay guarded
    # by the public repository's name, not by this one's: the file is published.
    job = yaml.safe_load((ROOT / ".github/workflows/cla.yml").read_text())["jobs"]["cla"]
    assert job.get("if") == (
        "github.repository == 'VariPhiGen/Intelligent-Video-Management-System'")


def test_release_notes_list_dependabot_last_and_drop_no_pull_request():
    # `gh release create --generate-notes` reads .github/release.yml. A pull
    # request matching no category is silently left out of the notes, so the
    # first category must catch everything but Dependabot's label, and the
    # last must catch that label.
    cats = yaml.safe_load((ROOT / ".github/release.yml").read_text())["changelog"]["categories"]
    assert cats[0]["labels"] == ["*"]
    assert cats[0]["exclude"]["labels"] == ["dependencies"]
    assert cats[-1]["labels"] == ["dependencies"]


def test_a_pushed_release_tag_and_only_a_tag_creates_its_release():
    # Pushing a vYYYY.MM.DD tag is the release decision; the workflow only
    # writes the Release page. Any other trigger would release without a tag.
    spec = yaml.safe_load((ROOT / ".github/workflows/tag-release.yml").read_text())
    assert spec[True] == {"push": {"tags": ["v*"]}}   # YAML 1.1 reads `on` as True
    assert spec["permissions"] == {"contents": "read"}
    assert spec["jobs"]["release"]["permissions"] == {"contents": "write"}


def test_the_tag_release_job_skips_the_public_repository():
    # The public repository has no pull requests to generate notes from and
    # tags v1.1.0-style names, which the job's name check rejects: pushing its
    # first release tag there would fail red. Public releases are written by
    # hand, so the job is skipped there, guarded by the public name as cla.yml.
    job = yaml.safe_load((ROOT / ".github/workflows/tag-release.yml").read_text())["jobs"]["release"]
    assert job.get("if") == (
        "github.repository != 'VariPhiGen/Intelligent-Video-Management-System'")


# ── where the jobs run ───────────────────────────────────────────────────────
# "WHERE IT RUNS" in tests.yml: the runner comes from the CI_RUNS_ON repository
# variable, so the private repository can move its jobs to self-hosted runners
# without the published workflows naming them.

RUNS_ON = ("${{ fromJSON((github.event.pull_request.head.repo.full_name || "
           "github.repository) == github.repository && vars.CI_RUNS_ON || "
           "'\"ubuntu-latest\"') }}")

# Jobs that must not follow the variable, and what they run on instead.
FIXED_RUNNERS = {
    # Public repository only; it has no self-hosted runners.
    ("cla.yml", "cla"): "ubuntu-latest",
    # Needs the warm model cache; guarded in test_e2e_isolation.py.
    ("e2e.yml", "journeys"): ["self-hosted", "linux", "x64", "cpu"],
}


def jobs():
    for path in WORKFLOWS:
        for name, spec in yaml.safe_load(path.read_text())["jobs"].items():
            yield path.name, name, spec


def test_every_job_takes_its_runner_from_the_variable_or_is_a_named_exception():
    # One expression, character for character. It carries two rules that a
    # hand-edited copy would lose: unset means hosted (the public repository
    # has no such variable), and a fork's pull request is always hosted.
    seen = set()
    for wf, name, spec in jobs():
        want = FIXED_RUNNERS.get((wf, name), RUNS_ON)
        assert spec["runs-on"] == want, f"{wf}:{name}"
        seen.add((wf, name))
    assert set(FIXED_RUNNERS) <= seen, "FIXED_RUNNERS names a job that is gone"


def test_no_service_container_claims_a_fixed_host_port():
    # "5432:5432" on a self-hosted box collides with whatever already listens
    # there, or binds beside a live database. A bare container port lets Docker
    # choose; the job reads it back from job.services.<name>.ports.
    found = 0
    for wf, name, spec in jobs():
        for svc, cfg in (spec.get("services") or {}).items():
            for port in cfg.get("ports") or []:
                found += 1
                assert ":" not in str(port), f"{wf}:{name}:{svc} publishes {port}"
    assert found, "no service ports found; update this test"


def test_python_dependency_cache_transfers_are_hosted_only():
    # Persistent runners already keep pip's local download/wheel cache. Restoring
    # and saving that directory through Actions can transfer gigabytes per job.
    # Inspect steps regardless of runs-on: CI_RUNS_ON can change without a PR.
    expected = "${{ runner.environment == 'github-hosted' && 'pip' || '' }}"
    cached = 0
    for path in sorted((ROOT / ".github/workflows").iterdir()):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        for name, spec in yaml.safe_load(path.read_text())["jobs"].items():
            for step in spec.get("steps", []):
                if not step.get("uses", "").startswith("actions/setup-python@"):
                    continue
                cache = step.get("with", {}).get("cache")
                if cache in (None, ""):
                    continue  # No remote dependency cache requested.
                cached += 1
                assert cache == expected, f"{path.name}:{name}: unguarded Python cache {cache!r}"
    assert cached, "hosted jobs should retain dependency caching"


# ── concurrency ──────────────────────────────────────────────────────────────

def test_no_concurrency_group_is_one_fixed_name_for_the_repository():
    # GitHub keeps one running and one pending run per group, and a newer
    # pending run replaces the older. e2e.yml's fixed `e2e-appliance` group
    # therefore dropped the E2E run of whichever PR was waiting in the middle
    # (#241, twice), with nothing shown on the PR.
    groups = {}
    for path in WORKFLOWS:
        conc = yaml.safe_load(path.read_text()).get("concurrency")
        if conc:
            groups[path.name] = conc["group"]
    assert "e2e.yml" in groups
    for wf, group in groups.items():
        assert "${{" in group, f"{wf}: fixed group {group!r}"
    e2e = yaml.safe_load((ROOT / ".github/workflows/e2e.yml").read_text())
    assert "github.event.pull_request.number" in e2e["concurrency"]["group"]
    assert "github.run_id" in e2e["concurrency"]["group"]
    # Killing a run mid-journey leaves its containers behind.
    assert e2e["concurrency"]["cancel-in-progress"] is False


# ── a dropped E2E run must show as a failed check ───────────────────────────

E2E_JOBS = yaml.safe_load((ROOT / ".github/workflows/e2e.yml").read_text())["jobs"]


def test_the_e2e_guard_expects_journeys_exactly_when_journeys_would_run():
    # A copy of `journeys`' condition that drifts would either fail every PR
    # that needs no journey, or pass one whose journeys silently did not run.
    guard = E2E_JOBS["finished"]
    assert guard["if"] == "always()"
    assert set(guard["needs"]) == {"plan", "journeys"}
    expected = guard["steps"][0]["env"]["EXPECTED"]
    assert " ".join(expected.split()) == "${{ " + " ".join(E2E_JOBS["journeys"]["if"].split()) + " }}"


@pytest.mark.parametrize("plan, journeys, expected, ok", [
    ("success", "success", "true", True),
    ("success", "skipped", "false", True),     # plan "none", a draft, a fork
    ("success", "cancelled", "true", False),   # the #241 case
    ("success", "skipped", "true", False),     # due, never ran
    ("success", "failure", "true", False),
    ("failure", "skipped", "false", False),    # no plan, no verdict
    ("cancelled", "skipped", "false", False),
])
def test_the_e2e_guard_fails_when_planned_journeys_did_not_pass(plan, journeys, expected, ok):
    script = E2E_JOBS["finished"]["steps"][0]["run"]
    env = {"PATH": os.environ["PATH"], "PLAN": plan, "JOURNEYS": journeys, "EXPECTED": expected}
    result = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True)
    assert (result.returncode == 0) is ok, result.stdout + result.stderr


def test_a_job_that_pip_installs_does_so_into_its_own_virtualenv():
    # setup-python's interpreter lives in the runner's tool cache, which a
    # self-hosted runner keeps. Without a virtualenv the `topology` job would
    # inherit camera-mgmt's packages and the `lean` jobs would stop skipping
    # what they are meant to skip.
    checked = 0
    for wf, name, spec in jobs():
        if spec["runs-on"] != RUNS_ON:
            continue
        runs = [s.get("run", "") for s in spec.get("steps", [])]
        # A `docker run` step installs into a container that is then removed.
        first_pip = next((i for i, r in enumerate(runs)
                          if "pip install" in r and "docker run --rm" not in r), None)
        if first_pip is None:
            continue
        checked += 1
        venv = next((i for i, r in enumerate(runs)
                     if 'python -m venv "${RUNNER_TEMP}/venv"' in r
                     and '>> "${GITHUB_PATH}"' in r), None)
        assert venv is not None and venv < first_pip, f"{wf}:{name}"
    assert checked >= 7 + HAS_OPEN_CORE


def test_every_virtualenv_step_first_runs_the_weekly_pip_cache_purge():
    # A self-hosted runner keeps pip's cache on its disk and pip never trims it.
    # No scheduled job can reach every runner (most share the one `cpu` label),
    # so each Python job runs the purge; it acts at most once a week per runner.
    steps = [(where, run) for where, run in run_steps()
             if 'python -m venv "${RUNNER_TEMP}/venv"' in run]
    assert len(steps) >= 7 + HAS_OPEN_CORE
    for where, run in steps:
        assert run.index("scripts/ci/purge-pip-cache.sh") < run.index("python -m venv"), where


PURGE = ROOT / "scripts/ci/purge-pip-cache.sh"


def _purge(tmp_path, environment="self-hosted"):
    cache = tmp_path / "pip-cache"
    env = {**os.environ, "PIP_CACHE_DIR": str(cache), "PYTHON": sys.executable,
           "RUNNER_ENVIRONMENT": environment, "HOME": str(tmp_path)}
    env.pop("PIP_NO_CACHE_DIR", None)
    result = subprocess.run(["bash", str(PURGE)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return cache, result.stdout


def _wheel(cache):
    wheel = cache / "wheels" / "x.whl"
    wheel.parent.mkdir(parents=True, exist_ok=True)
    wheel.write_text("")
    return wheel


@pytest.mark.parametrize("stamp_age_days, purged", [(None, True), (1, False), (8, True)])
def test_the_pip_cache_is_emptied_when_the_last_purge_is_a_week_old(
        tmp_path, stamp_age_days, purged):
    cache = tmp_path / "pip-cache"
    wheel = _wheel(cache)
    if stamp_age_days is not None:
        stamp = cache / ".purged"
        stamp.touch()
        old = time.time() - stamp_age_days * 86400
        os.utime(stamp, (old, old))
    _, out = _purge(tmp_path)
    assert wheel.exists() is not purged, out
    assert (cache / ".purged").exists()


def test_the_pip_cache_purge_leaves_a_github_hosted_runner_alone(tmp_path):
    wheel = _wheel(tmp_path / "pip-cache")
    _purge(tmp_path, environment="github-hosted")
    assert wheel.exists()


def test_full_deps_installs_the_suites_tools_from_requirements_test(tmp_path):
    # The service's requirements carry no test tooling. smartsearch's API tests
    # need httpx for TestClient; it used to come with huggingface-hub, which
    # moved to httpx2 in 2.x, and the weekly job failed at import. Runs the
    # step's own selection against the real file, minus the pip calls.
    tests_yml = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    step = next(s for s in tests_yml["jobs"]["full-deps"]["steps"]
                if s.get("name") == "Install the service's real requirements")
    script = "\n".join(ln for ln in step["run"].splitlines()
                       if not ln.startswith("python -m pip"))
    result = subprocess.run(["bash", "-e", "-c", script], cwd=ROOT, capture_output=True,
                            text=True, env={"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path)})
    assert result.returncode == 0, result.stdout + result.stderr
    picked = (tmp_path / "test-tools.txt").read_text().split()
    assert sorted(re.split(r"[<>=]", p, 1)[0] for p in picked) == ["httpx", "pytest", "pytest-asyncio"]
    # Only the tools: the service's own requirements decide everything else.
    assert "-r tests/requirements-test.txt" not in step["run"]


def test_the_nvr_suite_runs_against_the_ffmpeg_that_ships():
    # Its clip, HLS and snapshot tests run the real ffmpeg and skip without
    # one, so on a runner's own ffmpeg the result depended on the box: too old
    # failed (no -fps_mode before 5.1), absent passed by skipping. The job
    # builds services/nvr and tests inside it.
    spec = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())["jobs"]
    pinned = [leg["service"] for leg in spec["pinned"]["strategy"]["matrix"]["include"]]
    assert "nvr" not in pinned
    runs = "\n".join(s.get("run", "") for s in spec["nvr"]["steps"])
    assert 'docker build -q -t "${IMAGE}" services/nvr' in runs
    assert "python -m pytest tests" in runs
    # Never the appliance's own tag, and nothing written into the workspace.
    assert spec["nvr"]["env"]["IMAGE"].startswith("nvr-ci:${{ github.run_id }}")
    assert "variphi-vms" not in runs
    assert "/src:ro" in runs


def test_the_notices_build_never_uses_the_appliances_image_tags():
    # variphi-vms-* are the tags a deployed appliance runs. The job builds all
    # eight shipped images, on a self-hosted box that may also host a VMS, so it
    # builds under a prefix of its own run, hands that prefix to gen-notice.sh,
    # and removes the images afterwards whatever happened.
    spec = yaml.safe_load((ROOT / ".github/workflows/notices.yml").read_text())
    verify = spec["jobs"]["verify"]
    prefix = verify["env"]["IMAGE_PREFIX"]
    assert prefix.startswith("notices-ci-${{ github.run_id }}"), prefix
    runs = "\n".join(s.get("run", "") for s in verify["steps"])
    assert "variphi-vms" not in runs
    assert runs.count('docker build -t "${IMAGE_PREFIX}') == 8
    cleanup = verify["steps"][-1]
    assert cleanup.get("if") == "always()"
    assert 'docker rmi "${IMAGE_PREFIX}' in cleanup["run"]


def test_gen_notice_reads_the_images_through_its_prefix():
    # The workflow builds each SERVICES entry under IMAGE_PREFIX; the
    # generator must read the same names, or it refuses for missing images.
    script = (ROOT / "scripts/gen-notice.sh").read_text()
    assert 'IMAGE_PREFIX="${IMAGE_PREFIX:-variphi-vms-}"' in script
    assert 'IMAGES=("${SERVICES[@]/#/${IMAGE_PREFIX}}")' in script
    services = re.search(r"^SERVICES=\((.*?)^\)", script, re.M | re.S).group(1)
    names = [ln.split("#", 1)[0].strip() for ln in services.splitlines()]
    names = [n for n in names if n]
    spec = yaml.safe_load((ROOT / ".github/workflows/notices.yml").read_text())
    runs = "\n".join(s.get("run", "") for s in spec["jobs"]["verify"]["steps"])
    # [\w-]: mqtt-modbus and device-gateway are hyphenated; \w alone dropped
    # them from `built` and the comparison failed for the wrong reason.
    built = re.findall(r'docker build -t "\$\{IMAGE_PREFIX\}([\w-]+)"', runs)
    assert sorted(built) == sorted(names)


def test_a_cancelling_group_never_lets_one_kind_of_run_cancel_another():
    # With `cancel-in-progress: true`, a newer run cancels the older one in
    # its group. Keyed on the ref alone, the weekly schedule cancelled the
    # push run for a merge into production (2026-11-17), and as the schedule
    # runs only full-deps, that merge got no test result. The event goes in
    # the key, so only a newer run of the same kind supersedes.
    checked = 0
    for path in WORKFLOWS:
        group = yaml.safe_load(path.read_text()).get("concurrency") or {}
        if not group.get("cancel-in-progress"):
            continue
        checked += 1
        assert "github.event_name" in group["group"], path.name
    assert checked >= 1 + HAS_OPEN_CORE


def _shared_sync_paths() -> list[str]:
    spec = yaml.safe_load((ROOT / ".github" / "workflows" / "shared-sync.yml").read_text())
    # PyYAML reads the bare key `on` as the boolean True.
    trigger = spec.get("on") or spec.get(True)
    return trigger["pull_request"]["paths"]


def _github_path_filter(pattern: str) -> re.Pattern:
    # GitHub's filter globs: `**` crosses directories, `*` and `?` do not.
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def test_shared_sync_runs_for_every_file_the_sync_manages():
    # The drift check only helps on PRs that start it. Its path filter listed
    # the copies but not the motion module's SOURCE, so a PR that edited
    # services/motion/detector/motion_core.py without re-syncing never ran it,
    # and each copy's golden tests still passed because the copies had not
    # changed. Every source and every copy must reach the filter.
    import importlib.util
    spec = importlib.util.spec_from_file_location("sync_shared", ROOT / "scripts" / "sync_shared.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    filters = [_github_path_filter(p) for p in _shared_sync_paths()]
    managed = [p for src, dests in sync.ARTIFACTS for p in (src, *dests)]
    assert managed
    for path in managed:
        rel = path.relative_to(ROOT).as_posix()
        assert any(f.match(rel) for f in filters), f"shared-sync.yml does not trigger on {rel}"


def test_every_literal_shared_sync_path_exists():
    # A filter entry naming a file that is gone matches nothing, and reads as
    # coverage that is not there (services/smartsearch/index/canonical_motion.py
    # stayed listed after the module moved).
    literals = [p for p in _shared_sync_paths() if not any(c in p for c in "*?[")]
    assert literals
    for rel in literals:
        assert (ROOT / rel).is_file(), f"shared-sync.yml lists {rel}, which does not exist"


# ── docs-only pull requests skip the service suites ─────────────────────────

TESTS_JOBS = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())["jobs"]
DOCS_ONLY_SKIPS = {"pinned", "nvr", "postgres", "stdlib", "lean", "frontend"}


def test_only_the_service_suites_wait_on_the_docs_only_check():
    # The cheap repo-wide checks must run on every pull request: tests/ reads
    # docs, and the ledger reads TESTING.md. A suite that does not wait on
    # `changes` would simply run, so the set is checked both ways.
    gated = {name for name, spec in TESTS_JOBS.items() if spec.get("needs") == "changes"}
    assert gated == DOCS_ONLY_SKIPS
    for name in gated:
        assert TESTS_JOBS[name]["if"] == (
            "github.event_name != 'schedule' && needs.changes.outputs.docs_only != 'true'")
    for name in ("topology", "ledger", "lint"):
        assert "docs_only" not in TESTS_JOBS[name]["if"]


def _classify(tmp_path, event, changed):
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    (repo / "seed").write_text("x")
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "base"], check=True)
    for name in changed:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("changed")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "head", "--allow-empty"], check=True)
    out = tmp_path / "out"
    script = TESTS_JOBS["changes"]["steps"][1]["run"]
    env = {"PATH": os.environ["PATH"], "EVENT": event,
           "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=env, check=True)
    return out.read_text().strip()


@pytest.mark.parametrize("event, changed, expected", [
    ("pull_request", ["README.md", "docs/guides/ptz.md", "docs/a/diagram.png"], "true"),
    ("pull_request", ["services/nvr/README.md"], "true"),
    ("pull_request", ["docs/guides/ptz.md", "services/nvr/main.py"], "false"),
    ("pull_request", ["frontend-react/src/App.tsx"], "false"),
    ("pull_request", ["notes.md.py"], "false"),          # a .md in the middle is not Markdown
    ("pull_request", ["mydocs/run.sh"], "false"),        # docs/ only at the root
    ("pull_request", [], "false"),                       # nothing to judge: run everything
    ("push", ["README.md"], "false"),                    # the merge run always runs everything
])
def test_a_pull_request_is_docs_only_when_every_changed_file_is_documentation(
        tmp_path, event, changed, expected):
    assert _classify(tmp_path, event, changed) == f"docs_only={expected}"
