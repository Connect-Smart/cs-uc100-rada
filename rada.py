"""Rada Outlook Modbus: frames, registers en datumformaat.

Puur Python (geen Home Assistant), zodat tools/uc100_downlinks.py dit ook kan gebruiken.
Bron: "Guide to Rada Outlook Modbus Networking" 1220450-W2-B.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import struct

# UC100 pass-through (Active Pass-through): ruwe Modbus RTU-frames op deze LoRaWAN-poort
PASSTHROUGH_PORT = 10

REG_VALVE_STATUS = 4        # 0 = OFF (schrijven stopt de mengkraan)
REG_FLUSH_BLOCK = 280       # 280-285: type, wachttijd (dagen), duur (s), setpoint (x0.1 °C), starttijd (min), opwarmtijd (s)
REG_CLOCK = 288             # 288-289: systeemdatum/-tijd (Rada-datumformaat)

FLUSH_OFF = 0
FLUSH_STANDARD = 1

FC_WRITE_SINGLE = 0x06
FC_WRITE_MULTIPLE = 0x10


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _frame(body: bytes) -> bytes:
    return body + struct.pack("<H", crc16(body))


def write_single(slave: int, address: int, value: int) -> bytes:
    return _frame(struct.pack(">BBHH", slave, FC_WRITE_SINGLE, address, value & 0xFFFF))


def write_multiple(slave: int, address: int, values: list[int]) -> bytes:
    body = struct.pack(">BBHHB", slave, FC_WRITE_MULTIPLE, address, len(values), 2 * len(values))
    body += b"".join(struct.pack(">H", v & 0xFFFF) for v in values)
    return _frame(body)


def encode_date(when: datetime) -> int:
    """Rada 'Generic date and time': bits 31-24 jaar na 2000, 23-16 dag, 15-12 maand, 11-0 minuten."""
    return ((when.year - 2000) << 24) | (when.day << 16) | (when.month << 12) | (when.hour * 60 + when.minute)


def decode_date(value: int) -> tuple[int, int, int, int, int] | None:
    """(jaar, maand, dag, uur, minuut) of None bij 0."""
    if not value:
        return None
    mins = value & 0x0FFF
    return 2000 + ((value >> 24) & 0xFF), (value >> 12) & 0x0F, (value >> 16) & 0xFF, mins // 60, mins % 60


def set_clock(slave: int, when: datetime) -> bytes:
    v = encode_date(when)
    return write_multiple(slave, REG_CLOCK, [v >> 16, v & 0xFFFF])


@dataclass(frozen=True)
class FlushSettings:
    duration_s: int = 900          # reg 282
    setpoint_c: float = 38.0       # reg 283 (min. 30 °C, max. 5 °C onder Maximum Setpoint)
    warmup_s: int = 60             # reg 285
    delay_days: int = 1            # reg 281


def flush_block(slave: int, flush_type: int, start_minutes: int, s: FlushSettings) -> bytes:
    """Registers 280-285 moeten in één keer geschreven worden (write multiple)."""
    return write_multiple(
        slave,
        REG_FLUSH_BLOCK,
        [flush_type, s.delay_days, s.duration_s, round(s.setpoint_c * 10), start_minutes % 1440, s.warmup_s],
    )


def stop_valve(slave: int) -> bytes:
    return write_single(slave, REG_VALVE_STATUS, 0)


@dataclass(frozen=True)
class Response:
    slave: int
    function: int
    address: int | None = None
    exception: int | None = None   # Modbus exception code (1 = illegal function, 2 = illegal address, 3 = illegal data)


def parse_response(data: bytes) -> Response | None:
    """Antwoord van de Rada op een schrijfopdracht (via UC100 pass-through). None = geen geldig frame."""
    if len(data) < 5 or crc16(data[:-2]) != struct.unpack("<H", data[-2:])[0]:
        return None
    slave, fc = data[0], data[1]
    if fc & 0x80:
        return Response(slave, fc & 0x7F, exception=data[2])
    if fc in (FC_WRITE_SINGLE, FC_WRITE_MULTIPLE) and len(data) >= 8:
        return Response(slave, fc, address=struct.unpack(">H", data[2:4])[0])
    return Response(slave, fc)
