"""Configuration: every setting from the environment, each overridable by a flag."""
from __future__ import annotations

import argparse
import os

import translator


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _truthy(v: str) -> bool:
    return v.strip().lower() in ("1", "true", "yes", "on")


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=translator.__doc__.split("\n\n")[0])
    p.add_argument("--dry-run", action="store_true", default=_truthy(_env("MODBUS_DRY_RUN", "0")),
                   help="log coil writes instead of performing them (MODBUS_DRY_RUN=1)")
    p.add_argument("--port", default=_env("MODBUS_PORT", "/dev/ttyUSB0"))
    p.add_argument("--baud", type=int, default=int(_env("MODBUS_BAUD", "9600")))
    p.add_argument("--slave", type=int, default=int(_env("MODBUS_SLAVE_ID", "1")))
    p.add_argument("--coil", type=int, default=int(_env("MODBUS_COIL", "0")))
    p.add_argument("--serial-timeout", type=float, default=float(_env("MODBUS_TIMEOUT_S", "1")))
    p.add_argument("--max-on-seconds", type=float, default=float(_env("MODBUS_MAX_ON_S", "60")),
                   help="write OFF this long after any ON regardless (0 disables; do not)")
    p.add_argument("--mqtt-url", default=_env("MQTT_URL"))
    p.add_argument("--mqtt-username", default=_env("MQTT_USERNAME"))
    p.add_argument("--mqtt-password", default=_env("MQTT_PASSWORD"))
    p.add_argument("--mqtt-tls-verify", type=_truthy, default=_truthy(_env("MQTT_TLS_VERIFY", "true")))
    p.add_argument("--command-topic", default=_env("MODBUS_COMMAND_TOPIC"))
    p.add_argument("--state-topic", default=_env("MODBUS_STATE_TOPIC"))
    p.add_argument("--reconnect-s", type=float, default=float(_env("MODBUS_RECONNECT_S", "5")))
    cfg = p.parse_args(argv)
    missing = [n for n in ("mqtt_url", "command_topic", "state_topic") if not getattr(cfg, n)]
    if missing:
        p.error("required: " + ", ".join(f"--{m.replace('_', '-')}" for m in missing))
    if cfg.command_topic == cfg.state_topic:
        p.error("command and state topics must differ, or every state echo is a command")
    return cfg
