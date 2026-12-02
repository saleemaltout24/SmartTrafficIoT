"""Shared Python types and strict validators for decoded MQTT messages."""

import re
from datetime import datetime
from typing import Literal, TypeGuard, TypedDict
from uuid import UUID

import config

Road = Literal["north", "south", "east", "west"]
Group = Literal["ns", "ew"]
Color = Literal["red", "yellow", "green"]
Phase = Literal["all_red", "green", "yellow"]
Mode = Literal["fixed", "adaptive"]
RunState = Literal["running", "degraded", "stopped"]
StatusReason = Literal[
    "mqtt_unavailable", "sensor_stale", "completed", "interrupted", "error"
]


class Lights(TypedDict):
    north: Color
    south: Color
    east: Color
    west: Color


class _Message(TypedDict):
    version: Literal[1]
    run_id: str
    tick: int


class SensorReading(_Message):
    timestamp: str
    road: Road
    arrivals: int
    departures: int
    queue_length: int


class LightCommand(_Message):
    ready_since_tick: int
    group: Group
    green_s: int


class LightStatus(_Message):
    timestamp: str
    phase: Phase
    phase_started_tick: int
    active_group: Group | None
    next_group: Group
    ready_since_tick: int | None
    green_s: int | None
    lights: Lights


class SystemStatus(_Message):
    timestamp: str
    mode: Mode
    state: RunState
    mqtt_ready: bool
    reason: StatusReason | None


MQTTMessage = SensorReading | LightCommand | LightStatus | SystemStatus


class RoadSample(TypedDict):
    arrivals: int
    departures: int
    queue_length: int


class Departure(TypedDict):
    road: Road
    vehicle_id: int
    arrival_tick: int
    departure_tick: int


class TickResult(TypedDict):
    roads: dict[Road, RoadSample]
    departures: list[Departure]


class RunInfo(TypedDict):
    run_id: str
    mode: Mode
    seed: int
    arrival_probabilities: dict[Road, float]
    started_at: str
    ended_at: str | None


class Metrics(TypedDict):
    ticks: int
    arrived: int
    departed: int
    remaining: int
    mean_wait_s: float | None
    max_wait_s: int | None
    throughput_vehicles_per_min: float | None
    mean_total_queue: float | None


class DashboardSnapshot(TypedDict):
    run: RunInfo
    system: SystemStatus | None
    lights: LightStatus | None
    readings: dict[Road, SensorReading]
    history: list[SensorReading]
    metrics: Metrics | None


_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")


def _integer(value: object, minimum: int = 0, maximum: int = config.MAX_WIRE_INTEGER) -> TypeGuard[int]:
    return type(value) is int and minimum <= value <= maximum


def _timestamp(value: object) -> bool:
    if not isinstance(value, str) or _TIMESTAMP.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value, config.WIRE_TIMESTAMP_FORMAT)
    except ValueError:
        return False
    return True


def _run_id(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _message(payload: object, fields: frozenset[str]) -> TypeGuard[dict[str, object]]:
    return (
        isinstance(payload, dict)
        and payload.keys() == fields
        and _integer(payload["version"], config.SCHEMA_VERSION, config.SCHEMA_VERSION)
        and _run_id(payload["run_id"])
        and _integer(payload["tick"])
    )


def validate_sensor_reading(payload: object) -> TypeGuard[SensorReading]:
    return (
        _message(payload, SensorReading.__required_keys__)
        and _timestamp(payload["timestamp"])
        and payload["road"] in config.ROADS
        and _integer(payload["arrivals"], maximum=config.ARRIVALS_PER_ROAD_PER_TICK)
        and _integer(payload["departures"], maximum=config.DISCHARGE_PER_ROAD_PER_TICK)
        and _integer(payload["queue_length"])
    )


def validate_light_command(payload: object) -> TypeGuard[LightCommand]:
    if not _message(payload, LightCommand.__required_keys__):
        return False
    tick = payload["tick"]
    return (
        isinstance(tick, int)
        and _integer(payload["ready_since_tick"], maximum=tick)
        and payload["group"] in tuple(config.GROUPS)
        and _integer(payload["green_s"], config.MIN_GREEN_S, config.MAX_GREEN_S)
    )


def validate_light_status(payload: object) -> TypeGuard[LightStatus]:
    if not _message(payload, LightStatus.__required_keys__) or not _timestamp(payload["timestamp"]):
        return False

    tick = payload["tick"]
    started = payload["phase_started_tick"]
    next_group = payload["next_group"]
    if (not isinstance(tick, int) or not _integer(started, maximum=tick)
            or next_group not in tuple(config.GROUPS)):
        return False

    phase = payload["phase"]
    active_group = payload["active_group"]
    duration = payload["green_s"]
    ready = payload["ready_since_tick"]
    signals = payload["lights"]
    if not isinstance(signals, dict) or signals.keys() != Lights.__required_keys__:
        return False

    if phase == "all_red":
        return (
            active_group is None
            and duration is None
            and (ready is None or _integer(ready, started + config.ALL_RED_S, tick))
            and all(signals[road] == "red" for road in config.ROADS)
        )

    if (phase not in ("green", "yellow") or not isinstance(active_group, str)
            or active_group not in config.GROUPS or next_group == active_group
            or ready is not None or not _integer(duration, config.MIN_GREEN_S, config.MAX_GREEN_S)):
        return False

    phase_length = duration if phase == "green" else config.YELLOW_S
    group_roads = config.GROUPS[active_group]
    return tick - started < phase_length and all(
        signals[road] == (phase if road in group_roads else "red") for road in config.ROADS
    )


def validate_system_status(payload: object) -> TypeGuard[SystemStatus]:
    if not _message(payload, SystemStatus.__required_keys__) or not _timestamp(payload["timestamp"]):
        return False

    ready = payload["mqtt_ready"]
    if payload["mode"] not in ("fixed", "adaptive") or type(ready) is not bool:
        return False

    state = payload["state"]
    reason = payload["reason"]
    if state == "running":
        return ready and reason is None
    if state == "degraded":
        return reason == ("sensor_stale" if ready else "mqtt_unavailable")
    return state == "stopped" and reason in ("completed", "interrupted", "error")


def validate_mqtt_message(topic: str, payload: object) -> TypeGuard[MQTTMessage]:
    """Check the topic and schema. Run, age, and phase history are caller checks."""
    if topic == config.LIGHT_COMMAND_TOPIC:
        return validate_light_command(payload)
    if topic == config.LIGHT_STATUS_TOPIC:
        return validate_light_status(payload)
    if topic == config.SYSTEM_STATUS_TOPIC:
        return validate_system_status(payload)
    return validate_sensor_reading(payload) and config.SENSOR_TOPICS[payload["road"]] == topic
