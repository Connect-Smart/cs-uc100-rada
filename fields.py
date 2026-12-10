"""Metadata for known decoded_payload fields.

Onbekende velden krijgen automatisch een generieke entiteit:
bool -> binary_sensor, getal/tekst -> sensor. Hier staat alleen de
"mooiere" weergave (naam, eenheid, device class) voor bekende velden.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.helpers.entity import EntityCategory

SENSOR = "sensor"
BINARY_SENSOR = "binary_sensor"


@dataclass(frozen=True)
class FieldMeta:
    """Presentation of one field."""

    name: str
    platform: str = SENSOR
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    icon: str | None = None
    category: EntityCategory | None = None
    enabled: bool = True


# Velden die nooit een entiteit worden.
IGNORED = {
    "power_on", "reset_event", "protocol_version", "tsl_version", "history",
    "passthrough_response", "last_change_box",
}

HOURS = {
    "unit": UnitOfTime.HOURS,
    "device_class": SensorDeviceClass.DURATION,
    "state_class": SensorStateClass.MEASUREMENT,
}
DIAG = EntityCategory.DIAGNOSTIC

KNOWN: dict[str, FieldMeta] = {
    # --- Rada Outlook ---
    "valve_status": FieldMeta("Mengkraan status", icon="mdi:valve"),
    "valve_temperature": FieldMeta(
        "Watertemperatuur",
        unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    "valve_error": FieldMeta("Mengkraan storing", icon="mdi:alert-circle-outline"),
    "valve_hours_unused": FieldMeta("Uren niet gebruikt (alle tappunten)", **HOURS),
    "duty_flush_last": FieldMeta(
        "Laatste spoelbeurt", device_class=SensorDeviceClass.TIMESTAMP
    ),
    "duty_flush_type": FieldMeta(
        "Spoelprogramma", icon="mdi:calendar-sync", category=DIAG
    ),
    "duty_flush_fault": FieldMeta(
        "Spoelstoring", platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.PROBLEM
    ),
    "hours_since_disinfection": FieldMeta("Uren sinds thermische desinfectie", **HOURS),
    "disinfection_last": FieldMeta(
        "Laatste thermische desinfectie", device_class=SensorDeviceClass.TIMESTAMP
    ),
    "disinfection_result": FieldMeta(
        "Resultaat thermische desinfectie", icon="mdi:thermometer-check"
    ),
    "outlook_status": FieldMeta("Statusregister (ruw)", category=DIAG, enabled=False),
    "pump_active": FieldMeta("Pomp", platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.RUNNING),
    "fan_active": FieldMeta("Ventilator", platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.RUNNING),
    "disinfection_pir_active": FieldMeta(
        "Aanwezigheid (desinfectie-PIR)", platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.OCCUPANCY
    ),
    "key_switch_active": FieldMeta(
        "Onderhoudsschakelaar", platform=BINARY_SENSOR, icon="mdi:key", category=DIAG
    ),
    "modbus_read_errors": FieldMeta(
        "Modbus leesfouten", icon="mdi:lan-disconnect", state_class=SensorStateClass.MEASUREMENT, category=DIAG
    ),
    "modbus_failed_fields": FieldMeta("Modbus mislukte boxen", icon="mdi:lan-disconnect", category=DIAG),
    "modbus_ok": FieldMeta(
        "Modbus verbinding", platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.CONNECTIVITY, category=DIAG
    ),
    # --- thermische desinfectie vanuit HA (disinfect.py) ---
    "disinfection_job": FieldMeta("Desinfectie (HA)", icon="mdi:thermometer-high"),
    "disinfection_job_start": FieldMeta("Desinfectie gestart om", device_class=SensorDeviceClass.TIMESTAMP),
    "disinfection_job_info": FieldMeta("Desinfectie info", icon="mdi:information-outline"),
    # --- Milesight UC100 ---
    "firmware_version": FieldMeta("Firmware", category=DIAG),
    "hardware_version": FieldMeta("Hardware", category=DIAG),
    "serial_number": FieldMeta("Serienummer", category=DIAG),
    "lorawan_class": FieldMeta("LoRaWAN class", category=DIAG),
    # --- TTN metadata (door de integratie zelf toegevoegd) ---
    "rssi": FieldMeta(
        "RSSI",
        unit=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        category=DIAG,
    ),
    "snr": FieldMeta(
        "SNR",
        unit=SIGNAL_STRENGTH_DECIBELS,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        category=DIAG,
    ),
    "spreading_factor": FieldMeta("Spreading factor", icon="mdi:radio-tower", category=DIAG),
    "frame_counter": FieldMeta("Frame counter", icon="mdi:counter", category=DIAG, enabled=False),
    "last_seen": FieldMeta("Laatst gezien", device_class=SensorDeviceClass.TIMESTAMP, category=DIAG),
}

for _n in range(1, 7):
    KNOWN[f"outlet_{_n}_active"] = FieldMeta(
        f"Tappunt {_n} water loopt", platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.RUNNING
    )
    KNOWN[f"outlet_{_n}_duty_flush"] = FieldMeta(f"Tappunt {_n} spoelresultaat", icon="mdi:water-sync")
    KNOWN[f"outlet_{_n}_hours_since_used"] = FieldMeta(f"Tappunt {_n} uren niet gebruikt", **HOURS)


def meta_for(key: str, value) -> FieldMeta | None:
    """Return presentation for a field, or None if it should be skipped."""
    if key in IGNORED or isinstance(value, (dict, list)):
        return None
    if key in KNOWN:
        return KNOWN[key]
    if key.endswith("_code"):
        return FieldMeta(_pretty(key), category=DIAG, enabled=False)
    if isinstance(value, bool):
        return FieldMeta(_pretty(key), platform=BINARY_SENSOR)
    if isinstance(value, (int, float)):
        return FieldMeta(_pretty(key), state_class=SensorStateClass.MEASUREMENT)
    return FieldMeta(_pretty(key))


def _pretty(key: str) -> str:
    return key.replace("_", " ").capitalize()
