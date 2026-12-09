"""Constants for TTN LoRaWAN auto-sensoren."""

DOMAIN = "ttn_autosensors"

CONF_HOST = "host"
CONF_APP_ID = "app_id"
CONF_API_KEY = "api_key"
CONF_TIMEOUT_HOURS = "timeout_hours"
CONF_DEVICES = "devices"  # options: lijst TTN device_ids; leeg = alle devices

DEFAULT_HOST = "eu1.cloud.thethings.network"
DEFAULT_PORT = 8883
DEFAULT_TIMEOUT_HOURS = 3

SIGNAL_NEW_FIELDS = f"{DOMAIN}_new_fields_{{}}"   # .format(entry_id)
SIGNAL_UPDATE = f"{DOMAIN}_update_{{}}"           # .format(entry_id)

STORAGE_VERSION = 1
