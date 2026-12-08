"""SQLite storage for committed simulation ticks."""

import json
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from uuid import UUID

from config import (
    DASHBOARD_HISTORY_TICKS, FIXED_GREEN_S, MAX_WIRE_INTEGER, ROADS, SCHEMA_VERSION,
    SQLITE_BUSY_TIMEOUT_S, WIRE_TIMESTAMP_FORMAT,
)
from contracts import (
    DashboardSnapshot, Departure, LightStatus, Metrics, Road, RunInfo, SensorReading, SystemStatus,
    validate_light_status, validate_sensor_reading, validate_system_status,
)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT NOT NULL PRIMARY KEY, mode TEXT NOT NULL, seed INTEGER NOT NULL,
    arrival_probabilities_json TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT
);
CREATE TABLE IF NOT EXISTS ticks (
    run_id TEXT NOT NULL REFERENCES runs(run_id), tick INTEGER NOT NULL,
    timestamp TEXT NOT NULL, system_state TEXT NOT NULL,
    mqtt_ready INTEGER NOT NULL CHECK (mqtt_ready IN (0, 1)), reason TEXT,
    phase TEXT NOT NULL, phase_started_tick INTEGER NOT NULL, active_group TEXT,
    next_group TEXT NOT NULL, ready_since_tick INTEGER, green_s INTEGER,
    north TEXT NOT NULL, south TEXT NOT NULL, east TEXT NOT NULL, west TEXT NOT NULL,
    PRIMARY KEY (run_id, tick)
);
CREATE TABLE IF NOT EXISTS sensor_readings (
    run_id TEXT NOT NULL, tick INTEGER NOT NULL, road TEXT NOT NULL,
    arrivals INTEGER NOT NULL, departures INTEGER NOT NULL, queue_length INTEGER NOT NULL,
    PRIMARY KEY (run_id, tick, road),
    FOREIGN KEY (run_id, tick) REFERENCES ticks(run_id, tick)
);
CREATE TABLE IF NOT EXISTS vehicle_departures (
    run_id TEXT NOT NULL, vehicle_id INTEGER NOT NULL, road TEXT NOT NULL,
    arrival_tick INTEGER NOT NULL, departure_tick INTEGER NOT NULL,
    PRIMARY KEY (run_id, vehicle_id),
    FOREIGN KEY (run_id, departure_tick, road)
        REFERENCES sensor_readings(run_id, tick, road)
);
"""


def _validate_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or str(UUID(run_id)) != run_id:
        raise ValueError("Expected a canonical run UUID")


def _validate_timestamp(timestamp: str) -> None:
    if not isinstance(timestamp, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", timestamp
    ):
        raise ValueError("Expected a UTC timestamp with millisecond precision")
    datetime.strptime(timestamp, WIRE_TIMESTAMP_FORMAT)


def _validate_bundle(
    system: SystemStatus, lights: LightStatus,
    readings: list[SensorReading], departures: list[Departure],
) -> None:
    if not validate_system_status(system) or not validate_light_status(lights):
        raise ValueError("Invalid system or light status")
    if system["state"] == "stopped":
        raise ValueError("Shutdown status is outside the tick window")
    if not system["mqtt_ready"] and (
        lights["phase"] != "all_red" or lights["ready_since_tick"] is not None
    ):
        raise ValueError("Lights must be all-red without a ready token when MQTT is unavailable")
    if system["mode"] == "fixed" and lights["green_s"] not in (None, FIXED_GREEN_S):
        raise ValueError("Invalid fixed-mode green duration")

    for message in [lights, *readings]:
        if any(message[key] != system[key] for key in ("run_id", "tick", "timestamp")):
            raise ValueError("Tick bundle identity or timestamp mismatch")

    if len(readings) != len(ROADS) or {reading["road"] for reading in readings} != set(ROADS):
        raise ValueError("Expected exactly one reading per road")

    counts = Counter()
    tick = system["tick"]
    for departure in departures:
        if not isinstance(departure, dict) or departure.keys() != Departure.__required_keys__:
            raise ValueError("Invalid departure fields")
        road = departure["road"]
        if (
            road not in ROADS
            or type(departure["vehicle_id"]) is not int
            or not 1 <= departure["vehicle_id"] <= MAX_WIRE_INTEGER
            or type(departure["arrival_tick"]) is not int
            or not 0 <= departure["arrival_tick"] <= tick
            or type(departure["departure_tick"]) is not int
            or departure["departure_tick"] != tick
        ):
            raise ValueError("Invalid departure record")
        counts[road] += 1

    for reading in readings:
        road = reading["road"]
        if reading["departures"] != counts[road]:
            raise ValueError("Departure count does not match the road reading")
        if counts[road] and lights["lights"][road] != "green":
            raise ValueError("Departures require a green light")


def _read_metrics(connection: sqlite3.Connection, run_id: str) -> Metrics:
    ticks = connection.execute(
        "SELECT COUNT(*) FROM ticks WHERE run_id = ?", (run_id,),
    ).fetchone()[0]
    arrived, mean_total_queue = connection.execute(
        """
        SELECT COALESCE(SUM(arrivals), 0), AVG(total_queue)
        FROM (
            SELECT SUM(arrivals) AS arrivals, SUM(queue_length) AS total_queue
            FROM sensor_readings WHERE run_id = ? GROUP BY tick
        )
        """,
        (run_id,),
    ).fetchone()
    remaining = connection.execute(
        """
        SELECT COALESCE(SUM(queue_length), 0)
        FROM sensor_readings
        WHERE run_id = ? AND tick = (SELECT MAX(tick) FROM ticks WHERE run_id = ?)
        """,
        (run_id, run_id),
    ).fetchone()[0]
    departed, mean_wait, max_wait = connection.execute(
        """
        SELECT COUNT(*), AVG(departure_tick - arrival_tick), MAX(departure_tick - arrival_tick)
        FROM vehicle_departures WHERE run_id = ?
        """,
        (run_id,),
    ).fetchone()
    if arrived != departed + remaining:
        raise ValueError(f"Vehicle counts do not reconcile for run {run_id}")
    return {
        "ticks": ticks,
        "arrived": arrived,
        "departed": departed,
        "remaining": remaining,
        "mean_wait_s": mean_wait,
        "max_wait_s": max_wait,
        "throughput_vehicles_per_min": 60 * departed / ticks if ticks else None,
        "mean_total_queue": mean_total_queue,
    }


class Database:
    def __init__(self, path: str, *, read_only: bool = False) -> None:
        if not isinstance(path, str) or not path or "\0" in path:
            raise ValueError("Expected a nonempty SQLite path")
        self._path = path
        self._read_only = read_only
        self._connection: sqlite3.Connection | None = None

    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            target = Path(self._path).resolve().as_uri() + "?mode=ro" if self._read_only else self._path
            connection = sqlite3.connect(target, uri=self._read_only, timeout=SQLITE_BUSY_TIMEOUT_S)
            try:
                connection.execute("PRAGMA foreign_keys = ON")
            except sqlite3.Error:
                connection.close()
                raise
            self._connection = connection
        return self._connection

    def _writer(self) -> sqlite3.Connection:
        if self._read_only:
            raise ValueError("Database is read-only")
        return self._connect()

    def initialize(self) -> None:
        connection = self._writer()
        connection.execute("PRAGMA journal_mode = WAL")
        with connection:
            connection.executescript("BEGIN;\n" + _SCHEMA)

    def start_run(self, run: RunInfo) -> None:
        _validate_run_id(run["run_id"])
        _validate_timestamp(run["started_at"])
        probabilities = run["arrival_probabilities"]
        if (
            run["mode"] not in ("fixed", "adaptive")
            or run["ended_at"] is not None
            or type(run["seed"]) is not int
            or not -MAX_WIRE_INTEGER - 1 <= run["seed"] <= MAX_WIRE_INTEGER
            or not isinstance(probabilities, dict)
            or probabilities.keys() != set(ROADS)
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in probabilities.values())
        ):
            raise ValueError("Invalid metadata for a new run")
        connection = self._writer()
        with connection:
            connection.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, NULL)",
                (run["run_id"], run["mode"], run["seed"], json.dumps(probabilities), run["started_at"]),
            )

    def write_tick(
        self, system: SystemStatus, lights: LightStatus,
        readings: list[SensorReading], departures: list[Departure],
    ) -> None:
        if not all(validate_sensor_reading(reading) for reading in readings):
            raise ValueError("Invalid sensor reading")
        _validate_bundle(system, lights, readings, departures)
        run_id, tick = system["run_id"], system["tick"]
        connection = self._writer()
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            run = connection.execute(
                "SELECT mode, ended_at FROM runs WHERE run_id = ?", (run_id,),
            ).fetchone()
            if run is None or run[1] is not None or run[0] != system["mode"]:
                raise ValueError("Tick requires an open run with matching mode")
            next_tick = connection.execute(
                "SELECT COALESCE(MAX(tick), -1) + 1 FROM ticks WHERE run_id = ?", (run_id,),
            ).fetchone()[0]
            if tick != next_tick:
                raise ValueError(f"Expected tick {next_tick}, got {tick}")

            previous_queues = dict(connection.execute(
                "SELECT road, queue_length FROM sensor_readings WHERE run_id = ? AND tick = ?",
                (run_id, tick - 1),
            ))
            for reading in readings:
                road = reading["road"]
                previous_queue = 0 if tick == 0 else previous_queues[road]
                expected_queue = previous_queue + reading["arrivals"] - reading["departures"]
                if reading["queue_length"] != expected_queue:
                    raise ValueError(f"Queue count does not reconcile for {road} at tick {tick}")

            connection.execute(
                "INSERT INTO ticks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id, tick, system["timestamp"], system["state"], system["mqtt_ready"],
                    system["reason"], lights["phase"], lights["phase_started_tick"],
                    lights["active_group"], lights["next_group"], lights["ready_since_tick"],
                    lights["green_s"], *(lights["lights"][road] for road in ROADS),
                ),
            )
            connection.executemany(
                "INSERT INTO sensor_readings VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (run_id, tick, reading["road"], reading["arrivals"], reading["departures"],
                     reading["queue_length"])
                    for reading in readings
                ),
            )
            connection.executemany(
                "INSERT INTO vehicle_departures VALUES (?, ?, ?, ?, ?)",
                (
                    (run_id, departure["vehicle_id"], departure["road"],
                     departure["arrival_tick"], departure["departure_tick"])
                    for departure in departures
                ),
            )

    def finish_run(self, run_id: str, ended_at: str) -> None:
        _validate_run_id(run_id)
        _validate_timestamp(ended_at)
        connection = self._writer()
        with connection:
            updated = connection.execute(
                "UPDATE runs SET ended_at = ? WHERE run_id = ?", (ended_at, run_id),
            )
            if updated.rowcount == 0:
                raise ValueError("Unknown run")

    def read_dashboard(
        self, run_id: str | None = None, *, history_ticks: int = DASHBOARD_HISTORY_TICKS,
    ) -> DashboardSnapshot | None:
        if type(history_ticks) is not int or history_ticks <= 0:
            raise ValueError("history_ticks must be a positive integer")
        if self._connection is None and self._path != ":memory:" and not Path(self._path).exists():
            return None

        connection = self._connect()
        with connection:
            # The first SELECT pins the WAL snapshot for all subsequent reads.
            connection.execute("BEGIN")
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'runs'",
            ).fetchone() is None:
                return None
            if run_id is None:
                row = connection.execute(
                    "SELECT * FROM runs ORDER BY started_at DESC, run_id DESC LIMIT 1",
                ).fetchone()
            else:
                row = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                return None

            run_id, mode, seed, probabilities, started_at, ended_at = row
            snapshot: DashboardSnapshot = {
                "run": {
                    "run_id": run_id, "mode": mode, "seed": seed,
                    "arrival_probabilities": json.loads(probabilities),
                    "started_at": started_at, "ended_at": ended_at,
                },
                "system": None, "lights": None, "readings": {}, "history": [], "metrics": None,
            }
            latest = connection.execute(
                """
                SELECT tick, timestamp, system_state, mqtt_ready, reason, phase, phase_started_tick,
                       active_group, next_group, ready_since_tick, green_s, north, south, east, west
                FROM ticks WHERE run_id = ? ORDER BY tick DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()
            if latest is None:
                return snapshot

            (
                tick, timestamp, state, mqtt_ready, reason, phase, phase_started_tick,
                active_group, next_group, ready_since_tick, green_s, north, south, east, west,
            ) = latest
            snapshot["system"] = {
                "version": SCHEMA_VERSION, "run_id": run_id, "tick": tick, "timestamp": timestamp,
                "mode": mode, "state": state, "mqtt_ready": bool(mqtt_ready), "reason": reason,
            }
            snapshot["lights"] = {
                "version": SCHEMA_VERSION, "run_id": run_id, "tick": tick, "timestamp": timestamp,
                "phase": phase, "phase_started_tick": phase_started_tick,
                "active_group": active_group, "next_group": next_group,
                "ready_since_tick": ready_since_tick, "green_s": green_s,
                "lights": {"north": north, "south": south, "east": east, "west": west},
            }
            rows = connection.execute(
                """
                SELECT s.tick, t.timestamp, s.road, s.arrivals, s.departures, s.queue_length
                FROM sensor_readings AS s
                JOIN ticks AS t ON t.run_id = s.run_id AND t.tick = s.tick
                WHERE s.run_id = ? AND s.tick BETWEEN ? AND ?
                """,
                (run_id, max(0, tick - history_ticks + 1), tick),
            )
            history: list[SensorReading] = [
                {
                    "version": SCHEMA_VERSION, "run_id": run_id, "tick": sample_tick,
                    "timestamp": sample_time, "road": road, "arrivals": arrivals,
                    "departures": departures, "queue_length": queue_length,
                }
                for sample_tick, sample_time, road, arrivals, departures, queue_length in rows
            ]
            history.sort(key=lambda reading: (reading["tick"], ROADS.index(reading["road"])))
            readings: dict[Road, SensorReading] = {
                reading["road"]: reading for reading in history if reading["tick"] == tick
            }
            snapshot.update(readings=readings, history=history, metrics=_read_metrics(connection, run_id))
            return snapshot

    def read_metrics(self, run_id: str) -> Metrics:
        if self._connection is None and self._path != ":memory:" and not Path(self._path).exists():
            raise KeyError(run_id)
        connection = self._connect()
        with connection:
            connection.execute("BEGIN")
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'runs'",
            ).fetchone() is None or connection.execute(
                "SELECT 1 FROM runs WHERE run_id = ?", (run_id,),
            ).fetchone() is None:
                raise KeyError(run_id)
            return _read_metrics(connection, run_id)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
