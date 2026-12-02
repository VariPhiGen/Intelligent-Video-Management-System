#!/usr/bin/env python3
"""config_reference.py — generate the camera-mgmt configuration reference.

camera-mgmt has over a hundred settings, and most of them were written down
nowhere but `config.py`. A hand-kept table would go stale the first time
someone added one, so — like coverage_ledger.py — this script holds the
facts and the document is its output. See
docs/features/configuration-reference.md for the decisions behind it.

    python scripts/config_reference.py            # markdown to stdout
    python scripts/config_reference.py --write    # rewrite docs/guides/configuration.md
    python scripts/config_reference.py --check    # exit 1 if that file is stale

Sources, read as text so this needs no dependencies (the CI job installs none):

  services/camera-mgmt/backend/config.py   parsed with `ast`, never imported:
      importing it would read the environment and .env, and the reference
      must describe the defaults, not this machine's values.
  docker-compose.yml, docker-compose.bridge.yml   the api service's
      `environment:` block. The api has no env_file, so a setting reaches the
      container only if this block names it.

Descriptions come from `Field(description=...)`, else the comment block directly
above the field, else its trailing comment. None is invented. A setting with no
description fails --check unless it is listed in UNDESCRIBED, a list that may
only shrink: describing a listed setting, or removing one, also fails until it
is taken off the list.

Defaults of secret settings (SECRET_PATTERN, plus SECRETS) are never printed,
neither the code default nor the compose one. They are visible in the code, but
a reference page is what people copy from.

docs/guides/ is private and absent from the public open-core tree; there the
reference does not exist by design, and the script says so and exits 0.
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
from pathlib import Path

CONFIG = Path("services/camera-mgmt/backend/config.py")
COMPOSE = (Path("docker-compose.yml"), Path("docker-compose.bridge.yml"))
OUTPUT = Path("docs/guides/configuration.md")
SERVICE = "api"

SECRET_PATTERN = re.compile(r"password|secret|token|api_key|access_key")
# Secrets the pattern does not catch by name. Add here rather than widening the
# pattern into names that are not secrets.
SECRETS: frozenset[str] = frozenset()

# Settings that had no description when this check was introduced (2026-11-27).
# Remove a name once it is described; never add one — describe the new setting.
UNDESCRIBED = frozenset({
    "analytics_sync_enabled", "api_port", "aws_region", "aws_s3_prefix",
    "aws_secret_access_key", "database_url", "deepstream_api_url",
    "discovery_onvif_ports", "discovery_onvif_timeout", "discovery_rtsp_timeout",
    "discovery_tcp_timeout", "discovery_wsdiscovery_timeout",
    "events_deployment_id", "events_enabled", "events_feed_enabled",
    "events_include_plates", "events_lease_s", "events_media_spool_mb",
    "events_public_base_url", "events_retention_days", "events_router_interval_s",
    "events_sender_interval_s", "frames_sync_enabled", "heatmap_s3_access_key",
    "heatmap_s3_bucket", "heatmap_s3_secret_key", "keycloak_admin_password",
    "keycloak_admin_user", "keycloak_realm", "log_level", "max_transcode_workers",
    "mediamtx_api_url", "motion_sync_enabled", "mqtt_password", "mqtt_topic_prefix",
    "mqtt_username", "nvr_default_retention_days", "redis_url", "rtsp_port",
    "smartsearch_sync_enabled", "timelapse_render_retention_days",
    "timelapse_tick_seconds", "webhook_driver_enabled",
})

# A password inside a URL (`scheme://user:password@host`), and the default of a
# secret-named variable inside a compose value (`${POSTGRES_PASSWORD:-x}`).
_URL_PASSWORD = re.compile(r"(://[^:/@\s$]+:)[^@/\s$]+(@)")
_SECRET_VAR_DEFAULT = re.compile(r"(\$\{([A-Z0-9_]+)):?-[^}]*\}")

_SECTION = re.compile(r"^\s*#\s*──\s*(.+?)\s*─")
_ENV_LINE = re.compile(r"^\s+([A-Z][A-Z0-9_]*):\s*(.*?)\s*$")


class ReferenceError(Exception):
    """The sources could not be read faithfully. Never write a partial file."""


# ── config.py ────────────────────────────────────────────────────────────────

def _comments(src: str) -> dict[int, str]:
    """line number → comment text, from the tokenizer (so '#' in strings is safe)."""
    out: dict[int, str] = {}
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            out[tok.start[0]] = tok.string.lstrip("#").strip()
    return out


def _field_call(value: ast.expr | None) -> ast.Call | None:
    if isinstance(value, ast.Call) and getattr(value.func, "id", getattr(value.func, "attr", "")) == "Field":
        return value
    return None


def _render_default(node: ast.expr | None) -> str:
    if node is None:
        return "required"
    try:
        value = ast.literal_eval(node)
    except ValueError:
        return f"`{ast.unparse(node)}`"
    if value is None:
        return "none"
    if isinstance(value, str):
        return f'`"{value}"`' if value else "empty"
    return f"`{value!r}`" if not isinstance(value, bool) else f"`{str(value).lower()}`"


def _plain_default(node: ast.expr | None) -> str | None:
    """The default as an environment string, for comparing with compose."""
    if node is None:
        return None
    try:
        value = ast.literal_eval(node)
    except ValueError:
        return None
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def read_settings(root: Path) -> list[dict]:
    path = root / CONFIG
    src = path.read_text()
    lines = src.splitlines()
    comments = _comments(src)
    tree = ast.parse(src)
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings"), None)
    if cls is None:
        raise ReferenceError(f"{CONFIG}: no `class Settings`")
    sections = [(i + 1, m.group(1)) for i, line in enumerate(lines) if (m := _SECTION.match(line))]

    settings = []
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            if names != ["model_config"]:
                raise ReferenceError(f"{CONFIG}:{stmt.lineno}: {names} has no type annotation, "
                                     "so it is not a setting; annotate it or move it out of Settings")
            continue
        if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
            continue
        name = stmt.target.id
        call = _field_call(stmt.value)
        kw = {k.arg: k.value for k in call.keywords} if call else {}
        if call:
            default = kw.get("default", call.args[0] if call.args else None)
            if "default_factory" in kw:
                default = kw["default_factory"]
        else:
            default = stmt.value

        description = ""
        if call and isinstance(kw.get("description"), ast.Constant):
            description = str(kw["description"].value)
        if not description:
            above, n = [], stmt.lineno - 1
            while n in comments and lines[n - 1].strip().startswith("#") and not _SECTION.match(lines[n - 1]):
                above.insert(0, comments[n])
                n -= 1
            description = " ".join(above)
        if not description:
            description = comments.get(stmt.end_lineno, "")

        bounds = []
        for key, sym in (("ge", "≥"), ("gt", ">"), ("le", "≤"), ("lt", "<")):
            if key in kw:
                bounds.append(f"{sym} {ast.unparse(kw[key])}")

        section = next((title for line, title in reversed(sections) if line < stmt.lineno), "General")
        settings.append({
            "name": name, "env": name.upper(), "section": section,
            "type": ast.unparse(stmt.annotation), "bounds": ", ".join(bounds),
            "default": _render_default(default), "plain_default": _plain_default(default),
            "secret": bool(SECRET_PATTERN.search(name)) or name in SECRETS,
            "description": " ".join(description.split()),
        })
    if not settings:
        raise ReferenceError(f"{CONFIG}: Settings has no fields")
    return settings


# ── compose ──────────────────────────────────────────────────────────────────

def read_compose_env(path: Path) -> dict[str, str]:
    """The `environment:` mapping of the api service, read line by line.

    Fails loudly on any shape it does not understand rather than guessing: a
    reference that silently lost the compose column would be wrong, not short.
    """
    lines = path.read_text().splitlines()
    try:
        start = lines.index(f"  {SERVICE}:")
    except ValueError:
        raise ReferenceError(f"{path}: no `{SERVICE}:` service") from None
    env: dict[str, str] = {}
    in_env = False
    for line in lines[start + 1:]:
        if line.strip() == "" or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= 2:
            break                                      # next service
        if indent == 4:
            in_env = line.strip().split(":")[0] == "environment"
            if in_env and line.strip() not in ("environment:", "environment: !override"):
                raise ReferenceError(f"{path}: `{SERVICE}.environment` is not a block mapping")
            continue
        if in_env:
            m = _ENV_LINE.match(line)
            if not m or line.lstrip().startswith("- "):
                raise ReferenceError(f"{path}: cannot read `{line.strip()}` in `{SERVICE}.environment`")
            value = m.group(2)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            env[m.group(1)] = value
    return env


def _compose_cell(env_name: str, value: str | None, plain_default: str | None, secret: bool, file: str) -> str:
    if value is None:
        return ""
    m = re.fullmatch(r"\$\{" + env_name + r"(?::?-(.*))?\}", value)
    if m:
        dflt = m.group(1)
        if secret or dflt is None:
            return f"from `.env` ({file})"
        if plain_default is not None and dflt.lower() == plain_default.lower():
            return f"from `.env` ({file})"
        shown = f"`{dflt}`" if dflt else "empty"
        return f"from `.env` ({file}); **compose default {shown}**"
    if secret:
        return f"set by {file}"
    return f"set by {file}: `{value}`"


# ── output ───────────────────────────────────────────────────────────────────

HEADER = """# Configuration reference: camera-mgmt

