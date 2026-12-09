"""Opt-in lifecycle acceptance for bounded and interrupted simulation runs."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import config
from database import Database
from test_bounded_runs import ROOT, TICKS, port_open, stop_broker, wait_until


# The parent sends a private stdin message. Only the child main thread receives
# KeyboardInterrupt, even on Windows without a shared console.
INTERRUPT_ENTRY_POINT = """
import _thread
import signal
import sys
import threading

import main

def interrupt_on_request():
    if sys.stdin.readline().strip() == "interrupt":
        _thread.interrupt_main()

signal.signal(signal.SIGINT, signal.default_int_handler)
threading.Thread(target=interrupt_on_request, daemon=True).start()
raise SystemExit(main.main(sys.argv[1:]))
"""


@unittest.skipUnless(
    os.environ.get("SMARTTRAFFIC_E2E") == "1", "set SMARTTRAFFIC_E2E=1 for live integration",
)
class ShutdownTest(unittest.TestCase):
    def test_bounded_completion_and_graceful_interruption(self):
        executable = (
            os.environ.get("MOSQUITTO")
            or shutil.which("mosquitto")
            or r"C:\Program Files\mosquitto\mosquitto.exe"
        )
        if not Path(executable).is_file():
            self.skipTest("Mosquitto executable unavailable; set MOSQUITTO")
        if port_open():
            self.skipTest(f"loopback port {config.MQTT_PORT} is occupied")

        broker = subprocess.Popen(
            [str(Path(executable).resolve()), "-c", str(ROOT / "mosquitto.conf")],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            def listening():
                self.assertIsNone(broker.poll(), "Test-owned Mosquitto exited during startup")
                return port_open()

            wait_until(listening, "test-owned broker")
            with tempfile.TemporaryDirectory() as folder:
                with self.subTest(shutdown="bounded"):
                    db_path = Path(folder) / "bounded.sqlite3"
                    result = subprocess.run(
                        [sys.executable, "-B", "main.py", *self.app_args(db_path), "--ticks", str(TICKS)],
                        cwd=ROOT, text=True, capture_output=True,
                        timeout=config.MQTT_STARTUP_TIMEOUT_S + TICKS * config.SIMULATION_INTERVAL_S + 10,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.check_finished_run(db_path, TICKS, result.stdout)
                with self.subTest(shutdown="interrupted"):
                    self.interrupt_running_app(Path(folder) / "interrupted.sqlite3")
            self.assertFalse(Path(folder).exists(), "Temporary database directory was not removed")
        finally:
            stop_broker(broker)
            self.assertIsNotNone(broker.poll(), "Test-owned broker is still running")
            wait_until(lambda: not port_open(), "test broker port release")

    def app_args(self, db_path):
        return ["--mode", "adaptive", "--db", str(db_path), "--wait-for-mqtt"]

    def interrupt_running_app(self, db_path):
        with subprocess.Popen(
            [sys.executable, "-B", "-c", INTERRUPT_ENTRY_POINT, *self.app_args(db_path)],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        ) as app:
            try:
                snapshot = None
                with closing(Database(str(db_path), read_only=True)) as reader:
                    def green_committed():
                        nonlocal snapshot
                        self.assertIsNone(app.poll(), "Application exited before the interrupt")
                        snapshot = reader.read_dashboard()
                        return (
                            snapshot is not None and snapshot["lights"] is not None
                            and snapshot["lights"]["phase"] == "green"
                        )

                    wait_until(green_committed, "an active green committed to SQLite")
                    self.assertIsNone(snapshot["run"]["ended_at"])
                    committed_ticks = snapshot["metrics"]["ticks"]
                    run_id = snapshot["run"]["run_id"]
                    stdout, stderr = app.communicate(input="interrupt\n", timeout=10)
                self.assertEqual(app.returncode, 0, stderr)
                self.check_finished_run(db_path, committed_ticks, stdout, run_id)
            finally:
                if app.poll() is None:
                    app.kill()
                    app.communicate(timeout=5)

    def check_finished_run(self, db_path, expected_ticks, stdout, expected_run_id=None):
        with closing(Database(str(db_path), read_only=True)) as reader:
            snapshot = reader.read_dashboard(history_ticks=expected_ticks)
        self.assertIsNotNone(snapshot)
        run = snapshot["run"]
        self.assertIn(f"Run ID: {run['run_id']}", stdout.splitlines())
        if expected_run_id is not None:
            self.assertEqual(run["run_id"], expected_run_id)
        self.assertEqual(run["mode"], "adaptive")
        self.assertIsNotNone(run["ended_at"])
        self.assertLessEqual(run["started_at"], snapshot["system"]["timestamp"])
        self.assertLessEqual(snapshot["system"]["timestamp"], run["ended_at"])
        self.assertEqual(snapshot["metrics"]["ticks"], expected_ticks)
        self.assertEqual(snapshot["system"]["tick"], expected_ticks - 1)

        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as connection:
            self.assertEqual(connection.execute("SELECT run_id FROM runs").fetchall(), [(run["run_id"],)])
            self.assertEqual(
                connection.execute("SELECT tick FROM ticks ORDER BY tick").fetchall(),
                [(tick,) for tick in range(expected_ticks)],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sensor_readings").fetchone()[0],
                expected_ticks * len(config.ROADS),
            )
