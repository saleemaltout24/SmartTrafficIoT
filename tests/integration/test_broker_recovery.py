"""Opt-in broker loss and recovery test for the real adaptive application."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

import config
from contracts import validate_mqtt_message
from database import Database
from test_bounded_runs import ROOT, TOPICS, port_open, stop_broker, wait_until


TICKS = 24


@unittest.skipUnless(
    os.environ.get("SMARTTRAFFIC_E2E") == "1", "set SMARTTRAFFIC_E2E=1 for live integration",
)
class BrokerRecoveryTest(unittest.TestCase):
    def start_broker(self, executable):
        self.assertFalse(port_open(), f"Loopback port {config.MQTT_PORT} is occupied")
        broker = subprocess.Popen(
            [str(Path(executable).resolve()), "-c", str(ROOT / "mosquitto.conf")],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(stop_broker, broker)

        def listening():
            self.assertIsNone(broker.poll(), "Test-owned Mosquitto exited during startup")
            return port_open()

        wait_until(listening, "test-owned broker")
        return broker

    def test_adaptive_recovers_after_broker_restart(self):
        executable = (
            os.environ.get("MOSQUITTO")
            or shutil.which("mosquitto")
            or r"C:\Program Files\mosquitto\mosquitto.exe"
        )
        if not Path(executable).is_file():
            self.skipTest("Mosquitto executable unavailable; set MOSQUITTO")
        if port_open():
            self.skipTest(f"loopback port {config.MQTT_PORT} is occupied")

        from mqtt_client import MqttClient

        broker = self.start_broker(executable)
        observer = MqttClient(config.MQTT_HOST, config.MQTT_PORT, "wp05-recovery-observer")
        self.addCleanup(observer.stop)
        observer.start(TOPICS)
        wait_until(observer.is_ready, "initial observer subscriptions")
        epoch = observer.connection_epoch()

        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "recovery.sqlite3"
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as log:
                with subprocess.Popen(
                    [
                        sys.executable, "-B", "main.py", "--mode", "adaptive",
                        "--db", str(db_path), "--ticks", str(TICKS), "--wait-for-mqtt",
                        "--arrivals", "1", "0", "1", "0",
                    ],
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                ) as app:
                    try:
                        self.exercise_restart(db_path, broker, executable, observer, epoch)
                        app.wait(timeout=TICKS * config.SIMULATION_INTERVAL_S + 10)
                        log.seek(0)
                        self.assertEqual(app.returncode, 0, log.read())
                        self.check_committed_bundles(db_path)
                    finally:
                        if app.poll() is None:
                            app.kill()
                            app.wait(timeout=5)

    def exercise_restart(self, db_path, broker, executable, observer, epoch):
        with closing(Database(str(db_path), read_only=True)) as reader:
            snapshot = None
            messages = {}

            def sample():
                nonlocal snapshot
                snapshot = reader.read_dashboard(history_ticks=TICKS)
                for topic, message in observer.drain():
                    self.assertTrue(validate_mqtt_message(topic, message), (topic, message))
                    messages[topic, message["tick"]] = message
                return snapshot is not None and snapshot["system"] is not None

            wait_until(
                lambda: sample() and snapshot["lights"]["phase"] == "green",
                "first committed adaptive green",
            )
            initial_lights = snapshot["lights"]
            run_id = snapshot["run"]["run_id"]
            initial_green_tick = initial_lights["phase_started_tick"]
            wait_until(
                lambda: sample() and (config.LIGHT_COMMAND_TOPIC, initial_green_tick - 1) in messages,
                "initial observed command",
            )
            stale_command = messages[config.LIGHT_COMMAND_TOPIC, initial_green_tick - 1] | {
                "group": initial_lights["next_group"],
                "green_s": config.MIN_GREEN_S,
            }
            self.assertEqual(stale_command["run_id"], run_id)
            self.assertTrue(validate_mqtt_message(config.LIGHT_COMMAND_TOPIC, stale_command))
            stop_broker(broker)
            wait_until(lambda: not observer.is_ready(), "observer to see broker loss")
            wait_until(
                lambda: sample() and snapshot["system"]["reason"] == "mqtt_unavailable",
                "committed outage tick",
            )
            outage_tick = snapshot["system"]["tick"]
            wait_until(
                lambda: sample() and snapshot["system"]["tick"] > outage_tick,
                "continued commits with broker down",
            )
            restart_after_tick = snapshot["system"]["tick"]
            self.start_broker(executable)
            wait_until(
                lambda: observer.is_ready() and observer.connection_epoch() > epoch,
                "observer reconnect and subscriptions",
            )

            def recovery_tick_committed():
                if not sample():
                    return False
                system = snapshot["system"]
                tick = system["tick"]
                if tick <= restart_after_tick or not system["mqtt_ready"]:
                    return False

                # MQTT can arrive before the writer commits the same tick.
                heartbeat = messages.get((config.SYSTEM_STATUS_TOPIC, tick))
                lights = messages.get((config.LIGHT_STATUS_TOPIC, tick))
                if heartbeat is None or lights is None:
                    return False
                self.assertEqual(heartbeat["run_id"], run_id)
                self.assertEqual(heartbeat, system)
                self.assertEqual(lights, snapshot["lights"])
                return True

            wait_until(
                recovery_tick_committed,
                "matching post-restart MQTT heartbeat and lights in a committed SQLite tick",
            )
            injection_tick = snapshot["system"]["tick"]
            self.assertGreater(injection_tick - stale_command["tick"], config.COMMAND_MAX_AGE_TICKS)
            self.assertTrue(observer.publish(config.LIGHT_COMMAND_TOPIC, stale_command))
            wait_until(
                lambda: sample() and messages.get(
                    (config.LIGHT_COMMAND_TOPIC, stale_command["tick"]),
                ) == stale_command,
                "delivered stale command replay",
            )

            wait_until(
                lambda: sample() and snapshot["lights"]["phase"] == "green"
                and snapshot["lights"]["phase_started_tick"] > restart_after_tick,
                "resumed adaptive green",
            )
            green_tick = snapshot["lights"]["phase_started_tick"]
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as connection:
                rows = connection.execute(
                    """
                    SELECT tick, mqtt_ready, system_state, reason, phase, phase_started_tick,
                           ready_since_tick, active_group, green_s, north, south, east, west
                    FROM ticks WHERE run_id = ? AND tick BETWEEN ? AND ? ORDER BY tick
                    """,
                    (run_id, initial_green_tick + 1, green_tick),
                ).fetchall()

            outage = [row for row in rows if row[3] == "mqtt_unavailable"]
            self.assertGreaterEqual(len(outage), 2)
            for tick, mqtt_ready, state, _, phase, _, token, _, _, *colors in outage:
                with self.subTest(outage_tick=tick):
                    self.assertEqual((mqtt_ready, state, phase, token), (0, "degraded", "all_red", None))
                    self.assertEqual(colors, ["red"] * len(config.ROADS))

            recovery = [row for row in rows if row[0] > outage[-1][0]]
            enabled_tick = recovery[0][0]
            self.assertEqual(recovery[0][1:7], (1, "degraded", "sensor_stale", "all_red", enabled_tick, None))
            self.assertGreaterEqual(green_tick - enabled_tick, config.ALL_RED_S + 1)
            for row in recovery[:-1]:
                self.assertEqual(row[1], 1)
                self.assertEqual(row[4], "all_red")
                self.assertEqual(row[9:], ("red",) * len(config.ROADS))

            issue_tick = green_tick - 1
            self.assertGreaterEqual(injection_tick, enabled_tick)
            self.assertLess(injection_tick, green_tick)
            wait_until(
                lambda: sample()
                and (config.LIGHT_COMMAND_TOPIC, issue_tick) in messages
                and all((topic, issue_tick - 1) in messages for topic in config.SENSOR_TOPICS.values()),
                "new command and fresh readings for all four approaches",
            )
            command = messages[config.LIGHT_COMMAND_TOPIC, issue_tick]
            self.assertEqual(command["run_id"], run_id)
            self.assertEqual(recovery[-2][2], "running")
            self.assertEqual(command["ready_since_tick"], recovery[-2][6])
            self.assertGreater(command["ready_since_tick"], stale_command["ready_since_tick"])
            self.assertEqual(recovery[-1][4:9], ("green", green_tick, None, command["group"], command["green_s"]))
            self.assertNotEqual(command["green_s"], stale_command["green_s"])
            for topic in config.SENSOR_TOPICS.values():
                self.assertEqual(messages[topic, issue_tick - 1]["run_id"], run_id)

    def check_committed_bundles(self, db_path):
        with closing(Database(str(db_path), read_only=True)) as reader:
            snapshot = reader.read_dashboard(history_ticks=TICKS)
        self.assertIsNotNone(snapshot["run"]["ended_at"])
        run_id = snapshot["run"]["run_id"]
        history = snapshot["history"]
        self.assertEqual(
            [(reading["run_id"], reading["tick"], reading["road"]) for reading in history],
            [(run_id, tick, road) for tick in range(TICKS) for road in config.ROADS],
        )
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as connection:
            self.assertEqual(connection.execute("SELECT run_id FROM runs").fetchall(), [(run_id,)])
            self.assertEqual(
                connection.execute("SELECT run_id, tick FROM ticks ORDER BY tick").fetchall(),
                [(run_id, tick) for tick in range(TICKS)],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sensor_readings").fetchone()[0], len(history),
            )
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            departures = Counter(connection.execute(
                "SELECT departure_tick, road FROM vehicle_departures",
            ))
            outage_ticks = {
                tick for (tick,) in connection.execute(
                    "SELECT tick FROM ticks WHERE reason = 'mqtt_unavailable'",
                )
            }
        for reading in history:
            if reading["tick"] in outage_ticks:
                self.assertEqual(reading["departures"], 0)
                self.assertEqual(reading["arrivals"], int(reading["road"] in ("north", "east")))
        self.assertEqual(departures, Counter({
            (reading["tick"], reading["road"]): reading["departures"]
            for reading in history if reading["departures"]
        }))
        self.assertEqual(snapshot["metrics"]["ticks"], TICKS)
        self.assertEqual(snapshot["metrics"]["arrived"], 2 * TICKS)
