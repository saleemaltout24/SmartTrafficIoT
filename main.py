"""Coordinate one logical simulation tick at a time."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, cast

from config import (
    COMMAND_MAX_AGE_TICKS,
    FIXED_GREEN_S,
    LIGHT_COMMAND_TOPIC,
    LIGHT_STATUS_TOPIC,
    ROADS,
    SCHEMA_VERSION,
    SENSOR_STALE_TICKS,
    SENSOR_TOPICS,
    SYSTEM_STATUS_TOPIC,
)
from contracts import (
    LightCommand,
    Mode,
    Road,
    SensorReading,
    StatusReason,
    SystemStatus,
    TickResult,
    validate_mqtt_message,
)

if TYPE_CHECKING:
    from controller import TrafficController
    from database import Database
    from mqtt_client import MqttClient
    from simulation import TrafficSimulation
    from traffic_lights import TrafficLights


class _TickRunner:
    """Run ticks for one started run using already-created dependencies."""

    def __init__(
        self,
        *,
        run_id: str,
        mode: Mode,
        mqtt: MqttClient,
        controller: TrafficController,
        lights: TrafficLights,
        simulation: TrafficSimulation,
        build_readings: Callable[[str, int, str, TickResult], list[SensorReading]],
        database: Database,
        now: Callable[[], datetime],
    ) -> None:
        self._run_id = run_id
        self._mode = mode
        self._mqtt = mqtt
        self._controller = controller
        self._lights = lights
        self._simulation = simulation
        self._build_readings = build_readings
        self._database = database
        self._now = now
        self._tick = 0
        self._previous_epoch: int | None = None
        self._sensor_ticks: dict[Road, int] = {}
        self._persistence_failed = False

    def step(self) -> None:
        """Run and persist the next tick. A failed write ends this runner."""
        if self._persistence_failed:
            raise RuntimeError("Cannot continue a run after a failed tick write")

        tick = self._tick
        mqtt_ready, commands = self._read_inbox(tick)
        sensors_fresh = all(
            road in self._sensor_ticks and tick - self._sensor_ticks[road] <= SENSOR_STALE_TICKS
            for road in ROADS
        )
        control_allowed = mqtt_ready and (self._mode == "fixed" or sensors_fresh)

        self._lights.advance(tick=tick, enabled=mqtt_ready)
        if control_allowed:
            for command in commands:
                self._lights.apply(command, tick=tick)

        timestamp = self._now().astimezone(timezone.utc).isoformat(timespec="milliseconds")
        timestamp = timestamp.replace("+00:00", "Z")
        applied = self._lights.snapshot(tick=tick, timestamp=timestamp)
        if mqtt_ready:
            # Observe every ready connection's snapshot so closed or changed
            # actuator windows invalidate pending commands even with stale data.
            decision = self._controller.decide(applied, tick=tick)
            if control_allowed and applied["ready_since_tick"] is not None and decision is not None:
                self._mqtt.publish(LIGHT_COMMAND_TOPIC, decision)

        result = self._simulation.step(tick, applied["lights"])
        readings = self._build_readings(self._run_id, tick, timestamp, result)
        reason: StatusReason | None = None
        if not mqtt_ready:
            reason = "mqtt_unavailable"
        elif not sensors_fresh:
            reason = "sensor_stale"
        system: SystemStatus = {
            "version": SCHEMA_VERSION,
            "run_id": self._run_id,
            "tick": tick,
            "timestamp": timestamp,
            "mode": self._mode,
            "state": "running" if reason is None else "degraded",
            "mqtt_ready": mqtt_ready,
            "reason": reason,
        }

        if mqtt_ready:
            for reading in readings:
                self._mqtt.publish(SENSOR_TOPICS[reading["road"]], reading)
            self._mqtt.publish(LIGHT_STATUS_TOPIC, applied)
            self._mqtt.publish(SYSTEM_STATUS_TOPIC, system)

        try:
            self._database.write_tick(system, applied, readings, result["departures"])
        except Exception as error:
            self._persistence_failed = True
            raise RuntimeError(f"Failed to persist simulation tick {tick}") from error
        self._tick += 1

    def _read_inbox(self, tick: int) -> tuple[bool, list[LightCommand]]:
        epoch_before = self._mqtt.connection_epoch()
        ready_before = self._mqtt.is_ready()
        inbox = self._mqtt.drain()
        ready_after = self._mqtt.is_ready()
        epoch_after = self._mqtt.connection_epoch()

        epoch_changed = (
            self._previous_epoch is not None and epoch_after != self._previous_epoch
        )
        self._previous_epoch = epoch_after
        if not (ready_before and ready_after) or epoch_before != epoch_after or epoch_changed:
            self._controller.reset()
            self._sensor_ticks.clear()
            return False, []

        commands: list[LightCommand] = []
        for topic, payload in inbox:
            if not validate_mqtt_message(topic, payload) or payload["run_id"] != self._run_id:
                continue

            age = tick - payload["tick"]
            if topic == LIGHT_COMMAND_TOPIC:
                command = cast(LightCommand, payload)
                if 0 <= age <= COMMAND_MAX_AGE_TICKS and (
                    self._mode != "fixed" or command["green_s"] == FIXED_GREEN_S
                ):
                    # The actuator checks the live group and readiness token.
                    commands.append(command)
            elif topic in SENSOR_TOPICS.values() and 0 <= age <= SENSOR_STALE_TICKS:
                reading = cast(SensorReading, payload)
                road = reading["road"]
                if reading["tick"] > self._sensor_ticks.get(road, -1):
                    if self._controller.ingest(reading):
                        self._sensor_ticks[road] = reading["tick"]

        return True, commands
