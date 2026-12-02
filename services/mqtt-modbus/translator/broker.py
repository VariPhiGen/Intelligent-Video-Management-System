"""The MQTT side: one broker session at a time, the heartbeat the compose
healthcheck reads, and the loop that silences the coil whenever the broker
is lost."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import ssl
import time

from translator.coil import Translator
from translator.modbus import BusError

log = logging.getLogger("mqtt-modbus")

# Touched only while a broker session is live — on connect, on every message
# and every HEARTBEAT_S in between; the compose healthcheck reads its age. A
# translator that lost the broker and is sitting in backoff stops touching it
# and goes unhealthy, which is the honest state. (It was first touched on
# every reconnect ATTEMPT too, which reported healthy through a broker outage.)
HEARTBEAT = os.environ.get("HEARTBEAT_FILE", "/tmp/mqtt-modbus.heartbeat")
HEARTBEAT_S = 30


def _mqtt_kwargs(url: str, username: str, password: str, tls_verify: bool) -> dict:
    from urllib.parse import urlparse
    import aiomqtt
    u = urlparse(url)
    tls = u.scheme == "mqtts"
    kw: dict = {"hostname": u.hostname or "127.0.0.1",
                "port": u.port or (8883 if tls else 1883),
                "username": username or None, "password": password or None}
    # Same rule as the VMS driver: TLS arguments only when TLS is in use —
    # paho refuses tls_insecure without an SSL context, even when False.
    if tls:
        kw["tls_params"] = aiomqtt.TLSParameters(cert_reqs=None if tls_verify else ssl.CERT_NONE)
        if not tls_verify:
            kw["tls_insecure"] = True
    return kw


async def session(cfg: argparse.Namespace, tr: Translator) -> None:
    """One broker session: OFF first, then serve commands until it drops."""
    import aiomqtt
    async with aiomqtt.Client(**_mqtt_kwargs(cfg.mqtt_url, cfg.mqtt_username,
                                             cfg.mqtt_password, cfg.mqtt_tls_verify)) as client:
        log.info("connected to %s; command=%s state=%s", cfg.mqtt_url,
                 cfg.command_topic, cfg.state_topic)

        async def publish_state(state: str) -> None:
            await client.publish(cfg.state_topic, state, qos=1, retain=True)

        async def _handle(message) -> None:
            payload = message.payload
            text = (payload.decode("utf-8", "replace")
                    if isinstance(payload, (bytes, bytearray)) else str(payload))
            try:
                state = await tr.handle(text)
            except BusError as exc:
                log.error("bus refused: %s", exc)
                return
            if state is not None:
                await publish_state(state)

        tr.on_watchdog = publish_state
        # A known state before anything is accepted. If the board does not
        # answer, no state is published and the wall stays `unknown`.
        try:
            await publish_state(await tr.set(False, why="startup"))
        except BusError as exc:
            log.error("startup OFF failed, bus not trusted: %s", exc)
            raise
        await client.subscribe(cfg.command_topic, qos=1)
        _heartbeat()
        beat = asyncio.get_running_loop().create_task(_heartbeat_loop())
        try:
            async for message in client.messages:
                _heartbeat()
                await _handle(message)
        finally:
            beat.cancel()


def _heartbeat() -> None:
    try:
        with open(HEARTBEAT, "w") as fh:
            fh.write(str(time.time()))
    except OSError:
        pass


async def _heartbeat_loop() -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_S)
        _heartbeat()


async def run(cfg: argparse.Namespace, tr: Translator) -> None:
    while True:
        try:
            await session(cfg, tr)
        except asyncio.CancelledError:
            await tr.silence("shutdown")
            raise
        except Exception as exc:                                # noqa: BLE001
            log.warning("session ended: %s; reconnecting in %ss", exc, cfg.reconnect_s)
        tr.on_watchdog = None                   # that client is gone
        # The VMS's `then: off` cannot reach a translator with no broker.
        await tr.silence("broker lost")
        await asyncio.sleep(cfg.reconnect_s)
