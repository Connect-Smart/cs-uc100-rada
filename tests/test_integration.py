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

DECODED = json.loads((Path(__file__).parent / "decoded.json").read_text())
DATA = {"host": "eu1.cloud.thethings.network", "app_id": "klant-legionella", "api_key": "NNSXS.TEST", "timeout_hours": 3}
LOCK = "lock.badkamer_1"
DOOR = "binary_sensor.deur_badkamer_1"
OPTIONS = {"box_1_safety": [LOCK, DOOR], "flush_minutes": 15, "lead_minutes": 2, "setpoint": 38.0}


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
    assert "button.rada_box_1_spoelbeurt_starten" in states
    assert "button.rada_box_1_spoelbeurt_stoppen" in states
    assert "button.uc100_rada_spoelbeurt_starten" not in states

    # herstart: alles komt terug uit opslag
    n = len(hass.states.async_all())
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch.object(HUB, "build_client", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_mengkraan_status").state == "aan"
    assert len([s for s in hass.states.async_all() if s.state != STATE_UNAVAILABLE]) == n


async def test_flush_full_cycle(hass, freezer):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")  # 10:00 Amsterdam
    entry, client = await setup(hass, OPTIONS)
    hub = entry.runtime_data
    hub.async_handle_uplink(uplink(DECODED))
    hass.states.async_set(LOCK, "locked")
    hass.states.async_set(DOOR, "off")
    await hass.async_block_till_done()

    await hass.services.async_call("button", "press", {"entity_id": "button.rada_box_1_spoelbeurt_starten"}, blocking=True)
    now = dt_util.now()
    settings = RADA.FlushSettings(duration_s=900, setpoint_c=38.0)
    downs = sent(client)
    assert downs == [
        ("v3/klant-legionella@ttn/devices/uc100-rada/down/push", 10, RADA.set_clock(1, now)),
        ("v3/klant-legionella@ttn/devices/uc100-rada/down/push", 10, RADA.flush_block(1, 1, 10 * 60 + 3, settings)),
    ]
    # inhoud van het spoelprogramma: type 1, 1 dag, 900 s, 38,0 °C, 10:03, 60 s
    assert downs[1][2].hex() == "011001180006" "0c" "0001" "0001" "0384" "017c" "025b" "003c" + downs[1][2][-2:].hex()
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "gepland"

    # nog een keer drukken mag niet
    with pytest.raises(HomeAssistantError, match="loopt al"):
        await hass.services.async_call("button", "press", {"entity_id": "button.rada_box_1_spoelbeurt_starten"}, blocking=True)

    # Rada bevestigt het schrijven (FC16-echo op reg 280) via pass-through
    echo = bytes.fromhex("011001180006")
    echo += RADA.crc16(echo).to_bytes(2, "little")
    hub.async_handle_uplink(uplink({"passthrough_response": echo.hex()}, f_port=10, payload=echo))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "gepland (bevestigd)"

    # melding bij verandering: box 1 spoelt
    hub.async_handle_uplink(uplink({"box_1_valve_status": "spoelen (duty flush)", "box_1_valve_status_code": 4}))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "bezig"

    # na 10:03 + 1 min + 15 min + 3 min marge wordt het programma uitgezet (type 0)
    freezer.move_to("2026-12-10 09:22:30+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert sent(client)[-1][2] == RADA.flush_block(1, 0, 10 * 60 + 3, settings)
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "wacht op resultaat"

    # rapport met nieuwe spoeldatum + resultaat
    done = dict(DECODED, box_1_duty_flush_last="2026-12-10T10:03:00", box_1_valve_status="pauze", box_1_valve_status_code=3)
    hub.async_handle_uplink(uplink(done))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "klaar"
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_info").state == "resultaat tappunt 1: OK"
    assert len(sent(client)) == 3


async def test_flush_refused(hass, freezer):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")
    entry, client = await setup(hass, OPTIONS)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    hass.states.async_set(LOCK, "unlocked")
    hass.states.async_set(DOOR, "off")
    await hass.async_block_till_done()

    async def press(box):
        await hass.services.async_call("button", "press", {"entity_id": f"button.rada_box_{box}_spoelbeurt_starten"}, blocking=True)

    with pytest.raises(HomeAssistantError, match="niet veilig: lock.badkamer_1 = unlocked"):
        await press(1)
    with pytest.raises(HomeAssistantError, match="vorige spoelbeurt gaf een storing"):
        await press(2)
    with pytest.raises(HomeAssistantError, match="niet bereikbaar"):
        await press(3)
    # spoelbeurt van vannacht 02:00: binnen 24 uur weigeren
    hass.states.async_set(LOCK, "locked")
    entry.runtime_data.async_handle_uplink(uplink({"box_1_duty_flush_last": "2026-12-10T02:00:00"}))
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="binnen 24 uur"):
        await press(1)
    assert client.publish.call_count == 0


async def test_flush_safety_stop(hass, freezer):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")
    entry, client = await setup(hass, OPTIONS)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    hass.states.async_set(LOCK, "locked")
    hass.states.async_set(DOOR, "off")
    await hass.async_block_till_done()
    await hass.services.async_call("button", "press", {"entity_id": "button.rada_box_1_spoelbeurt_starten"}, blocking=True)

    hass.states.async_set(DOOR, "on")  # deur gaat open
    await hass.async_block_till_done()
    downs = sent(client)
    assert downs[2][2] == RADA.stop_valve(1) == bytes.fromhex("010600040000") + downs[2][2][-2:]
    assert downs[3][2][:8] == bytes.fromhex("0110011800060c00")  # type 0 = uit
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "gestopt"
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_info").state == f"veiligheid: {DOOR}"

    # timers zijn weg: later niets meer versturen
    freezer.move_to("2026-12-10 10:30:00+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert len(sent(client)) == 4


async def test_flush_restart_keeps_job(hass, freezer):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to("2026-12-10 09:00:00+00:00")
    entry, client = await setup(hass, OPTIONS)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    hass.states.async_set(LOCK, "locked")
    hass.states.async_set(DOOR, "off")
    await hass.async_block_till_done()
    await hass.services.async_call("button", "press", {"entity_id": "button.rada_box_1_spoelbeurt_starten"}, blocking=True)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client2 = MagicMock()
    client2.publish.return_value = MagicMock(rc=0)
    with patch.object(HUB, "build_client", return_value=client2):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    entry.runtime_data.connected = True
    assert hass.states.get("sensor.rada_box_1_spoelbeurt_ha").state == "gepland"
    # na herstart wordt het programma toch op tijd uitgezet
    freezer.move_to("2026-12-10 09:22:30+00:00")
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert sent(client2)[-1][2][:8] == bytes.fromhex("0110011800060c00")


def test_rada_frames():
    assert RADA.crc16(bytes.fromhex("010300000001")) == 0x0A84
    assert RADA.encode_date(datetime(2013, 10, 4, 11, 28)) == 0x0D04A2B0  # voorbeeld uit de Rada-gids
    r = RADA.parse_response(RADA.write_single(5, 4, 0))
    assert (r.slave, r.function, r.address, r.exception) == (5, 6, 4, None)
    exc = bytes([5, 0x90, 3])
    exc += RADA.crc16(exc).to_bytes(2, "little")
    assert RADA.parse_response(exc).exception == 3
    assert RADA.parse_response(b"\x05\x90\x03\x00\x00") is None  # foute CRC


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

    step2 = await hass.config_entries.options.async_configure(flow["flow_id"], {"devices": ["uc100-rada"]})
    assert step2["step_id"] == "flush"
    keys = [str(k) for k in step2["data_schema"].schema]
    assert keys == ["flush_minutes", "lead_minutes", "setpoint", "box_1_safety", "box_2_safety", "box_3_safety"]

    with patch.object(HUB, "build_client", return_value=MagicMock()):
        done = await hass.config_entries.options.async_configure(
            step2["flow_id"], {"flush_minutes": 10, "lead_minutes": 3, "setpoint": 40, "box_1_safety": [LOCK]}
        )
        await hass.async_block_till_done()
    assert done["type"] == "create_entry"
    assert entry.options == {"devices": ["uc100-rada"], "flush_minutes": 10, "lead_minutes": 3, "setpoint": 40.0, "box_1_safety": [LOCK]}

    # knop-1 weg, Rada-boxen (subapparaten van uc100-rada) blijven
    assert knop(devreg) is None
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "klant-legionella_knop-1_temperature") is None
    assert hass.states.get("sensor.rada_box_1_mengkraan_status").state == "aan"
    assert entry.runtime_data.flush.settings.duration_s == 600


async def test_stale_unavailable(hass, freezer):
    entry, _ = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=3, minutes=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rada_box_1_mengkraan_status").state == STATE_UNAVAILABLE
