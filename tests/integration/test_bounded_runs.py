"""Opt-in MQTT and SQLite acceptance through a full cycle in both modes."""

import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

import config
from contracts import validate_mqtt_message
from database import Database


ROOT = Path(__file__).resolve().parents[2]
TICKS = config.ALL_RED_S + 3
TOPICS = (
    *config.SENSOR_TOPICS.values(), config.LIGHT_COMMAND_TOPIC,
    config.LIGHT_STATUS_TOPIC, config.SYSTEM_STATUS_TOPIC,
)


def port_open():
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, config.MQTT_PORT), timeout=0.2):
                return True
        except OSError:
            continue
    return False


def wait_until(predicate, description, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}")


def stop_broker(broker):
    if broker.poll() is None:
        broker.terminate()
        try:
            broker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            broker.kill()
            broker.wait(timeout=5)


@unittest.skipUnless(
    os.environ.get("SMARTTRAFFIC_E2E") == "1", "set SMARTTRAFFIC_E2E=1 for live integration",
)
class BoundedRunTest(unittest.TestCase):
    def test_fixed_and_adaptive_persist_mqtt_tick_bundles(self):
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

        broker = subprocess.Popen(
            [str(Path(executable).resolve()), "-c", str(ROOT / "mosquitto.conf")],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(stop_broker, broker)

        def broker_ready():
            self.assertIsNone(broker.poll(), "Test-owned Mosquitto exited during startup")
            return port_open()

        wait_until(broker_ready, "test-owned broker")
        observer = MqttClient(config.MQTT_HOST, config.MQTT_PORT, "wp05-bounded-observer")
        self.addCleanup(observer.stop)
        observer.start(TOPICS)
        wait_until(observer.is_ready, "observer subscriptions")

        with tempfile.TemporaryDirectory() as folder:
            for mode in ("fixed", "adaptive"):
                with self.subTest(mode=mode):
                    path = Path(folder) / f"{mode}.sqlite3"
                    self.run_cycle(path, mode, observer)

    def run_cycle(self, path, mode, observer):
        from dashboard import load_snapshot

        # Each NS road gets one arrival per tick and EW gets none.
        first_adaptive_green = min(
            config.MAX_GREEN_S,
            config.MIN_GREEN_S + config.ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE * 2 * config.ALL_RED_S,
        )
        greens = 2 * config.FIXED_GREEN_S if mode == "fixed" else first_adaptive_green + config.MIN_GREEN_S
        ticks = config.ALL_RED_S + 1 + greens + 2 * (config.YELLOW_S + config.ALL_RED_S + 1) + 1
        messages = {}
        observed_snapshots = set()

        def collect():
            for topic, message in observer.drain():
                self.assertTrue(validate_mqtt_message(topic, message), (topic, message))
                if message["tick"] < ticks and message.get("state") != "stopped":
                    key = (message["run_id"], topic, message["tick"])
                    self.assertNotIn(key, messages)
                    messages[key] = message

        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as log:
            with subprocess.Popen(
                [
                    sys.executable, "-B", "main.py", "--mode", mode, "--db", str(path),
                    "--ticks", str(ticks), "--wait-for-mqtt", "--arrivals", "1", "1", "0", "0",
                ],
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            ) as app:
                def check_while_running():
                    collect()
                    if app.poll() is not None:
                        return True
                    snapshot = load_snapshot(str(path))
                    if snapshot and snapshot["system"] and snapshot["run"]["ended_at"] is None:
                        tick = snapshot["system"]["tick"]
                        if tick not in observed_snapshots:
                            self.check_live_snapshot(snapshot)
                            observed_snapshots.add(tick)
                    return False

                try:
                    wait_until(
                        check_while_running, f"{mode} full cycle to complete",
                        timeout=config.MQTT_STARTUP_TIMEOUT_S + ticks * config.SIMULATION_INTERVAL_S + 15,
                    )
                    log.seek(0)
                    output = log.read()
                    self.assertEqual(app.returncode, 0, output)
                finally:
                    if app.poll() is None:
                        app.kill()
                        app.wait(timeout=5)
        self.assertGreaterEqual(len(observed_snapshots), 2)
        run_ids = [line.removeprefix("Run ID: ") for line in output.splitlines() if line.startswith("Run ID: ")]
        self.assertEqual(len(run_ids), 1, output)
        run_id = run_ids[0]

        def last_tick_delivered():
            collect()
            return all(
                (run_id, topic, ticks - 1) in messages
                for topic in (*config.SENSOR_TOPICS.values(), config.LIGHT_STATUS_TOPIC, config.SYSTEM_STATUS_TOPIC)
            )

        wait_until(last_tick_delivered, f"{mode} final measured MQTT messages")
        self.check_bundles(path, run_id, mode, ticks, {
            (topic, tick): message
            for (message_run, topic, tick), message in messages.items() if message_run == run_id
        })

    def check_live_snapshot(self, snapshot):
        system, lights, run = snapshot["system"], snapshot["lights"], snapshot["run"]
        tick = system["tick"]
        self.assertEqual(system["run_id"], run["run_id"])
        self.assertEqual(system["mode"], run["mode"])
        self.assertEqual((lights["run_id"], lights["tick"], lights["timestamp"]),
                         (run["run_id"], tick, system["timestamp"]))
        self.assertEqual(
            [(reading["tick"], reading["road"]) for reading in snapshot["history"]],
            [(index, road) for index in range(max(0, tick - config.DASHBOARD_HISTORY_TICKS + 1), tick + 1)
             for road in config.ROADS],
        )
        self.assertTrue(all(reading["run_id"] == run["run_id"] for reading in snapshot["history"]))
        latest = {reading["road"]: reading for reading in snapshot["history"] if reading["tick"] == tick}
        self.assertEqual(snapshot["readings"], latest)
        self.assertTrue(all(reading["timestamp"] == system["timestamp"] for reading in latest.values()))
        metrics = snapshot["metrics"]
        self.assertEqual(metrics["ticks"], tick + 1)
        self.assertEqual(metrics["arrived"], 2 * (tick + 1))
        self.assertEqual(metrics["remaining"], sum(reading["queue_length"] for reading in latest.values()))
        self.assertEqual(metrics["arrived"], metrics["departed"] + metrics["remaining"])
        if tick < config.DASHBOARD_HISTORY_TICKS:
            self.assertEqual(metrics["departed"], sum(reading["departures"] for reading in snapshot["history"]))

    def check_timing(self, mode, ticks, messages):
        phase_at = [("all_red", 0, None, None)] * ticks
        group = "ns"
        green_tick = config.ALL_RED_S + 1
        expected_commands = set()
        durations = []
        while green_tick < ticks:
            issue_tick = green_tick - 1
            ready = messages[config.LIGHT_STATUS_TOPIC, issue_tick]
            command = messages[config.LIGHT_COMMAND_TOPIC, issue_tick]
            expected_commands.add(issue_tick)
            queued = sum(
                messages[config.SENSOR_TOPICS[road], issue_tick - 1]["queue_length"]
                for road in config.GROUPS[group]
            )
            duration = config.FIXED_GREEN_S if mode == "fixed" else min(
                config.MAX_GREEN_S,
                config.MIN_GREEN_S + config.ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE * queued,
            )
            durations.append((group, duration))
            self.assertEqual((command["group"], command["green_s"]), (group, duration))
            self.assertEqual(ready["next_group"], group)
            self.assertEqual(ready["ready_since_tick"], issue_tick)
            self.assertEqual(command["ready_since_tick"], issue_tick)
            yellow_tick = green_tick + duration
            clearance_tick = yellow_tick + config.YELLOW_S
            next_green = clearance_tick + config.ALL_RED_S + 1
            for tick in range(green_tick, min(yellow_tick, ticks)):
                phase_at[tick] = ("green", green_tick, group, duration)
            for tick in range(yellow_tick, min(clearance_tick, ticks)):
                phase_at[tick] = ("yellow", yellow_tick, group, duration)
            for tick in range(clearance_tick, min(next_green, ticks)):
                phase_at[tick] = ("all_red", clearance_tick, None, None)
            green_tick = next_green
            group = "ew" if group == "ns" else "ns"

        self.assertEqual([group for group, _ in durations], ["ns", "ew", "ns"])
        if mode == "adaptive":
            self.assertGreater(durations[0][1], durations[1][1])
            self.assertEqual(durations[1][1], config.MIN_GREEN_S)
            self.assertEqual(durations[2][1], config.MAX_GREEN_S)
        self.assertEqual({tick for topic, tick in messages if topic == config.LIGHT_COMMAND_TOPIC},
                         expected_commands)
        for tick, (phase, started, group, duration) in enumerate(phase_at):
            lights = messages[config.LIGHT_STATUS_TOPIC, tick]
            self.assertEqual(
                (lights["phase"], lights["phase_started_tick"], lights["active_group"], lights["green_s"]),
                (phase, started, group, duration),
                f"signal timing at tick {tick}",
            )
            self.assertEqual(lights["lights"], {
                road: phase if group is not None and road in config.GROUPS[group] else "red"
                for road in config.ROADS
            })
            self.assertEqual(lights["ready_since_tick"], tick if tick in expected_commands else None)

    def check_bundles(self, path, run_id, mode, ticks, messages):
        db = Database(str(path), read_only=True)
        try:
            snapshot = db.read_dashboard(run_id, history_ticks=ticks)
        finally:
            db.close()
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["run"]["mode"], mode)
        self.assertIsNotNone(snapshot["run"]["ended_at"])

        self.assertEqual(
            {(topic, tick) for topic, tick in messages if topic != config.LIGHT_COMMAND_TOPIC},
            {
                (topic, tick)
                for tick in range(ticks)
                for topic in (*config.SENSOR_TOPICS.values(), config.LIGHT_STATUS_TOPIC,
                              config.SYSTEM_STATUS_TOPIC)
            },
        )
        self.check_timing(mode, ticks, messages)

        history = snapshot["history"]
        self.assertEqual(
            history,
            [messages[config.SENSOR_TOPICS[road], tick] for tick in range(ticks) for road in config.ROADS],
        )
        self.assertEqual(snapshot["system"], messages[config.SYSTEM_STATUS_TOPIC, ticks - 1])
        self.assertEqual(snapshot["lights"], messages[config.LIGHT_STATUS_TOPIC, ticks - 1])

        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
            self.assertEqual(connection.execute("SELECT run_id FROM runs").fetchall(), [(run_id,)])
            tick_rows = connection.execute(
                """
                SELECT run_id, tick, timestamp, system_state, mqtt_ready, reason, phase,
                       phase_started_tick, active_group, next_group, ready_since_tick, green_s,
                       north, south, east, west
                FROM ticks ORDER BY tick
                """,
            ).fetchall()
            self.assertEqual(len(tick_rows), ticks)
            for tick, row in enumerate(tick_rows):
                system = messages[config.SYSTEM_STATUS_TOPIC, tick]
                lights = messages[config.LIGHT_STATUS_TOPIC, tick]
                self.assertEqual(system["mode"], mode)
                self.assertEqual(system["state"], "degraded" if tick == 0 else "running")
                self.assertTrue(system["mqtt_ready"])
                self.assertEqual(system["reason"], "sensor_stale" if tick == 0 else None)
                self.assertEqual(lights["timestamp"], system["timestamp"])
                for road in config.ROADS:
                    reading = messages[config.SENSOR_TOPICS[road], tick]
                    self.assertEqual(reading["timestamp"], system["timestamp"])
                self.assertEqual(
                    row,
                    (run_id, tick, system["timestamp"], system["state"], system["mqtt_ready"],
                     system["reason"], lights["phase"], lights["phase_started_tick"],
                     lights["active_group"], lights["next_group"], lights["ready_since_tick"],
                     lights["green_s"], *(lights["lights"][road] for road in config.ROADS)),
                )
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.check_raw_metrics(connection, ticks, snapshot["metrics"])

    def check_raw_metrics(self, connection, ticks, measured):
        samples = connection.execute(
            "SELECT tick, road, arrivals, departures, queue_length FROM sensor_readings ORDER BY tick, road",
        ).fetchall()
        self.assertEqual(len(samples), ticks * len(config.ROADS))
        departures = connection.execute(
            "SELECT departure_tick, road, arrival_tick FROM vehicle_departures",
        ).fetchall()
        counts = Counter((tick, road) for tick, road, _ in departures)
        queues = dict.fromkeys(config.ROADS, 0)
        arrivals = 0
        tick_queue_totals = Counter()
        for tick, road, added, served, queue in samples:
            self.assertEqual(served, counts[tick, road])
            self.assertEqual(queue, queues[road] + added - served, (tick, road))
            queues[road] = queue
            arrivals += added
            tick_queue_totals[tick] += queue
        remaining = sum(queues.values())
        self.assertEqual(arrivals, remaining + len(departures))
        waits = [tick - arrival_tick for tick, _, arrival_tick in departures]
        self.assertTrue(waits, "Expected service of queued north/south vehicles")
        self.assertGreaterEqual(min(waits), 0)
        self.assertEqual(measured, {
            "ticks": ticks, "arrived": arrivals, "departed": len(departures), "remaining": remaining,
            "mean_wait_s": sum(waits) / len(waits), "max_wait_s": max(waits),
            "throughput_vehicles_per_min": 60 * len(departures) / ticks,
            "mean_total_queue": sum(tick_queue_totals.values()) / ticks,
        })
