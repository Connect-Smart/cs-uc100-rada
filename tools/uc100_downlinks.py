#!/usr/bin/env python3
"""Downlinks voor de Milesight UC100 (fPort 85) om de Rada-kanalen op afstand in te stellen.

Bron: UC100 User Guide, hoofdstuk 6 "Downlink Command".
De kanaalindeling is dezelfde als de tabel in README.md en de CHANNELS in ttn-decoder.js.

Voorbeelden:
  python3 tools/uc100_downlinks.py --slave 5            # alle 22 kanalen naar slave-adres 5
  python3 tools/uc100_downlinks.py --slave 5 --full     # plus interval, RS485 en Modbus-timing
  python3 tools/uc100_downlinks.py --test               # 1 proefkanaal (32) om de bytevolgorde te checken
  python3 tools/uc100_downlinks.py --delete-test        # proefkanaal 32 weer verwijderen

Plak de hex per regel in TTN: device → Messaging → Downlink, FPort 85, "Push to downlink queue".
Het laatste bericht bevat ff28ff: de UC100 stuurt daarna meteen een uplink, zodat je het resultaat ziet.
"""

from __future__ import annotations

import argparse
import base64
import struct

FPORT = 85
MAX_BYTES = 51  # handleiding: max 53 bytes per downlink bij lage RX2-datarate; iets marge

HOLD16_AB = 0x0E
HOLD32_ABCD = 0x10

# (ToolBox-kanaal, Modbus-adres (0-based), aantal registers)
CHANNELS = [
    (1, 4, 1),     # valve_status
    (2, 5, 1),     # outlook_status
    (3, 6, 1),     # valve_temperature
    (4, 8, 1),     # valve_error
    (5, 128, 1),   # valve_hours_unused
    (6, 290, 2),   # duty_flush_last (INT32)
    (7, 292, 1), (8, 293, 1), (9, 294, 1), (10, 295, 1), (11, 296, 1), (12, 297, 1),  # flush per tappunt
    (13, 280, 1),  # duty_flush_type
    (14, 155, 1),  # hours_since_disinfection
    (15, 156, 2),  # disinfection_last (INT32)
    (16, 159, 1),  # disinfection_result
    (17, 133, 1), (18, 134, 1), (19, 135, 1), (20, 136, 1), (21, 137, 1), (22, 138, 1),  # uren ongebruikt
]


def channel_cmd(ch: int, slave: int, address: int, registers: int) -> bytes:
    """ff ef 01 + kanaal + slave + adres (2B, little endian) + datatype + aantal/sign."""
    dtype = HOLD32_ABCD if registers == 2 else HOLD16_AB
    return bytes([0xFF, 0xEF, 0x01, ch, slave]) + struct.pack("<H", address) + bytes([dtype, registers & 0x0F])


def delete_cmd(ch: int) -> bytes:
    return bytes([0xFF, 0xEF, 0x00, ch])


def interval_cmd(seconds: int) -> bytes:
    return b"\xff\x03" + struct.pack("<H", seconds)


def serial_cmd(baud: int = 9600, data_bits: int = 8, stop_bits: int = 1, parity: int = 0) -> bytes:
    return b"\xf9\x78" + struct.pack("<I", baud) + bytes([data_bits, stop_bits, parity])


def modbus_cmd(exec_ms: int = 50, resp_ms: int = 500, retries: int = 3) -> bytes:
    # byte 6: 00 = pass-through (bridge) uit; byte 7: pass-through poort (alleen gebruikt als bridge aan staat)
    return b"\xf9\x79" + struct.pack("<HH", exec_ms, resp_ms) + bytes([retries, 0x00, 0x02])


REPORT_NOW = b"\xff\x28\xff"


def pack(commands: list[bytes]) -> list[bytes]:
    """Commando's bundelen tot downlinks van max MAX_BYTES (commando's worden niet gesplitst)."""
    out: list[bytes] = []
    cur = b""
    for c in commands:
        if cur and len(cur) + len(c) > MAX_BYTES:
            out.append(cur)
            cur = b""
        cur += c
    if cur:
        out.append(cur)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--slave", type=int, help="Modbus-adres van de Rada Sensor Box (dipswitch 1-5), 1-31")
    p.add_argument("--full", action="store_true", help="ook interval, RS485 en Modbus-timing instellen")
    p.add_argument("--interval", type=int, default=1800, help="rapportage-interval in s (met --full), standaard 1800")
    p.add_argument("--test", action="store_true", help="alleen proefkanaal 32 (slave 1, adres 0x0102 = 258)")
    p.add_argument("--delete-test", action="store_true", help="proefkanaal 32 verwijderen")
    a = p.parse_args()

    cmds: list[bytes] = []
    if a.test:
        cmds = [channel_cmd(32, 1, 0x0102, 1)]
    elif a.delete_test:
        cmds = [delete_cmd(32)]
    else:
        if a.slave is None or not 1 <= a.slave <= 31:
            p.error("--slave 1..31 is verplicht (adres van de Rada-dipswitch)")
        if a.full:
            cmds += [interval_cmd(a.interval), serial_cmd(), modbus_cmd()]
        cmds += [channel_cmd(ch, a.slave, addr, n) for ch, addr, n in CHANNELS]
    cmds.append(REPORT_NOW)

    msgs = pack(cmds)
    print(f"FPort {FPORT}, {len(msgs)} downlink(s), in deze volgorde versturen:\n")
    for i, m in enumerate(msgs, 1):
        print(f"{i}. ({len(m)} bytes)\n   hex:    {m.hex().upper()}\n   base64: {base64.b64encode(m).decode()}\n")


if __name__ == "__main__":
    main()
