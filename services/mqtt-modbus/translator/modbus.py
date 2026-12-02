"""Modbus RTU, function 05 only: the frame and the two buses that send it."""
from __future__ import annotations

import logging

log = logging.getLogger("mqtt-modbus")


def crc16(data: bytes) -> int:
    """Modbus CRC-16 (poly 0xA001, init 0xFFFF), low byte first on the wire."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def write_single_coil_frame(slave: int, coil: int, on: bool) -> bytes:
    """Function 05. 0xFF00 = on, 0x0000 = off; anything else is illegal."""
    if not 1 <= slave <= 247:
        raise ValueError(f"slave id {slave} outside 1..247")
    if not 0 <= coil <= 0xFFFF:
        raise ValueError(f"coil {coil} outside 0..65535")
    pdu = bytes([slave, 0x05, coil >> 8, coil & 0xFF]) + (b"\xff\x00" if on else b"\x00\x00")
    c = crc16(pdu)
    return pdu + bytes([c & 0xFF, c >> 8])


class BusError(RuntimeError):
    """The board did not acknowledge the write. The state is UNKNOWN, and the
    caller must not publish one."""


class SerialBus:
    """A pyserial port, or anything with write()/read()/reset_input_buffer().

    Function 05's response is an echo of the request, so a write is verified
    by reading 8 bytes back and comparing. A short or different reply is a
    BusError: the relay may or may not have moved and nothing here will say
    it did.
    """

    def __init__(self, port, *, name: str = "serial") -> None:
        self._port = port
        self.name = name

    @classmethod
    def open(cls, device: str, baud: int, timeout_s: float) -> "SerialBus":
        import serial  # only a site with hardware needs pyserial importable
        return cls(serial.Serial(device, baudrate=baud, bytesize=8, parity="N",
                                 stopbits=1, timeout=timeout_s), name=device)

    def write_coil(self, slave: int, coil: int, on: bool) -> None:
        frame = write_single_coil_frame(slave, coil, on)
        self._port.reset_input_buffer()
        self._port.write(frame)
        reply = self._port.read(len(frame))
        if reply != frame:
            raise BusError(f"coil {coil} on={on}: sent {frame.hex()} got {reply.hex() or 'nothing'}")


class DryRunBus:
    """Logs the write and performs nothing. Never raises."""

    name = "dry-run"

    def __init__(self) -> None:
        self.writes: list = []

    def write_coil(self, slave: int, coil: int, on: bool) -> None:
        self.writes.append((slave, coil, on))
        log.warning("DRY RUN: would write slave %d coil %d = %s  (%s)",
                    slave, coil, "ON" if on else "OFF",
                    write_single_coil_frame(slave, coil, on).hex(" "))

