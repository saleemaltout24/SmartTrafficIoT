"""Shared settings for all SmartTrafficIoT work packages."""

# Intersection layout and traffic model.
ROADS = ("north", "south", "east", "west")
GROUPS = {"ns": ("north", "south"), "ew": ("east", "west")}
LIGHT_STATES = ("red", "yellow", "green")
DEFAULT_SEED = 42
DEFAULT_ARRIVAL_PROBABILITIES = dict.fromkeys(ROADS, 0.30)
ARRIVALS_PER_ROAD_PER_TICK = 1
DISCHARGE_PER_ROAD_PER_TICK = 1

# Logical simulation and signal timing, in seconds unless marked as ticks.
SIMULATION_INTERVAL_S = 1
SENSOR_INTERVAL_S = 1
MIN_GREEN_S = 10
MAX_GREEN_S = 40
FIXED_GREEN_S = 30
ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE = 2
YELLOW_S = 3
ALL_RED_S = 2
SENSOR_STALE_TICKS = 3
COMMAND_MAX_AGE_TICKS = 2

# Local MQTT settings and exact topic names.
MQTT_HOST = "localhost"
MQTT_PORT = 1883
MQTT_PROTOCOL = "3.1.1"
MQTT_QOS = 0
MQTT_CLEAN_SESSION = True
MQTT_RETAIN = False
MQTT_RECONNECT_MIN_S = 1
MQTT_RECONNECT_MAX_S = 30
MQTT_STARTUP_TIMEOUT_S = 30
SENSOR_TOPICS = {road: f"traffic/sensors/{road}" for road in ROADS}
LIGHT_COMMAND_TOPIC = "traffic/lights/command"
LIGHT_STATUS_TOPIC = "traffic/lights/status"
SYSTEM_STATUS_TOPIC = "traffic/system/status"

# Wire format and SQLite storage.
SCHEMA_VERSION = 1
MAX_WIRE_INTEGER = 2**63 - 1
WIRE_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"  # Wire precision is milliseconds.
DEFAULT_DB_PATH = "traffic.sqlite3"
SQLITE_BUSY_TIMEOUT_S = 5

# Dashboard settings.
DASHBOARD_REFRESH_S = 1
DASHBOARD_STALE_S = 5
DASHBOARD_HISTORY_TICKS = 60
DASHBOARD_DB_ENV_VAR = "SMARTTRAFFIC_DB_PATH"
