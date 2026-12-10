"""Config flow: TTN host, application id en API key."""

from __future__ import annotations

import logging
import threading
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_API_KEY,
    CONF_APP_ID,
    CONF_DEVICES,
    CONF_FLUSH_MINUTES,
    CONF_HOST,
    CONF_LEAD_MINUTES,
    CONF_SAFETY,
    CONF_SETPOINT,
    CONF_TIMEOUT_HOURS,
    DEFAULT_BOXES,
    DEFAULT_FLUSH_MINUTES,
    DEFAULT_HOST,
    DEFAULT_LEAD_MINUTES,
    DEFAULT_PORT,
    DEFAULT_SETPOINT,
    DEFAULT_TIMEOUT_HOURS,
    DOMAIN,
)
from .hub import build_client

_LOGGER = logging.getLogger(__name__)


def test_connection(host: str, app_id: str, api_key: str) -> str | None:
    """Try to log in on TTN MQTT. Returns an error key or None (blocking)."""
    result: dict[str, Any] = {}
    done = threading.Event()

    def on_connect(client, userdata, flags, reason_code, properties):
        result["failure"] = reason_code.is_failure
        done.set()

    try:
        client = build_client(host, app_id, api_key)
        client.on_connect = on_connect
        client.connect(host, DEFAULT_PORT, keepalive=30)
    except Exception:  # noqa: BLE001 - DNS/TLS/socket errors
        _LOGGER.exception("Kan TTN MQTT niet bereiken")
        return "cannot_connect"
    client.loop_start()
    try:
        if not done.wait(15):
            return "cannot_connect"
        return "invalid_auth" if result.get("failure") else None
    finally:
        client.disconnect()
        client.loop_stop()


class TTNAutoSensorsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return TTNAutoSensorsOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            app_id = user_input[CONF_APP_ID].strip()
            user_input[CONF_APP_ID] = app_id
            await self.async_set_unique_id(f"{user_input[CONF_HOST]}_{app_id}")
            self._abort_if_unique_id_configured()
            error = await self.hass.async_add_executor_job(
                test_connection, user_input[CONF_HOST], app_id, user_input[CONF_API_KEY]
            )
            if error:
                errors["base"] = error
            else:
                return self.async_create_entry(title=f"TTN {app_id}", data=user_input)

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
                vol.Required(CONF_APP_ID): str,
                vol.Required(CONF_API_KEY): str,
                vol.Required(CONF_TIMEOUT_HOURS, default=DEFAULT_TIMEOUT_HOURS): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=72)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class TTNAutoSensorsOptionsFlow(OptionsFlow):
    """Stap 1: devicefilter. Stap 2: spoelinstellingen en veiligheidssensoren per box."""

    def __init__(self) -> None:
        self._options: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            devices = sorted({d.strip() for d in user_input.get(CONF_DEVICES, []) if d.strip()})
            self._options = {**self.config_entry.options, CONF_DEVICES: devices}
            return await self.async_step_flush()

        current = list(self.config_entry.options.get(CONF_DEVICES) or [])
        hub = getattr(self.config_entry, "runtime_data", None)
        known = set(current)
        if hub is not None:
            known |= hub.seen
        schema = vol.Schema(
            {
                vol.Optional(CONF_DEVICES, default=current): SelectSelector(
                    SelectSelectorConfig(
                        options=sorted(known),
                        multiple=True,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_flush(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            opts = {k: v for k, v in self._options.items() if not k.startswith("box_")}
            for key, value in user_input.items():
                if key.startswith("box_"):
                    if value:
                        opts[key] = list(value)
                else:
                    opts[key] = int(value) if key != CONF_SETPOINT else float(value)
            return self.async_create_entry(data=opts)

        opts = self._options
        hub = getattr(self.config_entry, "runtime_data", None)
        boxes = sorted({d["info"]["box"] for d in hub.box_devices().values()}) if hub else []
        boxes = boxes or list(range(1, DEFAULT_BOXES + 1))

        def number(minimum: float, maximum: float, step: float, unit: str) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(
                    min=minimum, max=maximum, step=step, unit_of_measurement=unit, mode=NumberSelectorMode.BOX
                )
            )

        fields: dict[Any, Any] = {
            vol.Required(CONF_FLUSH_MINUTES, default=opts.get(CONF_FLUSH_MINUTES, DEFAULT_FLUSH_MINUTES)): number(1, 60, 1, "min"),
            vol.Required(CONF_LEAD_MINUTES, default=opts.get(CONF_LEAD_MINUTES, DEFAULT_LEAD_MINUTES)): number(1, 10, 1, "min"),
            vol.Required(CONF_SETPOINT, default=opts.get(CONF_SETPOINT, DEFAULT_SETPOINT)): number(30, 45, 0.5, "°C"),
        }
        safety = EntitySelector(EntitySelectorConfig(domain=["lock", "binary_sensor"], multiple=True))
        for box in boxes:
            key = CONF_SAFETY.format(box)
            fields[vol.Optional(key, description={"suggested_value": opts.get(key, [])})] = safety
        return self.async_show_form(
            step_id="flush",
            data_schema=vol.Schema(fields),
            description_placeholders={"boxes": ", ".join(str(b) for b in boxes)},
        )
