"""Live check against a real Mosquitto. Run alone, with port 1883 free:

    python -m tests.v2.wp03.broker_smoke

Not named test_*.py on purpose: CI fails on skipped tests and has no broker here.
Starts and stops its own broker from the repository mosquitto.conf.
"""
import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

import paho.mqtt.publish

from tests.v2.foundation.fakes import fixture
from v2.iot import Bus
from v2.shared import config as c

ROOT = Path(__file__).resolve().parents[3]


def wait(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.02)


def broker(binary):
    process = subprocess.Popen([binary, "-c", str(ROOT / "mosquitto.conf")],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def listening():
        with socket.socket() as probe:
            return probe.connect_ex((c.HOST, c.MQTT_PORT)) == 0
    wait(listening)
    assert process.poll() is None, "broker exited; is port 1883 already in use?"
    return process


def main():
    binary = shutil.which("mosquitto") or shutil.which("mosquitto", path="/usr/sbin")
    if not binary:
        raise SystemExit("mosquitto not found")
    with socket.socket() as probe:
        if probe.connect_ex((c.HOST, c.MQTT_PORT)) == 0:
            raise SystemExit("port 1883 is in use; stop the other broker first")
    command = fixture("commands")[0]
    topic = c.topic(command["run_id"], "J01", "command")
    process, bus = broker(binary), Bus()
    received = []

    def got(count):
        received.extend(bus.drain())
        return len(received) >= count

    try:
        bus.start(command["run_id"], fixture("map"))
        wait(lambda: bus.health()[0])
        bus.publish(topic, command)
        wait(lambda: got(1))
        assert received == [(topic, command)]
        print("PASS round trip")

        # A retained message delivered live arrives unflagged, so test the replay on reconnect.
        paho.mqtt.publish.single(topic, json.dumps(command), retain=True, hostname=c.HOST)
        wait(lambda: got(2))
        received.clear()
        generation = bus.health()[1]
        bus._client.disconnect()
        wait(lambda: bus.health() == (True, generation + 1))
        time.sleep(0.3)
        assert bus.drain() == [], "retained message accepted"
        print("PASS retained replay rejected after reconnect")

        process.terminate()
        process.wait()
        wait(lambda: not bus.health()[0])
        try:
            bus.publish(topic, command)
        except RuntimeError:
            print("PASS publish refused while offline")
        else:
            raise AssertionError("published while offline")
        process = broker(binary)
        wait(lambda: bus.health()[0], 40)
        assert bus.health()[1] == generation + 2 and bus.drain() == []
        print("PASS broker restart, no replay")
    finally:
        bus.close()
        process.terminate()
        process.wait()


if __name__ == "__main__":
    main()
