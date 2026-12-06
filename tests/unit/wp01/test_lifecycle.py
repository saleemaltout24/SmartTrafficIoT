"""CLI and lifecycle checks with a fake clock and injected components."""

import io
import sqlite3
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call, patch
from uuid import UUID

from config import (
    ALL_RED_S,
    DEFAULT_ARRIVAL_PROBABILITIES,
    DEFAULT_DB_PATH,
    DEFAULT_SEED,
    LIGHT_COMMAND_TOPIC,
    LIGHT_STATUS_TOPIC,
    MQTT_HOST,
    MQTT_PORT,
    MQTT_STARTUP_TIMEOUT_S,
    ROADS,
    SCHEMA_VERSION,
    SENSOR_TOPICS,
    SYSTEM_STATUS_TOPIC,
)
from contracts import validate_light_status, validate_system_status
from controller import TrafficController
from main import _Components, main


class FakeClock:
    def __init__(self):
        self.seconds = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.seconds

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.seconds += seconds

    def now(self):
        return datetime(2026, 12, 3, tzinfo=timezone.utc) + timedelta(seconds=self.seconds)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.events = Mock()
        self.db = self.events.db
        self.mqtt = self.events.mqtt
        self.lights = self.events.lights
        self.simulation = self.events.simulation
        self.factories = self.events.factories
        self.factories.database.return_value = self.db
        self.factories.mqtt.return_value = self.mqtt
        self.factories.lights.return_value = self.lights
        self.factories.simulation.return_value = self.simulation
        self.factories.controller.side_effect = TrafficController
        self.factories.build_readings.side_effect = self.readings

        self.mqtt.is_ready.return_value = True
        self.mqtt.connection_epoch.return_value = 1
        self.mqtt.drain.return_value = []
        self.mqtt.publish.return_value = True
        self.lights.advance.side_effect = self.advance_lights
        self.lights.snapshot.side_effect = self.snapshot
        self.light_tick = -1
        self.clearance_tick = None
        self.result = {
            "roads": dict.fromkeys(ROADS, {"arrivals": 0, "departures": 0, "queue_length": 0}),
            "departures": [],
        }
        self.tick_starts = []
        self.simulation.step.side_effect = self.simulation_step

        self.components = _Components(
            self.factories.database, self.factories.controller, self.factories.lights,
            self.factories.simulation, self.factories.build_readings, self.factories.mqtt,
        )
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self._use_context(redirect_stdout(self.stdout))
        self._use_context(redirect_stderr(self.stderr))
        self.load = self._use_context(patch("main._load_components", return_value=self.components))
        self._use_context(patch("main.monotonic", self.clock.monotonic))
        self._use_context(patch("main.sleep", self.clock.sleep))
        self._use_context(patch("main._utc_now", self.clock.now))

    def _use_context(self, context):
        # TestCase.enterContext was introduced after Python 3.10.
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

    def simulation_step(self, tick, lights):
        self.tick_starts.append(self.clock.seconds)
        return self.result

    def advance_lights(self, *, tick, enabled):
        self.assertEqual(tick, self.light_tick + 1)
        self.light_tick = tick
        if not enabled:
            self.clearance_tick = None
        elif self.clearance_tick is None:
            self.clearance_tick = tick

    def snapshot(self, *, tick, timestamp):
        self.assertEqual(tick, self.light_tick)
        start = self.clearance_tick
        token = start + ALL_RED_S if start is not None and tick - start >= ALL_RED_S else None
        return {
            "version": SCHEMA_VERSION, "run_id": self.factories.lights.call_args.args[0],
            "tick": tick, "timestamp": timestamp, "phase": "all_red",
            "phase_started_tick": tick if start is None else start, "active_group": None,
            "next_group": "ns", "ready_since_tick": token, "green_s": None,
            "lights": dict.fromkeys(ROADS, "red"),
        }

    @staticmethod
    def readings(run_id, tick, timestamp, result):
        return [
            {**sample, "version": SCHEMA_VERSION, "run_id": run_id, "tick": tick,
             "timestamp": timestamp, "road": road}
            for road, sample in result["roads"].items()
        ]

    def assert_final_messages(self, tick, reason, *, ready=True):
        light_call, heartbeat_call = self.mqtt.publish.call_args_list[-2:]
        topic, lights = light_call.args
        self.assertEqual(topic, LIGHT_STATUS_TOPIC)
        self.assertTrue(validate_light_status(lights))
        self.assertEqual((lights["tick"], lights["phase"]), (tick, "all_red"))
        self.assertEqual(set(lights["lights"].values()), {"red"})
        topic, status = heartbeat_call.args
        self.assertEqual(topic, SYSTEM_STATUS_TOPIC)
        self.assertTrue(validate_system_status(status))
        self.assertEqual((status["tick"], status["state"], status["reason"]), (tick, "stopped", reason))
        self.assertEqual(status["mqtt_ready"], ready)
        self.assertEqual(status["timestamp"], lights["timestamp"])
        self.assertEqual(status["run_id"], lights["run_id"])
        self.db.finish_run.assert_called_once_with(status["run_id"], status["timestamp"])

    def test_invalid_arguments_and_help_do_not_construct_dependencies(self):
        for args in (
            ["--mode", "wrong"], ["--ticks", "0"], ["--ticks", "1.5"], ["--ticks", "-1"],
            ["--seed", "no"], ["--seed", str(2**63)], ["--seed", str(-(2**63) - 1)],
            ["--db", ""], ["--arrivals", "0", "1", "0"],
            ["--arrivals", "nan", "1", "0", "0"], ["--arrivals", "0", "inf", "0", "0"],
            ["--arrivals", "0", "1", "-0.1", "0"], ["--arrivals", "0", "1", "1.1", "0"],
            ["--unknown"],
        ):
            with self.subTest(args=args):
                self.assertEqual(main(args), 2)
        self.assertEqual(main(["--help"]), 0)
        self.load.assert_not_called()

    def test_bounded_run_sets_metadata_subscribes_and_shuts_down_in_order(self):
        self.assertEqual(main([
            "--mode", "fixed", "--seed", "-25", "--db", "test-path",
            "--ticks", "3", "--arrivals", "0", "1", "0.2", "0.8",
        ]), 0)

        run = self.db.start_run.call_args.args[0]
        run_id = run["run_id"]
        self.assertEqual(str(UUID(run_id)), run_id)
        self.assertIn(run_id, self.stdout.getvalue())
        self.assertEqual(run, {
            "run_id": run_id, "mode": "fixed", "seed": -25,
            "arrival_probabilities": dict(zip(ROADS, (0, 1, 0.2, 0.8))),
            "started_at": "2026-12-03T00:00:00.000Z", "ended_at": None,
        })
        self.assertEqual(self.events.mock_calls[:9], [
            call.factories.database("test-path"), call.db.initialize(), call.db.start_run(run),
            call.factories.simulation(-25, run["arrival_probabilities"]),
            call.factories.lights(run_id), call.factories.controller("fixed"),
            call.factories.mqtt(MQTT_HOST, MQTT_PORT, f"smarttraffic-{run_id}"),
            call.mqtt.start((*SENSOR_TOPICS.values(), LIGHT_COMMAND_TOPIC)),
            call.mqtt.connection_epoch(),
        ])
        self.assertEqual(self.tick_starts, [0, 1, 2])
        self.assertEqual(self.clock.sleeps, [1, 1])
        self.assertEqual([event.args[0]["tick"] for event in self.db.write_tick.call_args_list], [0, 1, 2])
        self.assert_final_messages(3, "completed")
        finish = self.db.finish_run.call_args
        self.assertEqual(self.events.mock_calls[-3:], [
            call.db.finish_run(*finish.args), call.mqtt.stop(), call.db.close(),
        ])
        self.lights.advance.assert_called_with(tick=3, enabled=False)

    def test_slow_tick_does_not_cause_catch_up_burst(self):
        def slow_first_step(tick, lights):
            result = self.simulation_step(tick, lights)
            if tick == 0:
                self.clock.seconds += 2.5
            return result

        self.simulation.step.side_effect = slow_first_step
        self.assertEqual(main(["--ticks", "4"]), 0)
        self.assertEqual(self.tick_starts, [0, 2.5, 3.5, 4.5])
        self.assertEqual(self.clock.sleeps, [1, 1])

    def test_runs_get_distinct_ids_and_default_settings(self):
        self.assertEqual(main(["--ticks", "1"]), 0)
        first = self.db.start_run.call_args.args[0]
        self.light_tick = -1
        self.assertEqual(main(["--ticks", "1"]), 0)
        second = self.db.start_run.call_args.args[0]
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.factories.database.assert_called_with(DEFAULT_DB_PATH)
        self.assertEqual(first["mode"], "adaptive")
        self.assertEqual(first["seed"], DEFAULT_SEED)
        self.assertEqual(first["arrival_probabilities"], DEFAULT_ARRIVAL_PROBABILITIES)

    def test_benchmark_wait_has_no_simulation_activity_before_mqtt_ready(self):
        def readiness():
            if self.clock.seconds < 0.25:
                self.lights.advance.assert_not_called()
                self.simulation.step.assert_not_called()
                self.mqtt.publish.assert_not_called()
                self.db.write_tick.assert_not_called()
                return False
            return True

        self.mqtt.is_ready.side_effect = readiness
        self.assertEqual(main(["--ticks", "1", "--wait-for-mqtt"]), 0)
        self.assertGreaterEqual(self.tick_starts[0], 0.25)
        self.db.write_tick.assert_called_once()
        system = self.db.write_tick.call_args.args[0]
        self.assertEqual((system["tick"], system["mqtt_ready"], system["reason"]), (0, True, "sensor_stale"))
        self.assert_final_messages(1, "completed")

    def test_benchmark_timeout_finishes_run_without_measured_ticks(self):
        self.mqtt.is_ready.return_value = False
        self.mqtt.publish.return_value = False
        self.assertEqual(main(["--ticks", "1", "--wait-for-mqtt"]), 1)
        self.assertAlmostEqual(self.clock.seconds, MQTT_STARTUP_TIMEOUT_S)
        self.simulation.step.assert_not_called()
        self.db.write_tick.assert_not_called()
        self.mqtt.drain.assert_not_called()
        self.lights.advance.assert_called_once_with(tick=0, enabled=False)
        self.assert_final_messages(0, "error", ready=False)
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()

    def test_ordinary_startup_and_reconnect_use_the_actuators_clearance(self):
        # First connection and reconnection are fenced on the ticks that observe their epochs.
        self.mqtt.is_ready.side_effect = lambda: self.clock.seconds >= 1 and self.clock.seconds != 4
        self.mqtt.connection_epoch.side_effect = lambda: 0 if self.clock.seconds < 1 else (
            1 if self.clock.seconds < 5 else 2
        )
        self.assertEqual(main(["--mode", "fixed", "--ticks", "9"]), 0)
        enabled = [event.kwargs["enabled"] for event in self.lights.advance.call_args_list]
        self.assertEqual(enabled, [False, False, True, True, False, False, True, True, True, False])
        commands = [
            payload for topic, payload in (event.args for event in self.mqtt.publish.call_args_list)
            if topic == LIGHT_COMMAND_TOPIC
        ]
        self.assertEqual([(item["tick"], item["ready_since_tick"]) for item in commands], [(8, 8)])
        self.assertEqual(self.db.write_tick.call_count, 9)
        self.assert_final_messages(9, "completed")

    def test_ctrl_c_after_first_tick_returns_success_and_finishes(self):
        self._use_context(patch("main.sleep", side_effect=KeyboardInterrupt))
        self.assertEqual(main([]), 0)
        self.db.write_tick.assert_called_once()
        self.assert_final_messages(1, "interrupted")
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()

    def test_ctrl_c_during_benchmark_wait_finishes_without_a_tick(self):
        self.mqtt.is_ready.return_value = False
        self._use_context(patch("main.sleep", side_effect=KeyboardInterrupt))
        self.assertEqual(main(["--wait-for-mqtt"]), 0)
        self.db.write_tick.assert_not_called()
        self.simulation.step.assert_not_called()
        self.assert_final_messages(0, "interrupted", ready=False)
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()

    def test_db_write_failure_uses_next_actuator_tick_for_shutdown(self):
        self.db.write_tick.side_effect = sqlite3.OperationalError("disk full")
        self.assertEqual(main(["--ticks", "3"]), 1)
        self.db.write_tick.assert_called_once()
        self.simulation.step.assert_called_once()
        self.assert_final_messages(1, "error")
        self.assertIn("Failed to persist simulation tick 0", self.stderr.getvalue())
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()

    def test_initialize_failure_closes_db_without_finishing_unstarted_run(self):
        self.db.initialize.side_effect = sqlite3.OperationalError("invalid database")
        self.assertEqual(main(["--ticks", "1"]), 1)
        self.db.close.assert_called_once()
        self.db.start_run.assert_not_called()
        self.db.finish_run.assert_not_called()
        self.factories.mqtt.assert_not_called()

    def test_failure_creating_mqtt_still_disables_lights_and_finishes_run(self):
        self.factories.mqtt.side_effect = RuntimeError("could not create client")
        self.assertEqual(main(["--ticks", "1"]), 1)
        self.lights.advance.assert_called_once_with(tick=0, enabled=False)
        self.db.finish_run.assert_called_once()
        self.mqtt.stop.assert_not_called()
        self.db.close.assert_called_once()

    def test_partial_mqtt_start_is_stopped_and_database_is_finished(self):
        self.mqtt.start.side_effect = RuntimeError("network loop failed")
        self.assertEqual(main(["--ticks", "1"]), 1)
        self.assert_final_messages(0, "error")
        self.lights.advance.assert_called_once_with(tick=0, enabled=False)
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()
        self.db.write_tick.assert_not_called()

    def test_shutdown_readiness_failure_still_attempts_heartbeat(self):
        self.mqtt.is_ready.side_effect = [True, True, RuntimeError("readiness failed")]
        self.assertEqual(main(["--ticks", "1"]), 1)
        self.assert_final_messages(1, "error", ready=False)
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()

    def test_cleanup_errors_do_not_skip_heartbeat_stop_or_close(self):
        def publish(topic, payload):
            if topic == LIGHT_STATUS_TOPIC and payload["tick"] == 1:
                raise RuntimeError("publish failed")
            return True

        self.mqtt.publish.side_effect = publish
        self.db.finish_run.side_effect = sqlite3.OperationalError("finish failed")
        self.mqtt.stop.side_effect = RuntimeError("stop failed")
        self.db.close.side_effect = sqlite3.OperationalError("close failed")
        self.assertEqual(main(["--ticks", "1"]), 1)
        self.assert_final_messages(1, "error")
        self.mqtt.stop.assert_called_once()
        self.db.close.assert_called_once()
        messages = self.stderr.getvalue()
        for label in ("light publication", "run finalization", "MQTT stop", "database close"):
            self.assertIn(f"Shutdown {label} failed", messages)
