"""Sensors created from decoded payload fields."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import TTNFieldEntity, setup_platform
from .fields import SENSOR


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    setup_platform(hass, entry, async_add_entities, SENSOR, TTNSensor)


class TTNSensor(TTNFieldEntity, SensorEntity):
    """Numeric, text or timestamp field."""

    def __init__(self, hub, device_id, key, meta) -> None:
        super().__init__(hub, device_id, key, meta)
        self._attr_native_unit_of_measurement = meta.unit
        self._attr_state_class = meta.state_class

    @property
    def native_value(self) -> Any:
        value = self.raw_value
        if value is None:
            return None
        if self.meta.device_class == SensorDeviceClass.TIMESTAMP:
            return _to_datetime(value)
        if isinstance(value, bool):
            return str(value)
        return value


def _to_datetime(value: Any) -> datetime | None:
    parsed = dt_util.parse_datetime(str(value))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        # tijden uit het apparaat (bijv. Rada-klok) zijn lokale tijd
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed
