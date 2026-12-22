import asyncio
import base64
from datetime import datetime, timedelta
import importlib
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

import pytest

from homeassistant import config_entries
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from conftest import PKG, REPO

DOMAIN = importlib.import_module(f"{PKG}.const").DOMAIN
HUB = importlib.import_module(f"{PKG}.hub")
FLOW = importlib.import_module(f"{PKG}.config_flow")
RADA = importlib.import_module(f"{PKG}.rada")
DISINFECT = importlib.import_module(f"{PKG}.disinfect")

DECODED = json.loads((Path(__file__).parent / "decoded.json").read_text())
DATA = {"host": "eu1.cloud.thethings.network", "app_id": "klant-legionella", "api_key": "NNSXS.TEST", "timeout_hours": 3}


def uplink(decoded, device_id="uc100-rada", f_port=85, payload=b""):
    return {
        "end_device_ids": {"device_id": device_id, "dev_eui": "24E124000000AAAA"},
        "uplink_message": {
            "f_port": f_port,
            "f_cnt": 12,
            "frm_payload": base64.b64encode(payload).decode(),
            "decoded_payload": decoded,
            "rx_metadata": [{"rssi": -101, "snr": 6.5}, {"rssi": -90, "snr": 9}],
            "settings": {"data_rate": {"lora": {"spreading_factor": 7}}},
            "version_ids": {"brand_id": "milesight-iot", "model_id": "uc100"},
        },
    }