<!-- Generated by scripts/config_reference.py. Do not edit by hand: change
     services/camera-mgmt/backend/config.py (or the compose files) and run
     `python scripts/config_reference.py --write`. -->

Every setting of the camera-management API, from
[config.py](../../services/camera-mgmt/backend/config.py). Each is read from an
environment variable of the same name, upper-cased.

**How a setting reaches the API.** The `api` service in
[docker-compose.yml](../../docker-compose.yml) has no `env_file`, so a value in
`.env` reaches the API only when the compose file forwards it. The *Compose*
column says which:

- **from `.env`**: forwarded, so setting it in `.env` works. When compose
  supplies its own default and it differs from the code default, the compose
  default is shown; that is the value a stock appliance runs with.
- **set by …**: compose fixes the value; changing it means a compose override.
- **empty**: not forwarded; the code default always applies unless a compose
  override adds it.

The bridge overlay ([docker-compose.bridge.yml](../../docker-compose.bridge.yml))
replaces some values in bridge networking mode.

Defaults of secrets are never shown here, and passwords inside URLs are
replaced with `***`. Generate real values with
`scripts/gen-secrets.sh`; a default in code exists only for development.
Changing a setting on a running appliance is an operational change: this page
describes settings, it does not authorise changing one.
"""


def redact(text: str) -> str:
    """Hide credentials that ride inside otherwise ordinary values."""
    text = _SECRET_VAR_DEFAULT.sub(
        lambda m: m.group(1) + "}" if SECRET_PATTERN.search(m.group(2).lower()) else m.group(0), text)
    # `${...}` in the password position is a reference, already handled above.
    return _URL_PASSWORD.sub(r"\1***\2", text)


def _cell(text: str) -> str:
    return redact(text).replace("|", "\\|")


def render(settings: list[dict], compose: dict[str, dict[str, str]]) -> str:
    out = [HEADER]
    by_section: dict[str, list[dict]] = {}
    for s in settings:
        by_section.setdefault(s["section"], []).append(s)
    for section, rows in by_section.items():
        out.append(f"\n## {section}\n")
        out.append("| Setting | Type | Default | Compose | Description |")
        out.append("|---|---|---|---|---|")
        for s in rows:
            typ = f"`{s['type']}`" + (f" ({s['bounds']})" if s["bounds"] else "")
            default = "secret, not shown" if s["secret"] else s["default"]
            cells = [_compose_cell(s["env"], env.get(s["env"]), s["plain_default"], s["secret"], file)
                     for file, env in compose.items()]
            out.append("| " + " | ".join(_cell(c) for c in (
                f"`{s['env']}`", typ, default, "; ".join(c for c in cells if c), s["description"] or "—",
            )) + " |")
    n = len(settings)
    out.append(f"\n{n} settings; {sum(1 for s in settings if not s['description'])} without a description yet.\n")
    return "\n".join(out)


def problems(settings: list[dict]) -> list[str]:
    names = {s["name"] for s in settings}
    out = []
    for s in settings:
        if not s["description"] and s["name"] not in UNDESCRIBED:
            out.append(f"{s['name']}: no description. Add Field(description=...) or a comment "
                       f"directly above it in {CONFIG}.")
        if s["description"] and s["name"] in UNDESCRIBED:
            out.append(f"{s['name']}: now described, so remove it from UNDESCRIBED in scripts/config_reference.py.")
    for gone in sorted(UNDESCRIBED - names):
        out.append(f"{gone}: listed in UNDESCRIBED but no longer a setting; remove it from the list.")
    return out


def build(root: Path) -> tuple[str, list[str]]:
    settings = read_settings(root)
    compose = {p.name: read_compose_env(root / p) for p in COMPOSE if (root / p).exists()}
    return render(settings, compose), problems(settings)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help=f"rewrite {OUTPUT}")
    mode.add_argument("--check", action="store_true", help=f"exit 1 if {OUTPUT} is stale")
    ap.add_argument("--root", type=Path, default=Path("."), help="repository root (default: .)")
    args = ap.parse_args(argv)

    try:
        text, issues = build(args.root)
    except (ReferenceError, OSError, SyntaxError) as exc:
        print(f"config_reference: {exc}", file=sys.stderr)
        return 1

    target = args.root / OUTPUT
    if (args.write or args.check) and not target.parent.is_dir():
        print(f"{OUTPUT.parent}/ is not in this tree (public build): the configuration "
              "reference is private, nothing to do.")
        return 0
    for issue in issues:
        print(f"config_reference: {issue}", file=sys.stderr)
    if args.write:
        target.write_text(text)
        print(f"wrote {OUTPUT}")
        return 1 if issues else 0
    if args.check:
        if not target.exists() or target.read_text() != text:
            print(f"{OUTPUT} is stale. Regenerate it: python scripts/config_reference.py --write",
                  file=sys.stderr)
            return 1
        return 1 if issues else 0
    sys.stdout.write(text)
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
