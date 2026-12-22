"""Rada Outlook Modbus: frames, registers en datumformaat.

Puur Python (geen Home Assistant), zodat tools/uc100_downlinks.py dit ook kan gebruiken.
Bron: "Guide to Rada Outlook Modbus Networking" 1220450-W2-B.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import struct

# UC100 pass-through (Active Pass-through): ruwe Modbus RTU-frames op deze LoRaWAN-poort
PASSTHROUGH_PORT = 10

REG_VALVE_STATUS = 4          # 6 = thermische desinfectie actief
REG_OUTLET_CONFIG = 49        # 49-56: tappunt 1 en 2; in 49 en 56: bit 0 = spoelen, bit 1 = desinfectie toegestaan
OUTLET_CONFIG_COUNT = 8
DISINFECTION_ENABLED = 0x0002
REG_DISINFECTION_LOG = 156    # 156-157 datum/tijd, 158 gebruiker, 159 resultaat (0 FAIL, 1 PASS)
REG_ARM = 306                 # schrijf 0x6172
REG_TRIGGER = 307             # schrijf 0x5452, binnen 10 s na Arm, als aparte opdracht
REG_ABORT = 308               # schrijven = afbreken

ARM_VALUE = 0x6172
TRIGGER_VALUE = 0x5452
ABORT_VALUE = 0x0001          # de gids noemt geen waarde: "perform a WRITE command"

VALVE_DISINFECTION = 6

FC_READ_HOLDING = 0x03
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


def read_holding(slave: int, address: int, count: int) -> bytes:
    return _frame(struct.pack(">BBHH", slave, FC_READ_HOLDING, address, count))


def write_single(slave: int, address: int, value: int) -> bytes:
    return _frame(struct.pack(">BBHH", slave, FC_WRITE_SINGLE, address, value & 0xFFFF))


def write_multiple(slave: int, address: int, values: Sequence[int]) -> bytes:
    body = struct.pack(">BBHHB", slave, FC_WRITE_MULTIPLE, address, len(values), 2 * len(values))
    return _frame(body + struct.pack(f">{len(values)}H", *values))


# ---------- thermische desinfectie ----------
def read_outlet_config(slave: int) -> bytes:
    return read_holding(slave, REG_OUTLET_CONFIG, OUTLET_CONFIG_COUNT)


def with_disinfection(config: Sequence[int]) -> tuple[int, ...]:
    """Reg 49-56 met desinfectie aan voor tappunt 1 en 2; al het andere blijft gelijk."""
    return (config[0] | DISINFECTION_ENABLED, *config[1:-1], config[-1] | DISINFECTION_ENABLED)


def write_outlet_config(slave: int, config: Sequence[int]) -> bytes:
    return write_multiple(slave, REG_OUTLET_CONFIG, config)


def arm(slave: int) -> bytes:
    return write_single(slave, REG_ARM, ARM_VALUE)


def trigger(slave: int) -> bytes:
    return write_single(slave, REG_TRIGGER, TRIGGER_VALUE)


def abort(slave: int) -> bytes:
    return write_single(slave, REG_ABORT, ABORT_VALUE)


def read_disinfection_log(slave: int) -> bytes:
    return read_holding(slave, REG_DISINFECTION_LOG, 4)


def read_valve_status(slave: int) -> bytes:
    return read_holding(slave, REG_VALVE_STATUS, 1)


# ---------- datum ----------
def encode_date(when: datetime) -> int:
    """Rada 'Generic date and time': bits 31-24 jaar na 2000, 23-16 dag, 15-12 maand, 11-0 minuten."""
    return ((when.year - 2000) << 24) | (when.day << 16) | (when.month << 12) | (when.hour * 60 + when.minute)


def decode_date(value: int) -> datetime | None:
    """Rada-datum naar datetime zonder tijdzone (Rada-tijd). None bij 0 of ongeldig."""
    mins, day, month = value & 0x0FFF, (value >> 16) & 0xFF, (value >> 12) & 0x0F
    if not value or mins >= 1440 or not 1 <= month <= 12 or not 1 <= day <= 31:
        return None
    try:
        return datetime(2000 + ((value >> 24) & 0xFF), month, day, mins // 60, mins % 60)
    except ValueError:
        return None


# ---------- antwoorden ----------
@dataclass(frozen=True)
class Response:
    slave: int
    function: int
    address: int | None = None
    exception: int | None = None   # Modbus exception code (1 = illegal function, 2 = illegal address, 3 = illegal data)
    values: tuple[int, ...] = ()   # FC03: gelezen registers


def _frame_length(data: bytes) -> int:
    """Lengte van het eerste antwoordframe, afgeleid van de functiecode."""
    fc = data[1]
    if fc & 0x80:
        return 5
    if fc in (FC_WRITE_SINGLE, FC_WRITE_MULTIPLE):
        return 8
    if fc == FC_READ_HOLDING:
        return 5 + data[2]
    return len(data)


def parse_responses(data: bytes) -> list[Response]:
    """Alle antwoorden in één pass-through-uplink. Leeg = geen geldig frame.

    De UC100 kan meerdere frames achter elkaar sturen, bijv. 0b90032c03 + 0080035001 (box 11, 22-12-2026).
    Lezen stopt bij het eerste ongeldige frame.
    """
    out: list[Response] = []
    while len(data) >= 5:
        n = _frame_length(data)
        frame, data = data[:n], data[n:]
        if len(frame) < n or crc16(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
            break
        out.append(_parse_frame(frame))
    return out


def _parse_frame(frame: bytes) -> Response:
    slave, fc = frame[0], frame[1]
    if fc & 0x80:
        return Response(slave, fc & 0x7F, exception=frame[2])
    if fc in (FC_WRITE_SINGLE, FC_WRITE_MULTIPLE):
        return Response(slave, fc, address=struct.unpack(">H", frame[2:4])[0])
    if fc == FC_READ_HOLDING:
        n = frame[2] // 2
        return Response(slave, fc, values=struct.unpack(f">{n}H", frame[3 : 3 + 2 * n]))
    return Response(slave, fc)
