"""MQTT connection to The Things Network and per-device state."""

from __future__ import annotations

import base64
from datetime import timedelta
import json
import logging
import re
import ssl
from typing import Any

import paho.mqtt.client as mqtt

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .rada import PASSTHROUGH_PORT
from .const import (
    CONF_API_KEY,
    CONF_APP_ID,
    CONF_DEVICES,
    CONF_HOST,
    CONF_TIMEOUT_HOURS,
    DEFAULT_PORT,
    DEFAULT_TIMEOUT_HOURS,
    DOMAIN,
    SIGNAL_NEW_FIELDS,
    SIGNAL_UPDATE,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


def build_client(host: str, app_id: str, api_key: str) -> mqtt.Client:
    """Create a TLS MQTT client for TTN (blocking: run in executor)."""
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(f"{app_id}@ttn", api_key)
    client.tls_set_context(ssl.create_default_context())
    client.reconnect_delay_set(min_delay=5, max_delay=300)
    return client


def uplink_topic(app_id: str) -> str:
    return f"v3/{app_id}@ttn/devices/+/up"


def downlink_topic(app_id: str, device_id: str) -> str:
    return f"v3/{app_id}@ttn/devices/{device_id}/down/push"


# velden "box_<N>_<veld>" uit de decoder horen bij een Rada Sensor Box (eigen HA-apparaat)
BOX_FIELD = re.compile(r"^box_(\d+)_(.+)$")
BOX_SUFFIX = re.compile(r"_box(\d+)$")


def box_device_id(parent: str, box: int) -> str:
    return f"{parent}_box{box:02d}"


def base_device_id(device_id: str) -> str:
    """TTN device_id van een (sub)apparaat: 'rada-modbus_box03' -> 'rada-modbus'."""
    return BOX_SUFFIX.sub("", device_id)


def split_box_fields(fields: dict[str, Any]) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    base: dict[str, Any] = {}
    boxes: dict[int, dict[str, Any]] = {}
    for key, value in fields.items():
        m = BOX_FIELD.match(key)
        if m:
            boxes.setdefault(int(m.group(1)), {})[m.group(2)] = value
        else:
            base[key] = value
    return base, boxes


def parse_uplink(raw: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
    """Return (device_id, fields, device_info) from a TTN v3 uplink message.

    device_info bevat ook f_port en de ruwe bytes (frm_payload) voor pass-through-antwoorden.
    """
    ids = raw.get("end_device_ids") or {}
    device_id = ids.get("device_id")
    up = raw.get("uplink_message")
    if not device_id or not isinstance(up, dict):
        return None

    fields: dict[str, Any] = dict(up.get("decoded_payload") or {})

    rx = up.get("rx_metadata") or []
    if rx:
        best = max(rx, key=lambda r: r.get("rssi", -999))
        if "rssi" in best:
            fields["rssi"] = best["rssi"]
        if "snr" in best:
            fields["snr"] = best["snr"]
    sf = (((up.get("settings") or {}).get("data_rate") or {}).get("lora") or {}).get(
        "spreading_factor"
    )
    if sf:
        fields["spreading_factor"] = f"SF{sf}"
    if "f_cnt" in up:
        fields["frame_counter"] = up["f_cnt"]

    version = up.get("version_ids") or {}
    info = {
        "dev_eui": ids.get("dev_eui"),
        "manufacturer": version.get("brand_id"),
        "model": version.get("model_id"),
    }
    try:
        payload = base64.b64decode(up.get("frm_payload") or "")
    except ValueError:
        payload = b""
    return device_id, fields, {**info, "f_port": up.get("f_port"), "payload": payload}


def device_info(hub: "TTNHub", device_id: str) -> DeviceInfo:
    """Apparaat in HA: een TTN-device, of een Rada-box onder zijn UC100."""
    info = hub.devices.get(device_id, {}).get("info", {})
    result = DeviceInfo(
        identifiers={(DOMAIN, f"{hub.app_id}_{device_id}")},
        name=info.get("name") or device_id,
        manufacturer=info.get("manufacturer") or "The Things Network",
        model=info.get("model") or "LoRaWAN-apparaat",
    )
    if info.get("dev_eui"):
        result["serial_number"] = info["dev_eui"]
    if info.get("parent"):
        parent_ident = (DOMAIN, f"{hub.app_id}_{info['parent']}")
        if "via_device_id" in DeviceInfo.__annotations__:  # HA 2026.x: id van het geregistreerde apparaat
            registry = dr.async_get(hub.hass)
            parent = registry.async_get_device_by_identifier(parent_ident, hub.entry.entry_id)
            if parent is not None:
                result["via_device_id"] = parent.id
        else:
            result["via_device"] = parent_ident
    return result


class TTNHub:
    """Keeps the MQTT connection and the last known values per device."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.app_id: str = entry.data[CONF_APP_ID]
        self.timeout = timedelta(
            hours=entry.data.get(CONF_TIMEOUT_HOURS, DEFAULT_TIMEOUT_HOURS)
        )
        self.devices: dict[str, dict[str, Any]] = {}
        # alle device_ids die ooit in deze applicatie gezien zijn (voor het optiesscherm)
        self.seen: set[str] = set()
        self.allowed: set[str] = set(entry.options.get(CONF_DEVICES) or [])
        self.connected = False
        self._client: mqtt.Client | None = None
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._unsub_timer = None
        # wordt gezet door __init__ (DisinfectionManager); los te testen zonder
        self.disinfect = None
        self.stored_jobs: dict[str, Any] = {}

    # ---------- lifecycle ----------
    async def async_start(self) -> None:
        stored = await self._store.async_load()
        if stored:
            self.devices = stored.get("devices", {})
            self.seen = set(stored.get("seen", [])) | {base_device_id(d) for d in self.devices}
            self.stored_jobs = stored.get("disinfect", {})
        # devices die buiten het filter vallen niet meer bijhouden
        self.devices = {k: v for k, v in self.devices.items() if self.wants(k)}
        # eerst de UC100's, dan de boxen (via_device moet al bestaan)
        for device_id in sorted(self.devices, key=lambda d: bool(self.devices[d]["info"].get("parent"))):
            self._register(device_id)

        data = self.entry.data
        self._client = await self.hass.async_add_executor_job(
            build_client, data[CONF_HOST], self.app_id, data[CONF_API_KEY]
        )
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        await self.hass.async_add_executor_job(self._connect, data[CONF_HOST])

        # periodiek de beschikbaarheid herberekenen
        self._unsub_timer = async_track_time_interval(
            self.hass, self._async_tick, timedelta(minutes=5)
        )

    def _connect(self, host: str) -> None:
        assert self._client
        self._client.connect_async(host, DEFAULT_PORT, keepalive=60)
        self._client.loop_start()

    async def async_stop(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
        if self._client:
            client = self._client
            self._client = None

            def _stop() -> None:
                client.disconnect()
                client.loop_stop()

            await self.hass.async_add_executor_job(_stop)
        await self._store.async_save(self._data_to_save())

    # ---------- MQTT callbacks (paho thread) ----------
    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            _LOGGER.error("TTN MQTT verbinding geweigerd: %s", reason_code)
            return
        _LOGGER.info("Verbonden met TTN MQTT voor %s", self.app_id)
        client.subscribe(uplink_topic(self.app_id))
        self.hass.loop.call_soon_threadsafe(self._set_connected, True)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        _LOGGER.warning("TTN MQTT verbinding verbroken: %s", reason_code)
        self.hass.loop.call_soon_threadsafe(self._set_connected, False)

    def _on_message(self, client, userdata, msg) -> None:
        try:
            raw = json.loads(msg.payload)
        except ValueError:
            _LOGGER.debug("Ongeldig bericht op %s", msg.topic)
            return
        self.hass.loop.call_soon_threadsafe(self.async_handle_uplink, raw)

    # ---------- event loop ----------
    @callback
    def _set_connected(self, value: bool) -> None:
        self.connected = value

    @callback
    def async_handle_uplink(self, raw: dict[str, Any]) -> None:
        parsed = parse_uplink(raw)
        if parsed is None:
            return
        device_id, fields, info = parsed
        f_port = info.pop("f_port", None)
        payload = info.pop("payload", b"")
        if device_id not in self.seen:
            self.seen.add(device_id)
            self._store.async_delay_save(self._data_to_save, 30)
        if not self.wants(device_id):
            return

        # antwoord van een Rada op een pass-through-opdracht: geen entiteiten, naar de desinfectiemodule
        if f_port == PASSTHROUGH_PORT:
            if self.disinfect is not None:
                self.disinfect.handle_response(device_id, payload)
            return

        now = dt_util.utcnow().isoformat()
        base, boxes = split_box_fields(fields)
        self._update_device(device_id, base, info, now)
        for box, box_fields in sorted(boxes.items()):
            box_info = {
                "name": f"Rada box {box}",
                "manufacturer": "Rada",
                "model": "Outlook Sensor Box",
                "parent": device_id,
                "box": box,
            }
            self._update_device(box_device_id(device_id, box), box_fields, box_info, now)
        if self.disinfect is not None and boxes:
            self.disinfect.handle_box_update(device_id, sorted(boxes))
        self._store.async_delay_save(self._data_to_save, 30)

    @callback
    def _update_device(
        self, device_id: str, fields: dict[str, Any], info: dict[str, Any], now: str
    ) -> None:
        dev = self.devices.setdefault(device_id, {"fields": {}, "info": {}})
        old_info = dict(dev["info"])
        dev["info"].update({k: v for k, v in info.items() if v is not None and v != ""})
        if dev["info"] != old_info or not dev["fields"]:
            self._register(device_id)
        fields = {**fields, "last_seen": now}
        dev["last_seen"] = now
        self.set_fields(device_id, fields)

    @callback
    def _register(self, device_id: str) -> None:
        """Apparaat in het HA-register zetten voordat entiteiten ernaar verwijzen."""
        dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id, **device_info(self, device_id)
        )

    @callback
    def set_fields(self, device_id: str, fields: dict[str, Any]) -> None:
        """Velden bijwerken en HA laten weten (ook gebruikt door de spoelmodule)."""
        dev = self.devices.setdefault(device_id, {"fields": {}, "info": {}})
        new_keys = [k for k in fields if k not in dev["fields"]]
        dev["fields"].update(fields)
        if new_keys:
            async_dispatcher_send(
                self.hass, SIGNAL_NEW_FIELDS.format(self.entry.entry_id), device_id, new_keys
            )
        async_dispatcher_send(self.hass, SIGNAL_UPDATE.format(self.entry.entry_id), device_id)

    async def async_send_downlink(self, device_id: str, port: int, payload: bytes) -> None:
        """Downlink in de TTN-wachtrij zetten (push). Vereist API-key met recht 'Write downlink'."""
        if self._client is None or not self.connected:
            raise ConnectionError("geen verbinding met TTN")
        message = json.dumps(
            {
                "downlinks": [
                    {
                        "f_port": port,
                        "frm_payload": base64.b64encode(payload).decode(),
                        "priority": "HIGH",
                    }
                ]
            }
        )
        client = self._client
        topic = downlink_topic(self.app_id, device_id)
        info = await self.hass.async_add_executor_job(client.publish, topic, message, 1)
        if getattr(info, "rc", 0):
            raise ConnectionError(f"publiceren mislukt (rc={info.rc})")
        _LOGGER.debug("Downlink naar %s poort %s: %s", device_id, port, payload.hex())

    @callback
    def _async_tick(self, _now) -> None:
        for device_id in self.devices:
            async_dispatcher_send(
                self.hass, SIGNAL_UPDATE.format(self.entry.entry_id), device_id
            )

    @callback
    def wants(self, device_id: str) -> bool:
        """True als dit device entiteiten mag krijgen (filter leeg = alles). Boxen volgen hun UC100."""
        return not self.allowed or base_device_id(device_id) in self.allowed

    @callback
    def box_devices(self) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in self.devices.items() if v.get("info", {}).get("box")}

    @callback
    def is_fresh(self, device_id: str) -> bool:
        last = self.devices.get(device_id, {}).get("last_seen")
        parsed = dt_util.parse_datetime(last) if last else None
        return bool(parsed and dt_util.utcnow() - parsed < self.timeout)

    def _data_to_save(self) -> dict[str, Any]:
        data = {"devices": self.devices, "seen": sorted(self.seen)}
        if self.disinfect is not None:
            data["disinfect"] = self.disinfect.jobs
        return data

    @callback
    def async_schedule_save(self) -> None:
        self._store.async_delay_save(self._data_to_save, 5)
