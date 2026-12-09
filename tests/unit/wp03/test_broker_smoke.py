"""Opt-in smoke check of MqttClient against a real local Mosquitto broker.

Skipped unless SMARTTRAFFIC_BROKER_SMOKE=1. The test starts and restarts its own
broker with the repository's mosquitto.conf, so port 1883 must be free. Run from
the repository root:

    SMARTTRAFFIC_BROKER_SMOKE=1 python -m unittest discover -s tests/unit/wp03 -p test_broker_smoke.py -v

PowerShell:

    $env:SMARTTRAFFIC_BROKER_SMOKE = "1"
    python -m unittest discover -s tests/unit/wp03 -p test_broker_smoke.py -v

Set MOSQUITTO to the broker executable if it is not on PATH.
"""

import json
import os
import shutil
import socket
import subprocess
import time
import unittest
from pathlib import Path

import paho.mqtt.client as mqtt

import config
from mqtt_client import MqttClient

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures"
ENABLED = os.environ.get("SMARTTRAFFIC_BROKER_SMOKE") == "1"
MAIN_TOPICS = (*config.SENSOR_TOPICS.values(), config.LIGHT_COMMAND_TOPIC)
NORTH = config.SENSOR_TOPICS["north"]
DEADLINE_S = 20


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def find_mosquitto():
    candidates = [os.environ.get("MOSQUITTO"), shutil.which("mosquitto"),
                  "/usr/sbin/mosquitto", "/opt/homebrew/sbin/mosquitto",
                  "/usr/local/sbin/mosquitto", r"C:\Program Files\mosquitto\mosquitto.exe"]
    return next((path for path in candidates if path and Path(path).is_file()), None)


def port_open():
    try:
        with socket.create_connection(("127.0.0.1", config.MQTT_PORT), timeout=0.2):
            return True
    except OSError:
        return False


def wait_until(predicate, message, timeout=DEADLINE_S):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {message}")


@unittest.skipUnless(ENABLED, "set SMARTTRAFFIC_BROKER_SMOKE=1 to run the live broker check")
class BrokerSmokeTest(unittest.TestCase):
    def setUp(self):
        self.mosquitto = find_mosquitto()
        if self.mosquitto is None:
            self.skipTest("mosquitto executable not found; set MOSQUITTO")
        if port_open():
            self.skipTest("port 1883 is busy; stop other brokers before this check")
        self.broker = None
        self.addCleanup(self.stop_broker)

    def start_broker(self):
        self.broker = subprocess.Popen(
            [self.mosquitto, "-c", str(ROOT / "mosquitto.conf")], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_until(port_open, "broker to listen on 127.0.0.1:1883", timeout=10)

    def stop_broker(self):
        if self.broker is not None and self.broker.poll() is None:
            self.broker.terminate()
            self.broker.wait(timeout=10)
        wait_until(lambda: not port_open(), "broker port to close", timeout=10)

    def adapter(self, client_id, topics):
        client = MqttClient(config.MQTT_HOST, config.MQTT_PORT, client_id)
        self.addCleanup(client.stop)
        client.start(topics)
        return client

    def collect(self, client, count):
        received = []

        def enough():
            received.extend(client.drain())
            return len(received) >= count

        wait_until(enough, f"{count} message(s)")
        time.sleep(0.2)
        received.extend(client.drain())
        return received

    def test_round_trip_disconnect_and_resubscribe(self):
        self.start_broker()
        main = self.adapter("smoke-main", MAIN_TOPICS)
        sender = self.adapter("smoke-sender", (config.SYSTEM_STATUS_TOPIC,))
        wait_until(lambda: main.is_ready() and sender.is_ready(), "both adapters ready")
        self.assertEqual(main.connection_epoch(), 1)

        # Round trip with shared topics and fixtures, in publish order.
        reading, command = fixture("sensor_reading"), fixture("light_command")
        self.assertTrue(sender.publish(NORTH, reading))
        self.assertTrue(sender.publish(config.LIGHT_COMMAND_TOPIC, command))
        self.assertEqual(self.collect(main, 2),
                         [(NORTH, reading), (config.LIGHT_COMMAND_TOPIC, command)])

        # Raw publishes: malformed payloads are dropped, a valid one still arrives.
        raw = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="smoke-raw",
                          protocol=mqtt.MQTTv311)
        raw.connect("127.0.0.1", config.MQTT_PORT)
        raw.loop_start()
        self.addCleanup(raw.loop_stop)
        self.addCleanup(raw.disconnect)
        for payload in (b"\xff\xfe", b"{bad json", b"[1,2]", b'{"tick":1,"tick":2}'):
            raw.publish(NORTH, payload, qos=0).wait_for_publish(5)
        raw.publish(NORTH, json.dumps(dict(reading, tick=5)), qos=0).wait_for_publish(5)
        self.assertEqual(self.collect(main, 1), [(NORTH, dict(reading, tick=5))])

        # A retained message is never delivered to a new subscriber.
        raw.publish(config.SENSOR_TOPICS["east"], json.dumps(dict(reading, road="east")),
                    qos=0, retain=True).wait_for_publish(5)
        late = self.adapter("smoke-late", MAIN_TOPICS)
        wait_until(late.is_ready, "late subscriber ready")
        time.sleep(0.5)
        self.assertEqual(late.drain(), [])
        main.drain()

        # Broker loss: readiness drops, publishing fails, undrained input is cleared.
        self.assertTrue(sender.publish(NORTH, dict(reading, tick=6)))
        wait_until(lambda: len(main._inbox) == 1, "undrained message in main's inbox")
        self.stop_broker()
        wait_until(lambda: not main.is_ready(), "main to notice the outage")
        self.assertFalse(main.publish(NORTH, reading))
        self.assertEqual(main.drain(), [])

        # Restart: new epoch, resubscribed, old message gone, new traffic flows.
        self.start_broker()
        wait_until(lambda: main.is_ready() and sender.is_ready(), "both adapters ready again")
        self.assertEqual(main.connection_epoch(), 2)
        self.assertEqual(main.drain(), [])
        self.assertTrue(sender.publish(NORTH, dict(reading, tick=7)))
        self.assertEqual(self.collect(main, 1), [(NORTH, dict(reading, tick=7))])

        main.stop()
        main.stop()
        self.assertFalse(main.is_ready())


if __name__ == "__main__":
    unittest.main()
