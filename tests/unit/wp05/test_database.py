import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import database
from config import DEFAULT_ARRIVAL_PROBABILITIES, DEFAULT_SEED, ROADS
from database import Database


FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def bundle(tick, served=None):
    served = served or {}
    timestamp = f"2026-12-03T12:00:{tick:02}.000Z"
    system = fixture("system_status") | {"tick": tick, "timestamp": timestamp}
    lights = fixture("light_status") | {"tick": tick, "timestamp": timestamp}
    if tick < 3:
        lights.update(
            phase="all_red", phase_started_tick=0, active_group=None, next_group="ns",
            ready_since_tick=2 if tick == 2 else None, green_s=None,
            lights=dict.fromkeys(ROADS, "red"),
        )
    if tick == 0:
        system.update(state="degraded", reason="sensor_stale")
    readings = [
        fixture("sensor_reading") | {
            "road": road, "tick": tick, "timestamp": timestamp,
            "arrivals": int(road in served), "departures": int(road in served), "queue_length": 0,
        }
        for road in ROADS
    ]
    departures = [
        {"road": road, "vehicle_id": vehicle, "arrival_tick": tick, "departure_tick": tick}
        for road, vehicle in served.items()
    ]
    return system, lights, readings, departures


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "traffic.sqlite3")
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.db.initialize()
        system = bundle(0)[0]
        self.run_id = system["run_id"]
        self.run = {
            "run_id": self.run_id, "mode": system["mode"], "seed": DEFAULT_SEED,
            "arrival_probabilities": DEFAULT_ARRIVAL_PROBABILITIES,
            "started_at": system["timestamp"], "ended_at": None,
        }
        self.db.start_run(self.run)

    def query(self, sql):
        connection = sqlite3.connect(self.path)
        try:
            return connection.execute(sql).fetchall()
        finally:
            connection.close()


