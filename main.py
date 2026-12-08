"""Run the SmartTraffic simulation and coordinate its logical ticks."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from time import monotonic, sleep
from typing import TYPE_CHECKING, NamedTuple, cast
from uuid import uuid4

from config import (
    COMMAND_MAX_AGE_TICKS,
    DEFAULT_ARRIVAL_PROBABILITIES,
    DEFAULT_DB_PATH,
    DEFAULT_SEED,
    FIXED_GREEN_S,
    LIGHT_COMMAND_TOPIC,
    LIGHT_STATUS_TOPIC,
    MAX_WIRE_INTEGER,
    MQTT_HOST,
    MQTT_PORT,
    MQTT_STARTUP_TIMEOUT_S,
    ROADS,
    SCHEMA_VERSION,
    SENSOR_STALE_TICKS,
    SENSOR_TOPICS,
    SIMULATION_INTERVAL_S,
    SYSTEM_STATUS_TOPIC,
)
from contracts import (
    LightCommand,
    Mode,
    Road,
    RunInfo,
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
        self._next_light_tick = 0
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
        self._next_light_tick = tick + 1
        if control_allowed:
            for command in commands:
                self._lights.apply(command, tick=tick)

        timestamp = _wire_timestamp(self._now())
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


class _Components(NamedTuple):
    database: type[Database]
    controller: type[TrafficController]
    lights: type[TrafficLights]
    simulation: type[TrafficSimulation]
    build_readings: Callable[[str, int, str, TickResult], list[SensorReading]]
    mqtt: type[MqttClient]


def _load_components() -> _Components:
    # Delay imports so tests and --help work without the other packages.
    from controller import TrafficController
    from database import Database
    from mqtt_client import MqttClient
    from sensors import build_readings
    from simulation import TrafficSimulation
    from traffic_lights import TrafficLights

    return _Components(
        Database, TrafficController, TrafficLights, TrafficSimulation, build_readings, MqttClient
    )


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a SmartTraffic intersection simulation.")
    parser.add_argument("--mode", choices=("fixed", "adaptive"), default="adaptive")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--db", metavar="PATH", default=DEFAULT_DB_PATH)
    parser.add_argument("--ticks", type=int, metavar="N")
    parser.add_argument("--arrivals", nargs=4, type=float, metavar=("NORTH", "SOUTH", "EAST", "WEST"))
    parser.add_argument("--wait-for-mqtt", action="store_true", help="Wait for MQTT before tick zero.")
    args = parser.parse_args(argv)

    if args.ticks is not None and args.ticks <= 0:
        parser.error("--ticks must be positive")
    if not -MAX_WIRE_INTEGER - 1 <= args.seed <= MAX_WIRE_INTEGER:
        parser.error("--seed must fit in a signed 64-bit SQLite integer")
    if not args.db:
        parser.error("--db must be a nonempty path")
    if args.arrivals is not None and any(not 0 <= value <= 1 for value in args.arrivals):
        parser.error("--arrivals values must be between 0 and 1")
    return args


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _wire_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _wait_for_mqtt(mqtt: MqttClient) -> None:
    deadline = monotonic() + MQTT_STARTUP_TIMEOUT_S
    while True:
        remaining = deadline - monotonic()
        if remaining >= 0 and mqtt.is_ready():
            return
        if remaining <= 0:
            raise TimeoutError("MQTT did not become ready before the startup timeout")
        sleep(min(0.1, remaining))


def _shutdown(
    *,
    run: RunInfo | None,
    tick: int,
    reason: StatusReason,
    lights: TrafficLights | None,
    mqtt: MqttClient | None,
    database: Database | None,
) -> bool:
    """Best-effort shutdown. Exceptions in one operation never skip later ones."""
    errors = []

    def attempt(action: Callable[[], object], label: str) -> None:
        try:
            action()
        except (Exception, KeyboardInterrupt) as error:
            errors.append(error)
            print(f"Shutdown {label} failed: {error}", file=sys.stderr)

    timestamp = ""
    if lights is not None:
        attempt(lambda: lights.advance(tick=tick, enabled=False), "all-red transition")

    if mqtt is not None or run is not None:
        try:
            timestamp = _wire_timestamp(_utc_now())
        except (Exception, KeyboardInterrupt) as error:
            errors.append(error)
            print(f"Shutdown timestamp failed: {error}", file=sys.stderr)

    if mqtt is not None and timestamp:
        if lights is not None and not errors:
            attempt(
                lambda: mqtt.publish(
                    LIGHT_STATUS_TOPIC, lights.snapshot(tick=tick, timestamp=timestamp)
                ),
                "light publication",
            )
        if run is not None:
            mqtt_ready = False

            def read_readiness() -> None:
                nonlocal mqtt_ready
                mqtt_ready = mqtt.is_ready()

            attempt(read_readiness, "MQTT readiness check")
            stopped: SystemStatus = {
                "version": SCHEMA_VERSION,
                "run_id": run["run_id"],
                "tick": tick,
                "timestamp": timestamp,
                "mode": run["mode"],
                "state": "stopped",
                "mqtt_ready": mqtt_ready,
                "reason": "error" if errors else reason,
            }
            attempt(lambda: mqtt.publish(SYSTEM_STATUS_TOPIC, stopped), "heartbeat publication")

    if database is not None and run is not None and timestamp:
        attempt(lambda: database.finish_run(run["run_id"], timestamp), "run finalization")
    if mqtt is not None:
        attempt(mqtt.stop, "MQTT stop")
    if database is not None:
        attempt(database.close, "database close")
    return not errors


def main(argv: list[str] | None = None) -> int:
    """Start the components, run paced ticks, and release resources."""
    try:
        args = _parse_args(argv)
    except SystemExit as error:
        return int(error.code)
    except KeyboardInterrupt:
        return 0

    database = None
    lights = None
    mqtt = None
    runner = None
    run = None
    reason: StatusReason = "completed"

    try:
        components = _load_components()
        run_id = str(uuid4())
        mode = cast(Mode, args.mode)
        probabilities = (
            dict(DEFAULT_ARRIVAL_PROBABILITIES)
            if args.arrivals is None else dict(zip(ROADS, args.arrivals))
        )
        database = components.database(args.db)
        database.initialize()
        run_info: RunInfo = {
            "run_id": run_id,
            "mode": mode,
            "seed": args.seed,
            "arrival_probabilities": probabilities,
            "started_at": _wire_timestamp(_utc_now()),
            "ended_at": None,
        }
        database.start_run(run_info)
        run = run_info
        print(f"Run ID: {run_id}", flush=True)

        simulation = components.simulation(args.seed, probabilities)
        lights = components.lights(run_id)
        controller = components.controller(mode)
        mqtt = components.mqtt(MQTT_HOST, MQTT_PORT, f"smarttraffic-{run_id}")
        mqtt.start((*SENSOR_TOPICS.values(), LIGHT_COMMAND_TOPIC))
        if args.wait_for_mqtt:
            _wait_for_mqtt(mqtt)

        runner = _TickRunner(
            run_id=run_id, mode=mode, mqtt=mqtt, controller=controller,
            lights=lights, simulation=simulation, build_readings=components.build_readings,
            database=database, now=_utc_now,
        )
        next_start = monotonic()
        while args.ticks is None or runner._tick < args.ticks:
            remaining = next_start - monotonic()
            while remaining > 0:
                sleep(remaining)
                remaining = next_start - monotonic()
            next_start = monotonic() + SIMULATION_INTERVAL_S
            runner.step()
    except KeyboardInterrupt:
        reason = "interrupted"
    except Exception as error:
        reason = "error"
        print(f"Simulation failed: {error}", file=sys.stderr)
    finally:
        cleanup_ok = _shutdown(
            run=run, tick=0 if runner is None else runner._next_light_tick, reason=reason,
            lights=lights, mqtt=mqtt, database=database,
        )

    return 1 if reason == "error" or not cleanup_ok else 0


if __name__ == "__main__":
    raise SystemExit(main())
