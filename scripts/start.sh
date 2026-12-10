#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
export PATH="$PATH:/opt/homebrew/sbin:/usr/local/sbin:/usr/sbin:/sbin"

if [[ ! -x .venv/bin/python ]]; then
    echo "Run ./scripts/setup.sh to create the project virtual environment first." >&2
    exit 1
fi

# Use Python for bounded readiness checks and to supervise only our child processes.
exec .venv/bin/python -u - "$@" <<'PY'
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

import config
from main import _parse_args

DASHBOARD_HOST = "127.0.0.1"
DASHBOARD_PORT = 8501
DASHBOARD_URL = f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}"


def port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except ConnectionRefusedError:
        return False


def mqtt_ready():
    result = None

    def on_connect(client, userdata, flags, reason, properties):
        nonlocal result
        result = not reason.is_failure

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311)
    client.connect_timeout = 0.5
    client.on_connect = on_connect
    try:
        client.connect(config.MQTT_HOST, config.MQTT_PORT)
        deadline = time.monotonic() + 1
        while result is None and time.monotonic() < deadline:
            if client.loop(timeout=0.2) != mqtt.MQTT_ERR_SUCCESS:
                break
        return result is True
    except OSError:
        return False
    finally:
        client.disconnect()


def dashboard_ready():
    try:
        with local_http.open(f"{DASHBOARD_URL}/_stcore/health", timeout=0.5) as response:
            return response.read() == b"ok"
    except (URLError, TimeoutError):
        return False


def wait_until_ready(process, name, probe, seconds):
    deadline = time.monotonic() + seconds
    while not stopping and time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{name} exited during startup (status {process.returncode}).")
        if probe():
            return
        time.sleep(0.2)
    if not stopping:
        raise RuntimeError(f"{name} did not become ready within {seconds} seconds.")


def stop(process, signum):
    if process is None or process.poll() is not None:
        return
    try:
        process.send_signal(signum)
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def request_stop(signum, frame):
    global stopping
    stopping = True


sys.argv[0] = "scripts/start.sh"
arguments = ["--wait-for-mqtt", *sys.argv[1:]]
args = _parse_args(arguments)

try:
    import paho.mqtt.client as mqtt
    import streamlit
except ImportError as error:
    sys.exit(f"Missing project dependencies ({error}). Run ./scripts/setup.sh.")

stopping = False
signal.signal(signal.SIGINT, request_stop)
signal.signal(signal.SIGTERM, request_stop)
local_http = build_opener(ProxyHandler({}))
broker = simulation = dashboard = None

try:
    if port_open(DASHBOARD_HOST, DASHBOARD_PORT):
        raise RuntimeError(f"Dashboard port {DASHBOARD_PORT} is in use. Stop its owner before starting the demo.")

    if port_open(config.MQTT_HOST, config.MQTT_PORT):
        if not mqtt_ready():
            raise RuntimeError(f"Port {config.MQTT_PORT} is in use by a service that did not accept an MQTT connection.")
        print(f"Reusing the local MQTT broker on port {config.MQTT_PORT}.")
    else:
        executable = shutil.which("mosquitto")
        if executable is None:
            raise RuntimeError("Mosquitto is missing. Run ./scripts/setup.sh for installation guidance.")
        if not stopping:
            broker = subprocess.Popen([executable, "-c", "mosquitto.conf"], start_new_session=True)
            wait_until_ready(broker, "Mosquitto", mqtt_ready, 10)

    if not stopping:
        dashboard = subprocess.Popen(
            [
                sys.executable, "-m", "streamlit", "run", "dashboard.py",
                "--server.address", DASHBOARD_HOST, "--server.port", str(DASHBOARD_PORT),
                "--server.headless", "true",
            ],
            env={**os.environ, config.DASHBOARD_DB_ENV_VAR: args.db},
            start_new_session=True,
        )
        wait_until_ready(dashboard, "Streamlit", dashboard_ready, 30)

    if not stopping:
        simulation = subprocess.Popen([sys.executable, "main.py", *arguments], start_new_session=True)
        print(f"Dashboard: {DASHBOARD_URL} (Ctrl+C to stop)")
        while not stopping:
            for process, name in ((broker, "Mosquitto"), (dashboard, "Streamlit")):
                if process is not None and process.poll() is not None:
                    raise RuntimeError(f"{name} exited unexpectedly (status {process.returncode}).")
            result = simulation.poll()
            if result is not None:
                sys.exit(result if result >= 0 else 128 - result)
            time.sleep(0.2)
except (OSError, RuntimeError) as error:
    sys.exit(f"SmartTrafficIoT: {error}")
finally:
    # Keep MQTT available until main has finalized the run and published all-red.
    stop(simulation, signal.SIGINT)
    stop(dashboard, signal.SIGTERM)
    stop(broker, signal.SIGTERM)
PY
