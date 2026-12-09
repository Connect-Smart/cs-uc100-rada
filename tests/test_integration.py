import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from homeassistant import config_entries
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ttn_autosensors.const import DOMAIN

DECODED = json.loads((Path(__file__).parent / "decoded.json").read_text())
DATA = {"host": "eu1.cloud.thethings.network", "app_id": "klant-legionella", "api_key": "NNSXS.TEST", "timeout_hours": 3}


def uplink(decoded):
    return {
        "end_device_ids": {"device_id": "uc100-rada", "dev_eui": "24E124000000AAAA"},
        "uplink_message": {
            "f_cnt": 12,
            "decoded_payload": decoded,
            "rx_metadata": [{"rssi": -101, "snr": 6.5}, {"rssi": -90, "snr": 9}],
            "settings": {"data_rate": {"lora": {"spreading_factor": 7}}},
            "version_ids": {"brand_id": "milesight-iot", "model_id": "uc100"},
        },
    }


async def setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="x")
    entry.add_to_hass(hass)
    with patch("custom_components.ttn_autosensors.hub.build_client", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_auto_entities(hass):
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    entry = await setup(hass)
    hub = entry.runtime_data
    assert hass.states.async_all() == []

    hub.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()

    states = {s.entity_id: s for s in hass.states.async_all()}
    print("\n".join(f"{k} = {v.state} {v.attributes.get('unit_of_measurement','')}" for k, v in sorted(states.items())))

    temp = states["sensor.uc100_rada_watertemperatuur"]
    assert temp.state == "38.3" and temp.attributes["unit_of_measurement"] == "°C"
    assert states["sensor.uc100_rada_tappunt_3_spoelresultaat"].state == "storing: geen warm water"
    assert states["binary_sensor.uc100_rada_spoelstoring"].state == "on"
    assert states["binary_sensor.uc100_rada_tappunt_1_water_loopt"].state == "on"
    assert states["sensor.uc100_rada_laatste_spoelbeurt"].state == "2026-11-09T01:00:00+00:00"  # 02:00 Amsterdam
    assert states["sensor.uc100_rada_rssi"].state == "-90"
    assert states["sensor.uc100_rada_spreading_factor"].state == "SF7"

    # *_code velden bestaan maar staan standaard uit
    reg = er.async_get(hass)
    code = reg.async_get_entity_id("sensor", DOMAIN, "klant-legionella_uc100-rada_valve_status_code")
    assert code and reg.async_get(code).disabled

    # tweede uplink: storing weg, nieuw onbekend veld -> nieuwe entiteit
    second = dict(DECODED, duty_flush_fault=False, modbus_read_errors=0, extra_veld=5)
    hub.async_handle_uplink(uplink(second))
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.uc100_rada_spoelstoring").state == "off"
    assert hass.states.get("sensor.uc100_rada_extra_veld").state == "5"

    # herstart: entiteiten komen terug uit opslag zonder nieuwe uplink
    n = len(hass.states.async_all())
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with patch("custom_components.ttn_autosensors.hub.build_client", return_value=MagicMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get("sensor.uc100_rada_watertemperatuur").state == "38.3"
    assert len([s for s in hass.states.async_all() if s.state != STATE_UNAVAILABLE]) == n


async def test_stale_unavailable(hass, freezer):
    entry = await setup(hass)
    entry.runtime_data.async_handle_uplink(uplink(DECODED))
    await hass.async_block_till_done()
    from datetime import timedelta
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    from homeassistant.util import dt as dt_util
    freezer.tick(timedelta(hours=3, minutes=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("sensor.uc100_rada_watertemperatuur").state == STATE_UNAVAILABLE


async def test_config_flow(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] == "form"
    with patch("custom_components.ttn_autosensors.config_flow.test_connection", return_value="invalid_auth"):
        r2 = await hass.config_entries.flow.async_configure(result["flow_id"], DATA)
    assert r2["errors"] == {"base": "invalid_auth"}
    with patch("custom_components.ttn_autosensors.config_flow.test_connection", return_value=None), \
         patch("custom_components.ttn_autosensors.hub.build_client", return_value=MagicMock()):
        r3 = await hass.config_entries.flow.async_configure(result["flow_id"], DATA)
        await hass.async_block_till_done()
    assert r3["type"] == "create_entry" and r3["title"] == "TTN klant-legionella"
