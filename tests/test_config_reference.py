"""The generated configuration reference: complete, honest about defaults,
silent about secrets, and loud when it goes stale.

Each test runs the generator against a scratch copy of the files it reads, so
it says nothing about the committed docs/guides/configuration.md — CI's
`config_reference.py --check` covers that — and runs the same in the public
tree, which has no docs/guides at all.
"""
from __future__ import annotations

import ast
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/config_reference.py"
CONFIG = Path("services/camera-mgmt/backend/config.py")

_spec = importlib.util.spec_from_file_location("config_reference", SCRIPT)
ref = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ref)


@pytest.fixture
def tree(tmp_path):
    for rel in (CONFIG, Path("docker-compose.yml"), Path("docker-compose.bridge.yml")):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, tmp_path / rel)
    (tmp_path / "docs/guides").mkdir(parents=True)
    return tmp_path


def run(tree, *args):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(tree), *args],
                          capture_output=True, text=True, timeout=30)


def add_setting(tree, line):
    path = tree / CONFIG
    src = path.read_text()
    anchor = "    events_enabled: bool = True\n"
    assert anchor in src
    path.write_text(src.replace(anchor, anchor + line + "\n", 1))


def rows(text):
    return {m.group(1): line for line in text.splitlines()
            if (m := re.match(r"^\| `([A-Z0-9_]+)` \|", line))}


def settings_fields():
    cls = next(n for n in ast.parse((ROOT / CONFIG).read_text()).body
               if isinstance(n, ast.ClassDef) and n.name == "Settings")
    return [s.target.id for s in cls.body if isinstance(s, ast.AnnAssign)]


def test_every_setting_appears_exactly_once(tree):
    text, _ = ref.build(tree)
    listed = [m.group(1) for line in text.splitlines()
              if (m := re.match(r"^\| `([A-Z0-9_]+)` \|", line))]
    assert sorted(listed) == sorted(f.upper() for f in settings_fields())
    assert len(listed) == len(set(listed))


def test_rows_show_bounds_defaults_and_where_compose_differs(tree):
    r = rows(ref.build(tree)[0])
    assert "(≥ 1, ≤ 365)" in r["EVENTS_RETENTION_DAYS"]
    assert "| `7` |" in r["EVENTS_RETENTION_DAYS"]
    assert "from `.env` (docker-compose.yml)" in r["EVENTS_RETENTION_DAYS"]
    assert "compose default" not in r["EVENTS_RETENTION_DAYS"]        # same as the code
    # The appliance runs Postgres on 5433, not the code's 5432.
    assert "127.0.0.1:5432" in r["DATABASE_URL"] and "compose default" in r["DATABASE_URL"]
    assert "127.0.0.1:5433" in r["DATABASE_URL"]
    # Empty in code, a real URL in compose.
    assert "| empty |" in r["OIDC_JWKS_URL"] and "/protocol/openid-connect/certs" in r["OIDC_JWKS_URL"]
    # The bridge overlay fixes the value instead of forwarding it.
    assert "set by docker-compose.bridge.yml" in r["NVR_API_URL"]


def test_secret_defaults_are_never_written(tree):
    add_setting(tree, '    vendor_portal_password: str = "hunter2-in-code"')
    add_setting(tree, '    vendor_api_key: str = Field(default="k-in-code", description="A key.")')
    compose = tree / "docker-compose.yml"
    compose.write_text(compose.read_text().replace(
        "      DATABASE_URL:", "      VENDOR_PORTAL_PASSWORD: ${VENDOR_PORTAL_PASSWORD:-hunter2-in-compose}\n"
                            "      DATABASE_URL:", 1))
    text, _ = ref.build(tree)
    r = rows(text)
    for leaked in ("hunter2-in-code", "k-in-code", "hunter2-in-compose", "rtsp_secret"):
        assert leaked not in text
    assert "secret, not shown" in r["VENDOR_PORTAL_PASSWORD"]
    assert "secret, not shown" in r["VENDOR_API_KEY"]
    # Every secret-named setting in the real config, too.
    for name in settings_fields():
        if ref.SECRET_PATTERN.search(name):
            assert "secret, not shown" in r[name.upper()], name


def test_a_password_inside_a_url_is_redacted():
    assert ref.redact("postgresql://rtsp:hunter2@db:5432/x") == "postgresql://rtsp:***@db:5432/x"
    assert ref.redact("pg://${POSTGRES_USER:-rtsp}:${POSTGRES_PASSWORD:-hunter2}@db/x") \
        == "pg://${POSTGRES_USER:-rtsp}:${POSTGRES_PASSWORD}@db/x"
    assert ref.redact("http://127.0.0.1:8085/realms") == "http://127.0.0.1:8085/realms"


def test_check_fails_when_stale_and_passes_after_write(tree):
    assert run(tree, "--write").returncode == 0
    assert run(tree, "--check").returncode == 0
    add_setting(tree, '    fresh_knob: int = Field(default=3, description="A new knob.")')
    stale = run(tree, "--check")
    assert stale.returncode == 1 and "config_reference.py --write" in stale.stderr
    assert run(tree, "--write").returncode == 0
    assert run(tree, "--check").returncode == 0
    assert "`FRESH_KNOB`" in (tree / "docs/guides/configuration.md").read_text()


def test_a_new_setting_without_a_description_fails(tree):
    add_setting(tree, "    silent_knob: int = 3")
    result = run(tree, "--write")
    assert result.returncode == 1
    assert "silent_knob: no description" in result.stderr


def test_a_comment_above_counts_as_a_description(tree):
    add_setting(tree, "    # How loud the knob is.\n    commented_knob: int = 3")
    assert run(tree, "--write").returncode == 0
    assert "How loud the knob is." in rows((tree / "docs/guides/configuration.md").read_text())["COMMENTED_KNOB"]


def test_the_grandfathered_list_only_shrinks(tree):
    path = tree / CONFIG
    src = path.read_text()
    assert "    rtsp_port: int = Field(default=8654)\n" in src
    path.write_text(src.replace("    rtsp_port: int = Field(default=8654)\n",
                                "    rtsp_port: int = Field(default=8654, description=\"RTSP port.\")\n"))
    result = run(tree, "--write")
    assert result.returncode == 1 and "remove it from UNDESCRIBED" in result.stderr


def test_an_unreadable_compose_block_fails_rather_than_dropping_the_column(tree):
    compose = tree / "docker-compose.yml"
    compose.write_text(compose.read_text().replace("      DATABASE_URL:", "      - DATABASE_URL=x\n      DATABASE_URL:", 1))
    result = run(tree, "--check")
    assert result.returncode == 1 and "cannot read" in result.stderr


def test_a_tree_without_the_private_guides_has_nothing_to_check(tree):
    shutil.rmtree(tree / "docs/guides")
    result = run(tree, "--check")
    assert result.returncode == 0 and "public build" in result.stdout