class DatabaseWriteTests(DatabaseTestCase):
    def assert_no_tick_rows(self, tick):
        self.assertEqual(self.query(f"SELECT tick FROM ticks WHERE tick = {tick}"), [])
        self.assertEqual(self.query(f"SELECT tick FROM sensor_readings WHERE tick = {tick}"), [])
        self.assertEqual(
            self.query(f"SELECT departure_tick FROM vehicle_departures WHERE departure_tick = {tick}"),
            [],
        )

    def test_rejects_inconsistent_queue_counts_without_partial_rows(self):
        system, lights, readings, departures = bundle(0)
        readings[0]["arrivals"] = 1
        with self.assertRaisesRegex(ValueError, "Queue count does not reconcile for north"):
            self.db.write_tick(system, lights, readings, departures)
        self.assert_no_tick_rows(0)

        for tick in range(3):
            system, lights, readings, departures = bundle(tick)
            for road_index in (0, 2):
                readings[road_index].update(arrivals=int(tick == 0), queue_length=1)
            self.db.write_tick(system, lights, readings, departures)

        system, lights, readings, departures = bundle(3, {"north": 1})
        departures[0]["arrival_tick"] = 0
        # Move east's queued vehicle to north without changing the total queue.
        readings[0].update(arrivals=0, queue_length=1)
        with self.assertRaisesRegex(ValueError, "Queue count does not reconcile for north"):
            self.db.write_tick(system, lights, readings, departures)
        self.assert_no_tick_rows(3)

        readings[0]["queue_length"] = 0
        readings[2]["queue_length"] = 1
        self.db.write_tick(system, lights, readings, departures)
        self.assertEqual(self.query("SELECT departure_tick FROM vehicle_departures"), [(3,)])

    def test_rejects_ready_token_on_broker_loss_and_persists_corrected_tick(self):
        for tick in range(3):
            self.db.write_tick(*bundle(tick))
        system, lights, readings, departures = bundle(3)
        system.update(state="degraded", mqtt_ready=False, reason="mqtt_unavailable")
        lights.update(
            phase="all_red", phase_started_tick=0, active_group=None, next_group="ns",
            ready_since_tick=2, green_s=None, lights=dict.fromkeys(ROADS, "red"),
        )
        readings[0].update(arrivals=1, queue_length=1)
        with self.assertRaisesRegex(ValueError, "without a ready token"):
            self.db.write_tick(system, lights, readings, departures)
        self.assert_no_tick_rows(3)

        lights["ready_since_tick"] = None
        self.db.write_tick(system, lights, readings, departures)
        snapshot = self.db.read_dashboard()
        self.assertEqual(snapshot["system"], system)
        self.assertEqual(snapshot["lights"], lights)
        self.assertEqual(len(snapshot["readings"]), 4)
        self.assertEqual(snapshot["readings"]["north"], readings[0])
        self.assertEqual(snapshot["metrics"]["remaining"], 1)

    def test_initialize_preserves_data_and_configures_writer(self):
        self.db.write_tick(*bundle(0))
        self.db.initialize()
        self.assertEqual(self.query("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(self.db._connect().execute("PRAGMA foreign_keys").fetchone(), (1,))
        self.assertEqual(self.db._connect().execute("PRAGMA busy_timeout").fetchone(), (5000,))
        self.assertEqual(self.query("SELECT tick FROM ticks"), [(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM sensor_readings"), [(4,)])
        self.db.close()
        self.db.close()

    def test_foreign_keys_reject_orphans(self):
        connection = self.db._connect()
        for sql, values in (
            ("INSERT INTO sensor_readings VALUES (?, ?, ?, ?, ?, ?)",
             (self.run_id, 0, "north", 0, 0, 0)),
            ("INSERT INTO vehicle_departures VALUES (?, ?, ?, ?, ?)",
             (self.run_id, 1, "north", 0, 0)),
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.IntegrityError), connection:
                    connection.execute(sql, values)
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])

    def test_rejects_gaps_and_duplicates(self):
        with self.assertRaises(ValueError):
            self.db.write_tick(*bundle(1))
        self.db.write_tick(*bundle(0))
        with self.assertRaises(ValueError):
            self.db.write_tick(*bundle(0))
        self.db.write_tick(*bundle(1))
        self.assertEqual(self.query("SELECT tick FROM ticks ORDER BY tick"), [(0,), (1,)])

    def test_rejects_invalid_readings_and_inconsistent_bundles(self):
        for field, value in (
            ("arrivals", True), ("timestamp", "2026-12-03T12:00:01.000Z"),
            ("tick", 1), ("road", "south"), ("departures", 1),
            ("run_id", "00000000-0000-0000-0000-000000000001"),
        ):
            with self.subTest(field=field):
                system, lights, readings, departures = bundle(0)
                readings[0][field] = value
                with self.assertRaises(ValueError):
                    self.db.write_tick(system, lights, readings, departures)
        self.assertEqual(self.query("SELECT tick FROM ticks"), [])
        self.assertEqual(self.query("SELECT road FROM sensor_readings"), [])

    def test_rejects_unsafe_lights_and_invalid_departure(self):
        for tick in range(3):
            self.db.write_tick(*bundle(tick))
        system, lights, readings, departures = bundle(3, {"north": 1})
        lights["lights"]["east"] = "green"
        with self.assertRaises(ValueError):
            self.db.write_tick(system, lights, readings, departures)
        system, lights, readings, departures = bundle(3, {"north": 1})
        departures[0]["arrival_tick"] = 4
        with self.assertRaises(ValueError):
            self.db.write_tick(system, lights, readings, departures)
        self.assertEqual(self.query("SELECT COUNT(*) FROM ticks"), [(3,)])

    def test_rolls_back_after_a_late_constraint_failure_and_can_retry(self):
        for tick in range(3):
            self.db.write_tick(*bundle(tick))
        self.db.write_tick(*bundle(3, {"north": 1}))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.write_tick(*bundle(4, {"north": 2, "south": 1}))
        self.assertEqual(self.query("SELECT COUNT(*) FROM ticks WHERE tick = 4"), [(0,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM sensor_readings WHERE tick = 4"), [(0,)])
        self.assertEqual(self.query("SELECT vehicle_id FROM vehicle_departures"), [(1,)])
        self.db.write_tick(*bundle(4, {"north": 2, "south": 3}))
        self.assertEqual(self.query("SELECT COUNT(*) FROM sensor_readings WHERE tick = 4"), [(4,)])
        self.assertEqual(
            self.query("SELECT vehicle_id, road, arrival_tick, departure_tick "
                       "FROM vehicle_departures ORDER BY vehicle_id"),
            [(1, "north", 3, 3), (2, "north", 4, 4), (3, "south", 4, 4)],
        )

    def test_finish_run_records_end_time_and_prevents_further_ticks(self):
        self.db.write_tick(*bundle(0))
        end = bundle(1)[0]["timestamp"]
        self.db.finish_run(self.run_id, end)
        self.assertEqual(self.query("SELECT ended_at FROM runs"), [(end,)])
        with self.assertRaises(ValueError):
            self.db.write_tick(*bundle(1))

    def test_read_only_connection_cannot_initialize(self):
        reader = Database(self.path, read_only=True)
        self.addCleanup(reader.close)
        with self.assertRaises(ValueError):
            reader.initialize()
        with self.assertRaises(sqlite3.OperationalError), reader._connect() as connection:
            connection.execute("DELETE FROM runs")


class DatabaseReadTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.reader = Database(self.path, read_only=True)
        self.addCleanup(self.reader.close)

    def test_absent_database_and_unknown_run(self):
        path = Path(self.path).with_name("not-created.sqlite3")
        for read_only in (False, True):
            with self.subTest(read_only=read_only):
                db = Database(str(path), read_only=read_only)
                self.addCleanup(db.close)
                self.assertIsNone(db.read_dashboard())
                with self.assertRaises(KeyError):
                    db.read_metrics(self.run_id)
                self.assertFalse(path.exists())
        self.assertIsNone(self.reader.read_dashboard("unknown"))
        with self.assertRaises(KeyError):
            self.reader.read_metrics("unknown")

    def test_initialized_database_without_runs(self):
        empty_db = Database(str(Path(self.path).with_name("empty.sqlite3")))
        self.addCleanup(empty_db.close)
        empty_db.initialize()
        self.assertIsNone(empty_db.read_dashboard())

    def test_run_without_ticks(self):
        self.assertEqual(
            self.reader.read_dashboard(),
            {"run": self.run, "system": None, "lights": None, "readings": {},
             "history": [], "metrics": None},
        )
        self.assertEqual(
            self.reader.read_metrics(self.run_id),
            {"ticks": 0, "arrived": 0, "departed": 0, "remaining": 0, "mean_wait_s": None,
             "max_wait_s": None, "throughput_vehicles_per_min": None, "mean_total_queue": None},
        )

    def test_latest_run_uses_start_time_then_run_id(self):
        older_id = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        newest_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        self.db.start_run(self.run | {"run_id": newest_id})
        self.db.start_run(
            self.run | {"run_id": older_id, "started_at": "2026-12-02T12:00:00.000Z"},
        )
        self.assertEqual(self.reader.read_dashboard()["run"]["run_id"], newest_id)
        self.assertEqual(self.reader.read_dashboard(older_id)["run"]["run_id"], older_id)

    def test_history_requires_a_positive_integer(self):
        for invalid in (0, -1, True, 1.5):
            with self.subTest(history_ticks=invalid), self.assertRaises(ValueError):
                self.reader.read_dashboard(history_ticks=invalid)

    def test_metrics_for_ticks_without_departures(self):
        system, lights, readings, departures = bundle(0)
        readings[0].update(arrivals=1, queue_length=1)
        self.db.write_tick(system, lights, readings, departures)
        self.assertEqual(
            self.reader.read_metrics(self.run_id),
            {"ticks": 1, "arrived": 1, "departed": 0, "remaining": 1, "mean_wait_s": None,
             "max_wait_s": None, "throughput_vehicles_per_min": 0.0, "mean_total_queue": 1.0},
        )

    def test_snapshot_and_metrics_use_committed_rows(self):
        # The north vehicle arrives on tick 0 and leaves on tick 3.
        # South has immediate service on tick 3. East stays queued from tick 1.
        for tick in range(3):
            system, lights, readings, departures = bundle(tick)
            readings[0].update(arrivals=int(tick == 0), queue_length=1)
            readings[2].update(arrivals=int(tick == 1), queue_length=int(tick >= 1))
            self.db.write_tick(system, lights, readings, departures)
        system, lights, readings, departures = bundle(3, {"north": 1, "south": 3})
        readings[0]["arrivals"] = 0
        readings[2]["queue_length"] = 1
        departures[0]["arrival_tick"] = 0
        self.db.write_tick(system, lights, list(reversed(readings)), departures)
        self.db.finish_run(self.run_id, "2026-12-03T12:00:04.000Z")

        expected = {
            "ticks": 4, "arrived": 3, "departed": 2, "remaining": 1,
            "mean_wait_s": 1.5, "max_wait_s": 3,
            "throughput_vehicles_per_min": 30.0, "mean_total_queue": 1.5,
        }
        snapshot = self.reader.read_dashboard(history_ticks=2)
        self.assertEqual(self.reader.read_metrics(self.run_id), expected)
        self.assertEqual(snapshot["metrics"], expected)
        self.assertEqual(snapshot["system"], system)
        self.assertEqual(snapshot["lights"], lights)
        self.assertEqual(snapshot["readings"], {reading["road"]: reading for reading in readings})
        self.assertEqual(snapshot["run"]["ended_at"], "2026-12-03T12:00:04.000Z")
        self.assertEqual(
            [(reading["tick"], reading["road"]) for reading in snapshot["history"]],
            [(tick, road) for tick in (2, 3) for road in ROADS],
        )
        self.assertEqual(snapshot["history"][0]["timestamp"], "2026-12-03T12:00:02.000Z")
        self.assertEqual(len(self.reader.read_dashboard()["history"]), 16)

    def test_metrics_detect_inconsistent_vehicle_counts(self):
        system, lights, readings, departures = bundle(0)
        readings[0].update(arrivals=1, queue_length=1)
        self.db.write_tick(system, lights, readings, departures)
        connection = self.db._connect()
        with connection:
            connection.execute("UPDATE sensor_readings SET queue_length = 0 WHERE road = 'north'")
        with self.assertRaisesRegex(ValueError, "Vehicle counts do not reconcile"):
            self.reader.read_metrics(self.run_id)

    def test_dashboard_pins_snapshot_across_writer_commit(self):
        self.db.write_tick(*bundle(0))
        real_read_metrics = database._read_metrics

        def commit_then_read_metrics(connection, run_id):
            self.db.write_tick(*bundle(1))
            return real_read_metrics(connection, run_id)

        with patch.object(database, "_read_metrics", side_effect=commit_then_read_metrics):
            snapshot = self.reader.read_dashboard()
        self.assertEqual(snapshot["system"]["tick"], 0)
        self.assertEqual({reading["tick"] for reading in snapshot["history"]}, {0})
        self.assertEqual(snapshot["metrics"]["ticks"], 1)

        refreshed = self.reader.read_dashboard()
        self.assertEqual(refreshed["system"]["tick"], 1)
        self.assertEqual(refreshed["metrics"]["ticks"], 2)
