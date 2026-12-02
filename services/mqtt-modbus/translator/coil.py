"""The translation: a command payload becomes one coil write, and the coil
has one owner with one lock and one watchdog."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable, Optional

from translator.modbus import BusError

log = logging.getLogger("mqtt-modbus")


def parse_command(payload: str) -> Optional[bool]:
    """True for on, False for off, None for anything this must not act on."""
    s = payload.strip()
    if s.startswith("{"):
        try:
            s = str(json.loads(s).get("command", "")).strip()
        except (ValueError, AttributeError):
            return None
    s = s.lower()
    if s in ("on", "1", "true"):
        return True
    if s in ("off", "0", "false"):
        return False
    return None


class Translator:
    """Owns the coil. One writer, one lock, one watchdog."""

    def __init__(self, bus, *, slave: int, coil: int, max_on_s: float,
                 sleep: Callable = asyncio.sleep) -> None:
        self.bus = bus
        self.slave, self.coil, self.max_on_s = slave, coil, max_on_s
        self.state: Optional[bool] = None       # None = not known to be anything
        self._lock = asyncio.Lock()
        self._watchdog: Optional[asyncio.Task] = None
        self._sleep = sleep

    async def set(self, on: bool, *, why: str) -> str:
        """Write the coil; returns the state string to publish. Raises BusError."""
        async with self._lock:
            await asyncio.to_thread(self.bus.write_coil, self.slave, self.coil, on)
            self.state = on
            log.info("coil %d = %s (%s)", self.coil, "ON" if on else "OFF", why)
            if self._watchdog is not None:
                self._watchdog.cancel()
                self._watchdog = None
            if on and self.max_on_s > 0:
                self._watchdog = asyncio.get_running_loop().create_task(self._expire())
        return "on" if on else "off"

    async def _expire(self) -> None:
        await self._sleep(self.max_on_s)
        self._watchdog = None
        try:
            state = await self.set(False, why=f"watchdog: no off within {self.max_on_s:g}s")
        except BusError as exc:
            log.error("WATCHDOG OFF FAILED — check the hardware timer: %s", exc)
            return
        if self.on_watchdog is not None:
            try:
                await self.on_watchdog(state)
            except Exception as exc:                            # noqa: BLE001
                # The coil IS off; only the announcement failed. The next
                # session's startup OFF republishes the state.
                log.warning("watchdog state not published: %s", exc)

    on_watchdog: Optional[Callable] = None      # set by run(): publishes the state

    async def handle(self, payload: str) -> Optional[str]:
        """A command topic message. Returns the state to publish, or None."""
        want = parse_command(payload)
        if want is None:
            log.warning("ignored command payload %r", payload[:80])
            return None
        return await self.set(want, why="command")

    async def silence(self, why: str) -> None:
        """OFF, and never raise: this runs on the failure paths."""
        try:
            await self.set(False, why=why)
        except BusError as exc:
            log.error("could not silence on %s: %s", why, exc)

