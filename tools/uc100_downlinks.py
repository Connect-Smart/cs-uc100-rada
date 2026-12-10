#!/usr/bin/env python3
"""Downlinks voor de Milesight UC100 (fPort 85) om de Rada-boxen op afstand in te stellen.

Bron: UC100-EA User Guide, hoofdstuk 6 "Downlink Command".

Indeling: 2 kanalen per Sensor Box (box N heeft Modbus-adres N):
  kanaal 2N-1: registers 290-293, Hold64 ABCDEFGH  (laatste spoelbeurt + spoelresultaat tappunt 1 en 2)
  kanaal 2N:   registers 4-5,     Hold32 ABCD      (mengkraan-status + statusbits)
De decoder (ttn-decoder.js) gaat uit van exact deze volgorde.

Voorbeelden:
  python3 tools/uc100_downlinks.py --boxes 11 --full          # alles voor 11 boxen (adres 1-11)
  python3 tools/uc100_downlinks.py --boxes 11 --full --names  # plus kanaalnamen (zichtbaar in ToolBox)
  python3 tools/uc100_downlinks.py --scan                     # adresscan: kanaal N leest reg 0 van slave N

Plak de hex per regel in TTN: device → Messaging → Downlink, FPort 85, "Push to downlink queue".
"""

from __future__ import annotations

import argparse
import base64
import struct

FPORT = 85
MAX_BYTES = 51  # handleiding: max 53 bytes per downlink bij lage RX2-datarate; iets marge
MAX_CHANNELS = 32
PASSTHROUGH_PORT = 10  # gelijk aan rada.PASSTHROUGH_PORT

HOLD16_AB = 0x0E
HOLD32_ABCD = 0x10
HOLD64_ABCDEFGH = 0x26

# (registeradres, datatype, naam) per box; volgorde = kanaalvolgorde
BOX_CHANNELS = [
    (290, HOLD64_ABCDEFGH, "spoel"),
    (4, HOLD32_ABCD, "status"),
]
STATUS_INDEX = 1  # het statuskanaal krijgt een melding-bij-verandering


def channel_cmd(ch: int, slave: int, address: int, dtype: int) -> bytes:
    """ff ef 01 + kanaal + slave + adres (2B, little endian) + datatype + aantal waarden (1)."""
    return bytes([0xFF, 0xEF, 0x01, ch, slave]) + struct.pack("<H", address) + bytes([dtype, 0x01])


def name_cmd(ch: int, name: str) -> bytes:
    raw = name.encode("ascii")[:16]
    return bytes([0xFF, 0xEF, 0x02, ch, len(raw)]) + raw


def delete_cmd(ch: int) -> bytes:
    return bytes([0xFF, 0xEF, 0x00, ch])


def interval_cmd(seconds: int) -> bytes:
    return b"\xff\x03" + struct.pack("<H", seconds)


def serial_cmd(baud: int = 9600, data_bits: int = 8, stop_bits: int = 1, parity: int = 0) -> bytes:
    return b"\xf9\x78" + struct.pack("<I", baud) + bytes([data_bits, stop_bits, parity])


def modbus_cmd(exec_ms: int = 50, resp_ms: int = 500, retries: int = 3, passthrough: bool = True) -> bytes:
    """Byte 6: 00 = pass-through uit, 10 = Active Pass-through (Modbus-kanalen blijven werken)."""
    mode = 0x10 if passthrough else 0x00
    return b"\xf9\x79" + struct.pack("<HH", exec_ms, resp_ms) + bytes([retries, mode, PASSTHROUGH_PORT])


def change_rule_cmds(rule: int, ch: int) -> list[bytes]:
    """IF-THEN-regel: als kanaal ch verandert, direct een uplink sturen (alarmpakket).

    IF  (f9 7d, 20 bytes): regel aan + id, 0x12 = Modbus-kanaal, kanaal, 06 = change zonder tijdsinterval,
                           8x 0, interval 0 ms, drempel 0,5 (elke verandering van een geheel getal).
    THEN (f9 7d, 7 bytes): regel aan + id, 0x95 = actie 1 "upload alarm packet", vertraging 0, release-pakket uit.
    """
    head = 0x80 | rule
    cond = bytes([head, 0x12, ch, 0x06]) + bytes(8) + struct.pack("<I", 0) + struct.pack("<f", 0.5)
    action = bytes([head, 0x95]) + struct.pack("<I", 0) + b"\x00"
    return [b"\xf9\x7d" + cond, b"\xf9\x7d" + action]


REPORT_NOW = b"\xff\x28\xff"


def box_commands(boxes: int, names: bool, alarms: bool) -> list[bytes]:
    cmds: list[bytes] = []
    used = boxes * len(BOX_CHANNELS)
    if used > MAX_CHANNELS:
        raise SystemExit(f"{boxes} boxen x {len(BOX_CHANNELS)} kanalen = {used} > {MAX_CHANNELS}")
    for n in range(1, boxes + 1):
        for i, (addr, dtype, name) in enumerate(BOX_CHANNELS):
            ch = (n - 1) * len(BOX_CHANNELS) + i + 1
            cmds.append(channel_cmd(ch, n, addr, dtype))
            if names:
                cmds.append(name_cmd(ch, f"box{n}_{name}"))
    # overige kanalen (bijv. de adresscan) opruimen
    cmds += [delete_cmd(ch) for ch in range(used + 1, MAX_CHANNELS + 1)]
    if alarms:
        if boxes > 16:
            raise SystemExit("de UC100 heeft maximaal 16 IF-THEN-regels")
        for n in range(1, boxes + 1):
            cmds += change_rule_cmds(n, (n - 1) * len(BOX_CHANNELS) + STATUS_INDEX + 1)
    return cmds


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
    p.add_argument("--boxes", type=int, help="aantal Sensor Boxen, adres 1..N (max 16)")
    p.add_argument("--full", action="store_true", help="ook interval, RS485 en Modbus-timing (+ pass-through) instellen")
    p.add_argument("--interval", type=int, default=1800, help="rapportage-interval in s (met --full), standaard 1800")
    p.add_argument("--no-alarms", action="store_true", help="geen melding-bij-verandering (IF-THEN-regels)")
    p.add_argument("--names", action="store_true", help="ook kanaalnamen zetten (zichtbaar in ToolBox)")
    p.add_argument("--scan", action="store_true",
                   help="adresscan: kanaal N leest register 0 (Sensor Box Address) van slave N, N=1..31")
    p.add_argument("--no-report", action="store_true", help="geen ff28ff (direct rapport) aan het eind")
    a = p.parse_args()

    cmds: list[bytes] = []
    if a.scan:
        cmds = [channel_cmd(n, n, 0, HOLD16_AB) for n in range(1, 32)]
    else:
        if a.boxes is None or not 1 <= a.boxes <= 16:
            p.error("--boxes 1..16 is verplicht (of --scan)")
        if a.full:
            cmds += [interval_cmd(a.interval), serial_cmd(), modbus_cmd()]
        cmds += box_commands(a.boxes, a.names, not a.no_alarms)
    if not a.no_report:
        cmds.append(REPORT_NOW)

    msgs = pack(cmds)
    print(f"FPort {FPORT}, {len(msgs)} downlink(s), in deze volgorde versturen:\n")
    for i, m in enumerate(msgs, 1):
        print(f"{i}. ({len(m)} bytes)\n   hex:    {m.hex().upper()}\n   base64: {base64.b64encode(m).decode()}\n")


if __name__ == "__main__":
    main()