async def setup(hass, options=None):
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="x", options=options or {})
    entry.add_to_hass(hass)
    client = MagicMock()
    client.publish.return_value = MagicMock(rc=0)
    with patch.object(HUB, "build_client", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    entry.runtime_data.connected = True
    return entry, client


def sent(client):
    """(topic, f_port, bytes) van alle verstuurde downlinks."""
    out = []
    for call in client.publish.call_args_list:
        topic, message = call.args[0], json.loads(call.args[1])
        d = message["downlinks"][0]
        out.append((topic, d["f_port"], base64.b64decode(d["frm_payload"])))
    return out


async def test_box_devices(hass):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    entry, _ = await setup(hass)
    hub = entry.runtime_data
    hub.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()

    states = {s.entity_id: s for s in hass.states.async_all()}
    print("\n".join(f"{k} = {v.state}" for k, v in sorted(states.items())))

    # elke box een eigen apparaat onder de UC100
    devreg = dr.async_get(hass)
    uc = devreg.async_get_devices(identifiers={(DOMAIN, "klant-legionella_uc100-rada")})[0]
    box1 = devreg.async_get_devices(identifiers={(DOMAIN, "klant-legionella_uc100-rada_box01")})[0]
    assert box1.name == "Rada box 1" and box1.via_device_id == uc.id

    assert states["sensor.rada_box_1_mengkraan_status"].state == "aan"
    assert states["sensor.rada_box_2_mengkraan_status"].state == "pauze"
    assert states["sensor.rada_box_1_laatste_spoelbeurt"].state == "2026-12-09T01:00:00+00:00"  # 02:00 Amsterdam
    assert states["sensor.rada_box_2_tappunt_1_spoelresultaat"].state == "storing: geen warm water"
    assert states["binary_sensor.rada_box_2_spoelstoring"].state == "on"
    assert states["binary_sensor.rada_box_1_tappunt_1_water_loopt"].state == "on"
    assert states["binary_sensor.rada_box_3_modbus_verbinding"].state == "off"
    assert states["sensor.uc100_rada_modbus_leesfouten"].state == "1"
    assert states["sensor.uc100_rada_rssi"].state == "-90"
    assert "button.rada_box_1_desinfectie_starten" in states
    assert "button.rada_box_1_desinfectie_afbreken" in states
    assert "button.uc100_rada_desinfectie_starten" not in states

    # herstart: alles komt terug uit opslag
    n = len(hass.states.async_all())
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch.object(HUB, "build_client", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_mengkraan_status").state == "aan"
    assert len([s for s in hass.states.async_all() if s.state != STATE_UNAVAILABLE]) == n




# ---------- thermische desinfectie ----------
def frame(body: bytes) -> bytes:
    return body + RADA.crc16(body).to_bytes(2, "little")


def rada_reply(request: bytes, *, exc: int | None = None, regs: list[int] | None = None) -> bytes:
    """Antwoord zoals een Rada het via pass-through terugstuurt."""
    slave, fc = request[0], request[1]
    if exc is not None:
        return frame(bytes([slave, fc | 0x80, exc]))
    if fc == 0x03:
        return frame(bytes([slave, 3, 2 * len(regs)]) + b"".join(r.to_bytes(2, "big") for r in regs))
    return frame(request[:6])  # FC06: echo, FC16: slave fc adres aantal


CONFIG = [0, 300, 5, 0, 1, 2, 0, 0]      # echte reg 49-56: desinfectie uit voor beide tappunten
CONFIG_ON = [2, 300, 5, 0, 1, 2, 0, 2]
ENABLE = [RADA.read_outlet_config(1), RADA.write_outlet_config(1, CONFIG_ON)]


def auto_reply(hass, entry, client, answer, config=CONFIG):
    """Laat de 'Rada' antwoorden op elke pass-through-downlink: answer(request) -> bytes | None.

    Lezen en schrijven van reg 49-56 gaat vanzelf goed; met config=None loopt ook dat via answer.
    """
    def publish(topic, message, qos=0):
        d = json.loads(message)["downlinks"][0]
        if d["f_port"] == 10:
            req = base64.b64decode(d["frm_payload"])
            if config is not None and req[1:4] in (b"\x03\x00\x31", b"\x10\x00\x31"):
                reply = rada_reply(req, regs=config)
            else:
                reply = answer(req)
            if reply is not None:
                hass.loop.call_soon_threadsafe(
                    entry.runtime_data.async_handle_uplink,
                    uplink({"passthrough_response": reply.hex()}, f_port=10, payload=reply),
                )
        return MagicMock(rc=0)
    client.publish.side_effect = publish


async def press(hass, box, what):
    await hass.services.async_call("button", "press", {"entity_id": f"button.rada_box_{box}_desinfectie_{what}"}, blocking=True)


def state(hass, name):
    return hass.states.get(f"sensor.rada_box_1_{name}").state


async def test_disinfect_cycle(hass, freezer):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")  # 10:00 Amsterdam
    entry, client = await setup(hass)
    hub = entry.runtime_data
    hub.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()
    log = [0x1A0A, 0xC000 | (10 * 60 + 30), 0, 1]  # 10-12-2026 10:30, PASS
    auto_reply(hass, entry, client, lambda req: rada_reply(req, regs=log if req[1] == 3 else None))

    await press(hass, 1, "starten")
    downs = sent(client)
    # eerst aanzetten, dan Arm en Trigger als twee losse opdrachten: 01 06 0132 6172 en 01 06 0133 5452
    topic = "v3/klant-legionella@ttn/devices/uc100-rada/down/push"
    assert downs == [(topic, 10, f) for f in [*ENABLE, RADA.arm(1), RADA.trigger(1)]]
    assert downs[2][2][:-2].hex() == "010601326172" and downs[3][2][:-2].hex() == "010601335452"
    assert state(hass, "desinfectie_ha") == "geaccepteerd"

    with pytest.raises(HomeAssistantError, match="loopt al"):
        await press(hass, 1, "starten")

    # melding bij verandering: status 6 = desinfectie, daarna 0 = uit
    hub.async_handle_uplink(uplink({"box_1_valve_status": "thermische desinfectie", "box_1_valve_status_code": 6}))
    await hass.async_block_till_done()
    assert state(hass, "desinfectie_ha") == "bezig"
    freezer.move_to("2026-12-10 09:35:00+00:00")
    hub.async_handle_uplink(uplink({"box_1_valve_status": "uit", "box_1_valve_status_code": 0}))
    await hass.async_block_till_done()
    assert state(hass, "desinfectie_ha") == "afronden"

    # 1 min later: logboek (reg 156-159) uitlezen
    freezer.move_to("2026-12-10 09:36:30+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert sent(client)[-1][2] == RADA.read_holding(1, 156, 4)
    assert state(hass, "desinfectie_ha") == "klaar"
    assert state(hass, "resultaat_thermische_desinfectie") == "PASS"
    assert state(hass, "laatste_thermische_desinfectie") == "2026-12-10T09:30:00+00:00"
    assert len(sent(client)) == 5

    # niets meer gepland
    freezer.move_to("2026-12-10 12:00:00+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert len(sent(client)) == 5


async def test_disinfect_check_without_status(hass, freezer):
    """Geen statusmelding na de start: zelf reg 4 lezen."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")
    entry, client = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()

    def answer(req):
        if req[1] == 0x03 and req[3] == 4:
            return rada_reply(req, regs=[6])
        return rada_reply(req)
    auto_reply(hass, entry, client, answer)

    await press(hass, 1, "starten")
    assert state(hass, "desinfectie_ha") == "geaccepteerd"

    freezer.move_to("2026-12-10 09:05:30+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert sent(client)[-1][2] == RADA.read_holding(1, 4, 1)
    assert state(hass, "desinfectie_ha") == "bezig"


async def setup_box(hass):
    entry, client = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()
    return entry, client


async def wait_sent(client, n):
    async with asyncio.timeout(5):
        while len(sent(client)) < n:
            await asyncio.sleep(0.01)


async def test_disinfect_trailing_frame(hass):
    """Echt gedrag box 11 (22-12-2026): na het antwoord volgt nog een foutframe van adres 0."""
    entry, client = await setup_box(hass)
    extra = bytes.fromhex("0080035001")
    auto_reply(hass, entry, client, lambda req: rada_reply(req, exc=3) + extra)
    with pytest.raises(HomeAssistantError, match="Modbus-fout 3"):
        await press(hass, 1, "starten")
    assert [d[2] for d in sent(client)] == [*ENABLE, RADA.arm(1)]  # Arm geweigerd: geen Trigger

    auto_reply(hass, entry, client, lambda req: rada_reply(req) + extra)
    await press(hass, 1, "starten")
    assert state(hass, "desinfectie_ha") == "geaccepteerd"


async def test_disinfect_late_arm_no_trigger(hass, monkeypatch):
    """Arm te laat bevestigd: Trigger zou buiten de 10 s vallen en wordt niet verstuurd."""
    monkeypatch.setattr(DISINFECT, "ARM_WINDOW", -1)
    entry, client = await setup_box(hass)
    auto_reply(hass, entry, client, rada_reply)
    with pytest.raises(HomeAssistantError, match="Trigger daarom niet verstuurd"):
        await press(hass, 1, "starten")
    assert [d[2] for d in sent(client)] == [*ENABLE, RADA.arm(1)]
    assert state(hass, "desinfectie_ha") == "mislukt"


async def test_disinfect_trigger_unconfirmed(hass, monkeypatch):
    """Geen antwoord op Trigger: kan toch gestart zijn, dus niet 'mislukt' maar blijven volgen."""
    monkeypatch.setattr(DISINFECT, "REQUEST_TIMEOUT", 0.3)
    entry, client = await setup_box(hass)
    auto_reply(hass, entry, client, lambda req: rada_reply(req) if req == RADA.arm(1) else None)
    await press(hass, 1, "starten")
    assert state(hass, "desinfectie_ha") == "geaccepteerd"
    assert "niet bevestigd" in state(hass, "desinfectie_info")
    entry.runtime_data.async_handle_uplink(
        uplink({"box_1_valve_status": "thermische desinfectie", "box_1_valve_status_code": 6})
    )
    await hass.async_block_till_done()
    assert state(hass, "desinfectie_ha") == "bezig"


async def test_disinfect_abort_during_start(hass):
    """Afbreken wacht niet op een lopende start en houdt Trigger tegen."""
    entry, client = await setup_box(hass)
    auto_reply(hass, entry, client, lambda req: rada_reply(req) if req == RADA.abort(1) else None)
    task = hass.async_create_task(press(hass, 1, "starten"))
    await wait_sent(client, 3)
    async with asyncio.timeout(5):
        await press(hass, 1, "afbreken")
    entry.runtime_data.async_handle_uplink(uplink({}, f_port=10, payload=rada_reply(RADA.arm(1))))
    with pytest.raises(HomeAssistantError, match="afgebroken voordat Trigger"):
        await asyncio.wait_for(task, 5)
    assert [d[2] for d in sent(client)] == [*ENABLE, RADA.arm(1), RADA.abort(1)]
    assert state(hass, "desinfectie_ha") == "afgebroken"


async def test_disinfect_abort_during_enable(hass):
    """Afbreken tijdens het aanzetten: geen schrijfopdracht, geen Arm en geen Trigger meer."""
    entry, client = await setup_box(hass)
    auto_reply(hass, entry, client, lambda req: rada_reply(req) if req == RADA.abort(1) else None, config=None)
    task = hass.async_create_task(press(hass, 1, "starten"))
    await wait_sent(client, 1)
    async with asyncio.timeout(5):
        await press(hass, 1, "afbreken")
    entry.runtime_data.async_handle_uplink(uplink({}, f_port=10, payload=rada_reply(ENABLE[0], regs=CONFIG)))
    with pytest.raises(HomeAssistantError, match="afgebroken voordat Trigger"):
        await asyncio.wait_for(task, 5)
    assert [d[2] for d in sent(client)] == [ENABLE[0], RADA.abort(1)]
    assert state(hass, "desinfectie_ha") == "afgebroken"


async def test_disinfect_enable(hass):
    """Aanzetten verandert alleen bit 1, slaat over als het al aan staat, en stopt de start bij een fout."""
    entry, client = await setup_box(hass)

    # box 9 heeft een eigen looptijd (600 s); bit 0 (spoelen) blijft staan
    assert RADA.with_disinfection([1, 600, 5, 0, 1, 2, 0, 0]) == (3, 600, 5, 0, 1, 2, 0, 2)
    assert RADA.write_outlet_config(1, CONFIG_ON).hex() == "011000310008100002012c0005000000010002000000027489"

    # geweigerd: geen Arm
    auto_reply(hass, entry, client, lambda req: rada_reply(req, regs=CONFIG, exc=3 if req[1] == 0x10 else None), config=None)
    with pytest.raises(HomeAssistantError, match="desinfectie aanzetten mislukt: Modbus-fout 3"):
        await press(hass, 1, "starten")
    assert [d[2] for d in sent(client)] == ENABLE
    assert state(hass, "desinfectie_ha") == "mislukt"

    # staat al aan: niet opnieuw schrijven
    client.publish.reset_mock()
    auto_reply(hass, entry, client, rada_reply, config=CONFIG_ON)
    await press(hass, 1, "starten")
    assert [d[2] for d in sent(client)] == [ENABLE[0], RADA.arm(1), RADA.trigger(1)]
    assert state(hass, "desinfectie_ha") == "geaccepteerd"


async def test_disinfect_refused_and_abort(hass, monkeypatch):
    # geen freezer: met een stilstaande klok loopt REQUEST_TIMEOUT nooit af
    monkeypatch.setattr(DISINFECT, "REQUEST_TIMEOUT", 0.3)
    entry, client = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()

    # Rada weigert Arm (bijv. mengkraan niet uit): duidelijke fout
    auto_reply(hass, entry, client, lambda req: rada_reply(req, exc=3))
    with pytest.raises(HomeAssistantError, match=r"niet gestart: Modbus-fout 3 \(ongeldige waarde\)"):
        await press(hass, 1, "starten")
    assert state(hass, "desinfectie_ha") == "mislukt"

    # geen antwoord: fout, geen herhaling en geen Trigger
    auto_reply(hass, entry, client, lambda req: None)
    n = len(sent(client))
    with pytest.raises(HomeAssistantError, match="geen antwoord"):
        await press(hass, 1, "starten")
    assert len(sent(client)) == n + 3  # lezen, aanzetten, Arm

    # afbreken mag altijd: reg 308
    auto_reply(hass, entry, client, lambda req: rada_reply(req))
    await press(hass, 1, "afbreken")
    assert sent(client)[-1][2][:-2].hex() == "010601340001"
    assert state(hass, "desinfectie_ha") == "afgebroken"
    assert "heet water" in state(hass, "desinfectie_info")


async def test_disinfect_restart_keeps_job(hass, freezer):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")
    entry, client = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()
    auto_reply(hass, entry, client, lambda req: rada_reply(req))
    await press(hass, 1, "starten")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client2 = MagicMock()
    with patch.object(HUB, "build_client", return_value=client2):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    entry.runtime_data.connected = True
    auto_reply(hass, entry, client2, lambda req: rada_reply(req, regs=[0]))
    assert state(hass, "desinfectie_ha") == "geaccepteerd"
    # na herstart wordt na 5 min toch de status gecontroleerd
    freezer.move_to("2026-12-10 09:05:30+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert sent(client2)[0][2] == RADA.read_holding(1, 4, 1)


async def test_old_flush_entities_removed(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="x")
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    old = reg.async_get_or_create("button", DOMAIN, "klant-legionella_uc100-rada_box01_flush_start", config_entry=entry)
    keep = reg.async_get_or_create("sensor", DOMAIN, "klant-legionella_uc100-rada_box01_duty_flush_last", config_entry=entry)
    with patch.object(HUB, "build_client", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert reg.async_get(old.entity_id) is None
    assert reg.async_get(keep.entity_id) is not None


def test_rada_frames():
    assert RADA.crc16(bytes.fromhex("010300000001")) == 0x0A84
    assert RADA.encode_date(datetime(2013, 10, 4, 11, 28)) == 0x0D04A2B0  # voorbeeld uit de Rada-gids
    assert RADA.decode_date(0x0D04A2B0) == datetime(2013, 10, 4, 11, 28)
    assert RADA.decode_date(0) is None
    (r,) = RADA.parse_responses(RADA.write_single(5, 4, 0))
    assert (r.slave, r.function, r.address, r.exception) == (5, 6, 4, None)
    assert RADA.parse_responses(rada_reply(RADA.read_holding(1, 29, 1), regs=[410]))[0].values == (410,)
    # echt antwoord van box 1 op locatie (reg 280-291)
    real = bytes.fromhex("0103180001000300780140030c003c00000c561a0ac3ec1a0ac30c9df5")
    assert RADA.parse_responses(real)[0].values[:6] == (1, 3, 120, 320, 780, 60)
    exc = frame(bytes([5, 0x90, 3]))
    assert RADA.parse_responses(exc)[0].exception == 3
    assert RADA.parse_responses(b"\x05\x90\x03\x00\x00") == []  # foute CRC
    # echt antwoord van box 11 op de startopdracht: weigering + los foutframe van adres 0
    refused = RADA.parse_responses(bytes.fromhex("0b90032c030080035001"))
    assert [(x.slave, x.function, x.exception) for x in refused] == [(11, 0x10, 3), (0, 0, 3)]
    # Arm en Trigger samen in één uplink; afgekapt of beschadigd vervolg telt niet mee
    both = RADA.arm(11) + RADA.trigger(11)
    assert [x.address for x in RADA.parse_responses(both)] == [306, 307]
    assert [x.address for x in RADA.parse_responses(both[:-1])] == [306]
    assert RADA.parse_responses(real[:-1]) == []


def test_downlink_generator():
    sys.path.insert(0, str(REPO / "tools"))
    gen = importlib.import_module("uc100_downlinks")
    cmds = gen.box_commands(11, names=False, alarms=True)
    joined = b"".join(cmds)
    assert gen.channel_cmd(1, 1, 290, 0x26).hex() == "ffef010101220126" "01"
    assert gen.channel_cmd(22, 11, 4, 0x10) in cmds
    assert gen.delete_cmd(23) in cmds and gen.delete_cmd(32) in cmds and gen.delete_cmd(22) not in cmds
    assert joined.count(b"\xf9\x7d") == 22
    assert gen.modbus_cmd().hex() == "f979" "3200" "f401" "03" "10" "0a"
    assert all(len(m) <= gen.MAX_BYTES for m in gen.pack(cmds))


async def test_config_flow(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] == "form"
    with patch.object(FLOW, "test_connection", return_value="invalid_auth"):
        r2 = await hass.config_entries.flow.async_configure(result["flow_id"], DATA)
    assert r2["errors"] == {"base": "invalid_auth"}
    with patch.object(FLOW, "test_connection", return_value=None), \
         patch.object(HUB, "build_client", return_value=MagicMock()):
        r3 = await hass.config_entries.flow.async_configure(result["flow_id"], DATA)
        await hass.async_block_till_done()
    assert r3["type"] == "create_entry" and r3["title"] == "TTN klant-legionella"


async def test_options_and_device_filter(hass):
    def knop(devreg):
        found = devreg.async_get_devices(identifiers={(DOMAIN, "klant-legionella_knop-1")})
        return found[0] if found else None

    entry, _ = await setup(hass)
    hub = entry.runtime_data
    hub.async_handle_uplink(uplink(DECODED))
    hub.async_handle_uplink(uplink({"temperature": 21.5, "battery": 90}, "knop-1"))
    await hass.async_block_till_done()
    devreg = dr.async_get(hass)
    assert knop(devreg)

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] == "form" and flow["step_id"] == "init"
    assert flow["data_schema"].schema["devices"].config["options"] == ["knop-1", "uc100-rada"]

    with patch.object(HUB, "build_client", return_value=MagicMock()):
        done = await hass.config_entries.options.async_configure(flow["flow_id"], {"devices": ["uc100-rada"]})
        await hass.async_block_till_done()
    assert done["type"] == "create_entry"
    assert entry.options == {"devices": ["uc100-rada"]}

    # knop-1 weg, Rada-boxen (subapparaten van uc100-rada) blijven
    assert knop(devreg) is None
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "klant-legionella_knop-1_temperature") is None
    assert hass.states.get("sensor.rada_box_1_mengkraan_status").state == "aan"


async def test_stale_unavailable(hass, freezer):
    entry, _ = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=3, minutes=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_mengkraan_status").state == STATE_UNAVAILABLE
