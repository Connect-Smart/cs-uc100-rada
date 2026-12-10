"""Constants for CS UC100 Rada."""

DOMAIN = "cs_uc100_rada"

CONF_HOST = "host"
CONF_APP_ID = "app_id"
CONF_API_KEY = "api_key"
CONF_TIMEOUT_HOURS = "timeout_hours"
CONF_DEVICES = "devices"  # options: lijst TTN device_ids; leeg = alle devices

# spoelen (options)
CONF_FLUSH_MINUTES = "flush_minutes"
CONF_LEAD_MINUTES = "lead_minutes"
CONF_SETPOINT = "setpoint"
CONF_SAFETY = "box_{}_safety"  # .format(box): entity_ids die veilig moeten zijn

DEFAULT_HOST = "eu1.cloud.thethings.network"
DEFAULT_PORT = 8883
DEFAULT_TIMEOUT_HOURS = 3
DEFAULT_FLUSH_MINUTES = 15
DEFAULT_LEAD_MINUTES = 2
DEFAULT_SETPOINT = 38.0
DEFAULT_BOXES = 11

SIGNAL_NEW_FIELDS = f"{DOMAIN}_new_fields_{{}}"   # .format(entry_id)
SIGNAL_UPDATE = f"{DOMAIN}_update_{{}}"           # .format(entry_id)

STORAGE_VERSION = 1
