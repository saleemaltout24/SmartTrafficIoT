"""V2 default profile. V1 keeps its independent root config."""
ROADS = ("N", "E", "S", "W")
TURNS = ("R", "T", "L")
DESTINATION_OFFSETS = (3, 2, 1)
POLICIES = ("fixed", "adaptive_v1", "adaptive_v2")
STEP_S = 1
MIN_GREEN_S = 10
MAX_GREEN_S = 40
FIXED_GREEN_S = 30
YELLOW_S = 3
ALL_RED_S = 2
WAIT_PRIORITY_S = 60
MIN_EXIT_M = 8
STOP_SPEED_MPS = 0.1
SCHEMA_VERSION = 2
MAX_INT = 2**53 - 1
HOST = "127.0.0.1"
MQTT_PORT = 1883
MQTT_QOS = 0
MQTT_RETAIN = False
MQTT_STARTUP_TIMEOUT_S = 30
RECONNECT_S = (1, 2, 4, 8, 16, 30)
RETRY_MS = 125
TIMEOUT_MS = 250
API_PORT = 8000
API_PREFIX = "/api/v2"
UI_ORIGIN = "http://127.0.0.1:5173"
DB_PATH = "traffic-v2.sqlite3"
BUSY_TIMEOUT_MS = 5000
SEEDS = (7, 42, 99)
HORIZON = 180
SUMO_VERSION = "1.20.0"


def topic(run_id: str, junction_id: str, suffix: str) -> str:
    return f"traffic/v2/{run_id}/{junction_id}/{suffix}"


def links(junction_id: str):
    """Yield public movement, entry and exit lane IDs in TLS index order."""
    for i, road in enumerate(ROADS):
        for k, turn in enumerate(TURNS):
            exit_road = ROADS[(i + DESTINATION_OFFSETS[k]) % 4]
            yield (f"{junction_id}.{road}.{turn}", f"{junction_id}.{road}.in.{k}",
                   f"{junction_id}.{exit_road}.out.{k}")


def sumo_lane(lane_id: str) -> str:
    """SUMO appends _index to the edge ID."""
    edge, index = lane_id.rsplit(".", 1)
    return f"{edge}_{index}"
