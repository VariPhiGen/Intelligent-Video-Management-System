"""mqtt-modbus entry point. What the service does, and why it is this small,
is in translator/__init__.py; the setup is in README.md.

    python main.py --help
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

from translator.broker import run
from translator.coil import Translator
from translator.config import parse_args
from translator.modbus import DryRunBus, SerialBus

log = logging.getLogger("mqtt-modbus")


def main(argv=None) -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout)
    cfg = parse_args(argv)
    if cfg.dry_run:
        bus = DryRunBus()
        log.warning("DRY RUN: no port will be opened; state is still published")
    else:
        bus = SerialBus.open(cfg.port, cfg.baud, cfg.serial_timeout)   # raises if absent, on purpose
        log.info("opened %s at %d 8N1, slave %d coil %d", cfg.port, cfg.baud, cfg.slave, cfg.coil)
    tr = Translator(bus, slave=cfg.slave, coil=cfg.coil, max_on_s=cfg.max_on_seconds)
    try:
        asyncio.run(run(cfg, tr))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
