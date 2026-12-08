"""Choose green durations from sensor readings and actuator readiness."""

from config import (
    ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE,
    COMMAND_MAX_AGE_TICKS,
    FIXED_GREEN_S,
    GROUPS,
    MAX_GREEN_S,
    MAX_WIRE_INTEGER,
    MIN_GREEN_S,
    ROADS,
    SCHEMA_VERSION,
    SENSOR_STALE_TICKS,
)
from contracts import (
    Group,
    LightCommand,
    LightStatus,
    Mode,
    Road,
    SensorReading,
    validate_light_status,
    validate_sensor_reading,
)


class TrafficController:
    def __init__(self, mode: Mode) -> None:
        if mode not in ("fixed", "adaptive"):
            raise ValueError("mode must be fixed or adaptive")
        self._mode = mode
        self._readings: dict[Road, SensorReading] = {}
        self._pending: LightCommand | None = None

    def ingest(self, reading: SensorReading) -> bool:
        """Keep the newest valid sample for its road. Main filters the run and tick."""
        if not validate_sensor_reading(reading):
            return False

        road = reading["road"]
        previous = self._readings.get(road)
        if previous is not None and reading["tick"] <= previous["tick"]:
            return False

        self._readings[road] = reading.copy()
        return True

    def decide(self, status: LightStatus, *, tick: int) -> LightCommand | None:
        """Issue or retry a command for the actuator's open readiness window."""
        if type(tick) is not int or not 0 <= tick <= MAX_WIRE_INTEGER:
            return None
        if not validate_light_status(status) or status["tick"] > tick:
            return None

        pending = self._pending
        if pending is not None and tick < pending["tick"]:
            return None

        ready_since = status["ready_since_tick"]
        if ready_since is None:
            self._pending = None
            return None

        run_id = status["run_id"]
        group = status["next_group"]
        if pending is not None and (
            pending["run_id"] != run_id
            or pending["ready_since_tick"] != ready_since
            or pending["group"] != group
            or tick - pending["tick"] > COMMAND_MAX_AGE_TICKS
        ):
            self._pending = pending = None

        green_s = self._green_duration(group, run_id=run_id, tick=tick)
        if green_s is None:
            return None
        if pending is not None:
            return pending.copy()

        self._pending = {
            "version": SCHEMA_VERSION,
            "run_id": run_id,
            "tick": tick,
            "ready_since_tick": ready_since,
            "group": group,
            "green_s": green_s,
        }
        return self._pending.copy()

    def reset(self) -> None:
        """Forget sensor readings and any outstanding command."""
        self._readings.clear()
        self._pending = None

    def _green_duration(self, group: Group, *, run_id: str, tick: int) -> int | None:
        if self._mode == "fixed":
            return FIXED_GREEN_S

        for road in ROADS:
            reading = self._readings.get(road)
            if (
                reading is None
                or reading["run_id"] != run_id
                or not 0 <= tick - reading["tick"] <= SENSOR_STALE_TICKS
            ):
                return None

        first_road, second_road = GROUPS[group]
        queue = (
            self._readings[first_road]["queue_length"]
            + self._readings[second_road]["queue_length"]
        )
        return min(MAX_GREEN_S, MIN_GREEN_S + ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE * queue)
