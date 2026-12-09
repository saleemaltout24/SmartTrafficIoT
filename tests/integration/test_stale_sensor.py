"""Opt-in adaptive sensor starvation while the test-owned broker stays online."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from queue import Empty, Queue
from threading import Event

import config
from contracts import validate_mqtt_message
from test_bounded_runs import ROOT, TOPICS, port_open, stop_broker, wait_until


MISSING_ROAD = "north"
TICKS = config.MIN_GREEN_S + config.YELLOW_S + 2 * config.ALL_RED_S + config.SENSOR_STALE_TICKS + 12

# Only the selected outgoing sensor message is dropped. The real application
# still generates and stores all readings and receives messages from Mosquitto.
FAULT_ENTRY_POINT = """
import sys
from pathlib import Path

from mqtt_client import MqttClient
import main

marker, withheld_topic = Path(sys.argv[1]), sys.argv[2]
publish = MqttClient.publish

def publish_with_sensor_fault(self, topic, payload):
    if topic == withheld_topic and marker.is_file():
        return False
    return publish(self, topic, payload)

MqttClient.publish = publish_with_sensor_fault
raise SystemExit(main.main(sys.argv[3:]))
"""


@unittest.skipUnless(
    os.environ.get("SMARTTRAFFIC_E2E") == "1", "set SMARTTRAFFIC_E2E=1 for live integration",
)
class StaleSensorTest(unittest.TestCase):
    def test_adaptive_waits_for_withheld_sensor_on_healthy_broker(self):
        executable = (
            os.environ.get("MOSQUITTO")
            or shutil.which("mosquitto")
            or r"C:\Program Files\mosquitto\mosquitto.exe"
        )
        if not Path(executable).is_file():
            self.skipTest("Mosquitto executable unavailable; set MOSQUITTO")
        if port_open():
            self.skipTest(f"loopback port {config.MQTT_PORT} is occupied")

        from dashboard import build_view, STATE_FINISHED
        from mqtt_client import MqttClient

        broker = subprocess.Popen(
            [str(Path(executable).resolve()), "-c", str(ROOT / "mosquitto.conf")],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(stop_broker, broker)

        def listening():
            self.assertIsNone(broker.poll(), "Test-owned Mosquitto exited during startup")
            return port_open()

        wait_until(listening, "test-owned broker")
        observer = MqttClient(config.MQTT_HOST, config.MQTT_PORT, "wp05-stale-sensor-observer")
        self.addCleanup(observer.stop)
        observer.start(TOPICS)
        wait_until(observer.is_ready, "observer subscriptions")
        raw_commands = self.subscribe_to_raw_commands()

        with tempfile.TemporaryDirectory() as folder:
            db_path = str(Path(folder) / "stale.sqlite3")
            marker = Path(folder) / "withhold-north"
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as log:
                with subprocess.Popen(
                    [
                        sys.executable, "-B", "-c", FAULT_ENTRY_POINT, str(marker),
                        config.SENSOR_TOPICS[MISSING_ROAD], "--mode", "adaptive", "--db", db_path,
                        "--wait-for-mqtt", "--ticks", str(TICKS), "--arrivals", "0", "0", "0", "0",
                    ],
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                ) as app:
                    try:
                        self.exercise_sensor_fault(db_path, marker, observer, raw_commands, broker, app)
                        app.wait(timeout=TICKS * config.SIMULATION_INTERVAL_S + 10)
                        log.seek(0)
                        self.assertEqual(app.returncode, 0, log.read())
                    finally:
                        if app.poll() is None:
                            app.kill()
                            app.wait(timeout=5)
            finished = build_view(db_path)
            self.assertEqual(finished.state, STATE_FINISHED)
            self.assertIsNotNone(finished.snapshot["run"]["ended_at"])
            self.assertEqual(finished.snapshot["metrics"]["ticks"], TICKS)

    def subscribe_to_raw_commands(self):
        import paho.mqtt.client as mqtt

        commands = Queue()
        acknowledged = Event()
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id="wp05-raw-command-observer",
            protocol=mqtt.MQTTv311,
        )

        def on_connect(client, userdata, flags, reason_code, properties):
            if not reason_code.is_failure:
                client.subscribe(config.LIGHT_COMMAND_TOPIC, qos=config.MQTT_QOS)

        def on_subscribe(client, userdata, mid, reason_codes, properties):
            if len(reason_codes) == 1 and not reason_codes[0].is_failure:
                acknowledged.set()

        def on_message(client, userdata, message):
            if message.topic == config.LIGHT_COMMAND_TOPIC:
                commands.put(message.payload)

        client.on_connect = on_connect
        client.on_subscribe = on_subscribe
        client.on_message = on_message
        client.connect(config.MQTT_HOST, config.MQTT_PORT)
        self.addCleanup(client.loop_stop)
        self.addCleanup(client.disconnect)
        client.loop_start()
        wait_until(acknowledged.is_set, "raw command observer subscription acknowledgement")
        return commands

    def exercise_sensor_fault(self, db_path, marker, observer, raw_commands, broker, app):
        from dashboard import build_view, classify_snapshot, last_update_timestamp, parse_wire_timestamp
        from dashboard import STATE_ACTIVE, STATE_STALE

        messages = {}
        view = None
        epoch = observer.connection_epoch()

        def sample():
            nonlocal view
            self.assertIsNone(app.poll(), "Application exited during the fault scenario")
            self.assertIsNone(broker.poll(), "Broker exited during the fault scenario")
            self.assertTrue(observer.is_ready())
            self.assertEqual(observer.connection_epoch(), epoch)
            for topic, message in observer.drain():
                messages[topic, message["tick"]] = message
            view = build_view(db_path)
            return view.snapshot is not None and view.snapshot["lights"] is not None

        wait_until(lambda: sample() and view.snapshot["lights"]["phase"] == "green", "initial adaptive green")
        self.assertEqual(view.state, STATE_ACTIVE)
        initial = view.snapshot["lights"]
        initial_end = initial["phase_started_tick"] + initial["green_s"]
        marker.touch()
        wait_until(
            lambda: sample() and view.snapshot["system"]["reason"] == "sensor_stale",
            "adaptive staleness while MQTT stays ready",
        )
        stale = view.snapshot
        stale_tick = stale["system"]["tick"]
        self.assertGreater(stale_tick, initial["tick"])
        self.assertEqual(view.state, STATE_ACTIVE)
        self.assertTrue(stale["system"]["mqtt_ready"])
        old_clock = parse_wire_timestamp(last_update_timestamp(stale)) + timedelta(
            seconds=config.DASHBOARD_STALE_S + 1,
        )
        self.assertEqual(classify_snapshot(stale, now=old_clock), STATE_STALE)

        wait_until(
            lambda: sample() and view.snapshot["lights"]["ready_since_tick"] is not None,
            "all-red ready window while a road is stale",
            timeout=config.MIN_GREEN_S + config.YELLOW_S + config.ALL_RED_S + 5,
        )
        ready = view.snapshot["lights"]
        self.assertEqual(ready["phase_started_tick"], initial_end + config.YELLOW_S)
        self.assertEqual(ready["ready_since_tick"], ready["phase_started_tick"] + config.ALL_RED_S)
        invalid = {
            "version": config.SCHEMA_VERSION, "run_id": ready["run_id"], "tick": ready["tick"],
            "ready_since_tick": ready["ready_since_tick"], "group": ready["next_group"],
            "green_s": config.MIN_GREEN_S - 1,
        }
        self.assertFalse(validate_mqtt_message(config.LIGHT_COMMAND_TOPIC, invalid))
        deadline = time.monotonic() + 10
        self.assertTrue(observer.publish(config.LIGHT_COMMAND_TOPIC, invalid))

        def invalid_delivered():
            while True:
                try:
                    payload = raw_commands.get_nowait()
                except Empty:
                    return False
                if json.loads(payload) == invalid:
                    return True

        wait_until(
            invalid_delivered, "raw MQTT delivery of the invalid command",
            timeout=deadline - time.monotonic(),
        )
        next_ticks = range(invalid["tick"] + 1, invalid["tick"] + 3)
        wait_until(
            lambda: sample() and view.snapshot["system"]["tick"] >= next_ticks[-1],
            "two committed ticks after the invalid command",
            timeout=deadline - time.monotonic(),
        )
        with closing(sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True)) as connection:
            post_command = connection.execute(
                """
                SELECT tick, mqtt_ready, system_state, reason, phase, north, south, east, west
                FROM ticks WHERE run_id = ? AND tick BETWEEN ? AND ? ORDER BY tick
                """,
                (invalid["run_id"], next_ticks[0], next_ticks[-1]),
            ).fetchall()
        self.assertEqual(post_command, [
            (tick, 1, "degraded", "sensor_stale", "all_red", *("red",) * len(config.ROADS))
            for tick in next_ticks
        ])
        last_withheld = view.snapshot["system"]["tick"]
        self.assertEqual(view.snapshot["lights"]["phase"], "all_red")
        marker.unlink()
        wait_until(
            lambda: sample() and view.snapshot["lights"]["phase"] == "green"
            and view.snapshot["lights"]["phase_started_tick"] > last_withheld,
            "adaptive operation resumed with fresh readings",
        )
        resumed = view.snapshot["lights"]
        self.assertEqual(resumed["active_group"], ready["next_group"])
        self.assertEqual(resumed["green_s"], config.MIN_GREEN_S)
        self.assertEqual(view.state, STATE_ACTIVE)
        green_tick = resumed["phase_started_tick"]
        wait_until(
            lambda: sample() and all(
                (topic, tick) in messages
                for tick in range(stale_tick, green_tick + 1)
                for topic in (config.SYSTEM_STATUS_TOPIC, config.LIGHT_STATUS_TOPIC)
            ),
            "stale and resumed MQTT status sequence",
        )

        withheld_topic = config.SENSOR_TOPICS[MISSING_ROAD]
        for tick in range(stale_tick, last_withheld + 1):
            self.assertNotIn((withheld_topic, tick), messages)
            for road in config.ROADS:
                if road != MISSING_ROAD:
                    self.assertIn((config.SENSOR_TOPICS[road], tick), messages)
            status = messages[config.SYSTEM_STATUS_TOPIC, tick]
            self.assertEqual((status["mqtt_ready"], status["state"], status["reason"]),
                             (True, "degraded", "sensor_stale"))
            expected_phase = (
                "green" if tick < initial_end else
                "yellow" if tick < initial_end + config.YELLOW_S else "all_red"
            )
            self.assertEqual(messages[config.LIGHT_STATUS_TOPIC, tick]["phase"], expected_phase)
            self.assertNotIn((config.LIGHT_COMMAND_TOPIC, tick), messages)

        issue_tick = green_tick - 1
        command = messages[config.LIGHT_COMMAND_TOPIC, issue_tick]
        self.assertTrue(validate_mqtt_message(config.LIGHT_COMMAND_TOPIC, command))
        self.assertEqual(command["ready_since_tick"], ready["ready_since_tick"])
        self.assertEqual(messages[config.SYSTEM_STATUS_TOPIC, issue_tick]["state"], "running")
        for topic in config.SENSOR_TOPICS.values():
            self.assertIn((topic, issue_tick - 1), messages)
        self.assertGreater(issue_tick - 1, last_withheld)
