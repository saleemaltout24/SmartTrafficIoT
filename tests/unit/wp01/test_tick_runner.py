"""Contract checks for one logical tick using injected dependencies."""

import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, call

from config import (
    ALL_RED_S,
    COMMAND_MAX_AGE_TICKS,
    FIXED_GREEN_S,
    LIGHT_COMMAND_TOPIC,
    LIGHT_STATUS_TOPIC,
    ROADS,
    SENSOR_STALE_TICKS,
    SENSOR_TOPICS,
    SYSTEM_STATUS_TOPIC,
)
from contracts import validate_light_status, validate_mqtt_message
from controller import TrafficController
from main import _TickRunner


FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
TIME = datetime.fromisoformat("2026-12-03T15:00:00.123456+03:00")
TIMESTAMP = "2026-12-03T12:00:00.123Z"
OTHER_RUN = "11111111-1111-4111-8111-111111111111"


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


RUN_ID = fixture("sensor_reading")["run_id"]


def reading(road, tick, **changes):
    return dict(fixture("sensor_reading"), road=road, tick=tick, **changes)


def all_sensor_messages(tick):
    return [(SENSOR_TOPICS[road], reading(road, tick)) for road in ROADS]


def command_message(**changes):
    return LIGHT_COMMAND_TOPIC, dict(fixture("light_command"), **changes)


class TickRunnerTests(unittest.TestCase):
    def start_runner(self, mode="adaptive"):
        self.events = Mock()
        self.mqtt = self.events.mqtt
        self.mqtt.connection_epoch.return_value = 1
        self.mqtt.is_ready.return_value = True
        self.mqtt.drain.return_value = []
        self.mqtt.publish.return_value = True

        self.real_controller = TrafficController(mode)
        self.controller = Mock(wraps=self.real_controller)
        self.events.attach_mock(self.controller, "controller")
        self.lights = self.events.lights
        self.lights.snapshot.side_effect = self.light_snapshot
        self.lights.apply.return_value = False

        self.simulation = self.events.simulation
        self.result = {
            "roads": {road: {"arrivals": 1, "departures": 0, "queue_length": 100} for road in ROADS},
            "departures": [],
        }
        self.simulation.step.return_value = self.result
        self.events.build_readings.side_effect = self.sensor_snapshot
        self.events.now.return_value = TIME
        self.runner = _TickRunner(
            run_id=RUN_ID, mode=mode, mqtt=self.mqtt, controller=self.controller,
            lights=self.lights, simulation=self.simulation,
            build_readings=self.events.build_readings, database=self.events.database,
            now=self.events.now,
        )

    @staticmethod
    def light_snapshot(*, tick, timestamp):
        return dict(
            fixture("light_status"), tick=tick, timestamp=timestamp,
            phase="all_red", phase_started_tick=0, active_group=None,
            next_group="ns", ready_since_tick=ALL_RED_S if tick >= ALL_RED_S else None,
            green_s=None, lights=dict.fromkeys(ROADS, "red"),
        )

    @staticmethod
    def sensor_snapshot(run_id, tick, timestamp, result):
        return [
            reading(road, tick, run_id=run_id, timestamp=timestamp, **result["roads"][road])
            for road in ROADS
        ]

    def advance_to(self, tick):
        for _ in range(tick):
            self.runner.step()
        self.events.reset_mock()

    def stored_bundle(self):
        self.events.database.write_tick.assert_called_once()
        return self.events.database.write_tick.call_args.args

    def test_event_order_uses_inbox_commands_and_applied_state_then_writes_once(self):
        self.start_runner()
        self.advance_to(3)
        incoming = command_message()[1]
        sensors = all_sensor_messages(2)
        # A command can arrive before this tick's sensor messages.
        self.mqtt.drain.return_value = [(LIGHT_COMMAND_TOPIC, incoming), *sensors]
        applied = dict(fixture("light_status"), timestamp=TIMESTAMP)
        self.lights.apply.return_value = True
        self.lights.snapshot.side_effect = None
        self.lights.snapshot.return_value = applied
        self.result["roads"]["north"]["departures"] = 1
        self.result["departures"].append(
            {"road": "north", "vehicle_id": 1, "arrival_tick": 1, "departure_tick": 3}
        )

        self.runner.step()

        system, stored_lights, samples, departures = self.stored_bundle()
        self.assertEqual(
            self.events.mock_calls,
            [
                call.mqtt.connection_epoch(), call.mqtt.is_ready(), call.mqtt.drain(),
                call.mqtt.is_ready(), call.mqtt.connection_epoch(),
                *(call.controller.ingest(sample) for _, sample in sensors),
                call.lights.advance(tick=3, enabled=True),
                call.lights.apply(incoming, tick=3),
                call.now(),
                call.lights.snapshot(tick=3, timestamp=TIMESTAMP),
                call.controller.decide(applied, tick=3),
                call.simulation.step(3, applied["lights"]),
                call.build_readings(RUN_ID, 3, TIMESTAMP, self.result),
                *(call.mqtt.publish(SENSOR_TOPICS[sample["road"]], sample) for sample in samples),
                call.mqtt.publish(LIGHT_STATUS_TOPIC, applied),
                call.mqtt.publish(SYSTEM_STATUS_TOPIC, system),
                call.database.write_tick(system, applied, samples, self.result["departures"]),
            ],
        )
        self.assertIs(stored_lights, applied)
        self.assertIs(departures, self.result["departures"])
        self.assertEqual(system["state"], "running")
        self.assertIsNone(system["reason"])
        self.assertEqual([sample["road"] for sample in samples], list(ROADS))
        for record in (system, stored_lights, *samples):
            self.assertEqual((record["run_id"], record["tick"], record["timestamp"]), (RUN_ID, 3, TIMESTAMP))
        for topic, payload in (event.args for event in self.mqtt.publish.call_args_list):
            self.assertTrue(validate_mqtt_message(topic, payload))

    def test_invalid_wrong_run_future_stale_and_duplicate_sensors_are_filtered(self):
        self.start_runner()
        tick = SENSOR_STALE_TICKS + 2
        self.advance_to(tick)
        valid = reading("north", tick - SENSOR_STALE_TICKS)
        self.mqtt.drain.return_value = [
            (SENSOR_TOPICS["north"], reading("north", 0)),
            (SENSOR_TOPICS["north"], reading("north", tick + 1)),
            (SENSOR_TOPICS["south"], reading("north", tick)),
            (SENSOR_TOPICS["east"], reading("east", tick, run_id=OTHER_RUN)),
            (SENSOR_TOPICS["east"], reading("east", tick, queue_length=-1)),
            (SENSOR_TOPICS["north"], valid),
            (SENSOR_TOPICS["north"], dict(valid, queue_length=1)),
            (LIGHT_STATUS_TOPIC, fixture("light_status")),
            ("unknown/topic", reading("west", tick)),
            command_message(tick=tick - 1),
        ]

        self.runner.step()

        self.controller.ingest.assert_called_once_with(valid)
        self.controller.decide.assert_called_once_with(self.light_snapshot(tick=tick, timestamp=TIMESTAMP), tick=tick)
        self.lights.apply.assert_not_called()
        self.lights.advance.assert_called_once_with(tick=tick, enabled=True)
        system, _, _, _ = self.stored_bundle()
        self.assertEqual((system["state"], system["reason"]), ("degraded", "sensor_stale"))

    def test_older_sensor_cannot_replace_latest_and_local_readings_do_not_refresh_health(self):
        self.start_runner()
        self.mqtt.drain.return_value = all_sensor_messages(1)
        self.runner.step()  # Future samples at tick 0 are not ingested.
        self.runner.step()
        self.events.reset_mock()
        self.mqtt.drain.return_value = all_sensor_messages(0)
        self.runner.step()
        self.controller.ingest.assert_not_called()
        self.assertEqual(self.stored_bundle()[0]["state"], "running")

        self.mqtt.drain.return_value = []
        for _ in range(SENSOR_STALE_TICKS):
            self.events.reset_mock()
            self.runner.step()
        self.controller.ingest.assert_not_called()
        self.assertEqual(self.stored_bundle()[0]["reason"], "sensor_stale")

    def test_fixed_routes_eligible_commands_in_receive_order_while_stale(self):
        self.start_runner("fixed")
        self.advance_to(5)
        valid = command_message(tick=5 - COMMAND_MAX_AGE_TICKS, green_s=FIXED_GREEN_S)
        second = command_message(tick=4, green_s=FIXED_GREEN_S, group="ew")
        self.mqtt.drain.return_value = [
            command_message(tick=2, green_s=FIXED_GREEN_S),
            command_message(tick=6, green_s=FIXED_GREEN_S),
            command_message(tick=4, green_s=FIXED_GREEN_S, run_id=OTHER_RUN),
            command_message(tick=4, green_s=True),
            command_message(tick=4, green_s=12),
            ("wrong/topic", valid[1]), valid, second,
        ]

        self.runner.step()

        # The actuator gets schema-valid candidates and owns their live group/token checks.
        self.assertEqual(self.lights.apply.call_args_list, [
            call(valid[1], tick=5), call(second[1], tick=5),
        ])
        self.assertEqual(self.stored_bundle()[0]["reason"], "sensor_stale")
        self.controller.decide.assert_called_once()
        self.assertEqual(self.mqtt.publish.call_args_list[0].args[0], LIGHT_COMMAND_TOPIC)
        self.assertEqual(self.mqtt.publish.call_args_list[0].args[1]["green_s"], FIXED_GREEN_S)

    def test_false_publish_results_are_ignored_and_command_is_retried_only_via_mqtt(self):
        self.start_runner()
        self.advance_to(2)
        self.mqtt.drain.return_value = all_sensor_messages(1)
        self.mqtt.publish.return_value = False
        self.runner.step()
        first = self.mqtt.publish.call_args_list[0].args
        self.assertEqual(first[0], LIGHT_COMMAND_TOPIC)
        self.assertEqual(first[1]["green_s"], 14)
        self.assertEqual(self.mqtt.publish.call_count, 7)
        self.assertLess(
            self.events.mock_calls.index(call.mqtt.publish(*first)),
            self.events.mock_calls.index(call.simulation.step(2, dict.fromkeys(ROADS, "red"))),
        )
        self.lights.apply.assert_not_called()
        self.stored_bundle()

        self.events.reset_mock()
        self.mqtt.drain.return_value = []
        self.runner.step()
        self.assertEqual(self.mqtt.publish.call_args_list[0].args, first)
        self.mqtt.drain.assert_called_once()
        self.controller.decide.assert_called_once()
        self.lights.apply.assert_not_called()
        self.stored_bundle()

        self.events.reset_mock()
        self.mqtt.drain.return_value = [first]
        self.runner.step()
        self.lights.apply.assert_called_once_with(first[1], tick=4)
        self.stored_bundle()

    def test_closed_or_changed_window_clears_pending_immediately_during_staleness(self):
        for new_token in (None, 4):
            with self.subTest(new_token=new_token):
                self.start_runner()
                self.advance_to(3)
                self.mqtt.drain.return_value = all_sensor_messages(0)
                self.runner.step()
                issued = self.mqtt.publish.call_args_list[0].args
                self.assertEqual(issued[0], LIGHT_COMMAND_TOPIC)
                self.assertIsNotNone(self.real_controller._pending)

                self.events.reset_mock()
                status = self.light_snapshot(tick=4, timestamp=TIMESTAMP)
                status["ready_since_tick"] = new_token
                status["phase_started_tick"] = 2
                self.lights.snapshot.side_effect = None
                self.lights.snapshot.return_value = status
                self.mqtt.drain.return_value = [issued]
                self.runner.step()

                self.controller.decide.assert_called_once_with(status, tick=4)
                self.assertIsNone(self.real_controller._pending)
                self.lights.apply.assert_not_called()
                self.assertNotIn(LIGHT_COMMAND_TOPIC, [
                    event.args[0] for event in self.mqtt.publish.call_args_list
                ])
                self.assertEqual(self.stored_bundle()[0]["reason"], "sensor_stale")

    def test_readiness_loss_and_epoch_changes_discard_inbox_and_clear_freshness(self):
        for ready_samples, epoch_samples in (
            ([False, True], [1, 1]),
            ([True, False], [1, 1]),
            ([True, True], [1, 2]),
            ([True, True], [2, 2]),
        ):
            with self.subTest(readiness=ready_samples, epochs=epoch_samples):
                self.start_runner()
                self.mqtt.drain.return_value = all_sensor_messages(0)
                self.advance_to(1)
                self.mqtt.is_ready.side_effect = iter(ready_samples)
                self.mqtt.connection_epoch.side_effect = iter(epoch_samples)
                self.mqtt.drain.return_value = all_sensor_messages(1)
                self.runner.step()

                self.mqtt.drain.assert_called_once()
                self.controller.reset.assert_called_once()
                self.controller.ingest.assert_not_called()
                self.controller.decide.assert_not_called()
                self.lights.advance.assert_called_once_with(tick=1, enabled=False)
                self.lights.apply.assert_not_called()
                self.mqtt.publish.assert_not_called()
                system, applied, _, _ = self.stored_bundle()
                self.assertEqual(
                    (system["mqtt_ready"], system["reason"], applied["phase"]),
                    (False, "mqtt_unavailable", "all_red"),
                )

                self.events.reset_mock()
                self.mqtt.is_ready.side_effect = None
                self.mqtt.connection_epoch.side_effect = None
                self.mqtt.connection_epoch.return_value = epoch_samples[-1]
                self.mqtt.drain.return_value = []
                self.runner.step()
                self.lights.advance.assert_called_once_with(tick=2, enabled=True)
                self.assertEqual(self.stored_bundle()[0]["reason"], "sensor_stale")

    def test_ready_at_tick_zero_establishes_epoch_and_persists_local_readings(self):
        self.start_runner()
        self.runner.step()
        self.controller.reset.assert_not_called()
        self.controller.ingest.assert_not_called()
        self.controller.decide.assert_called_once_with(self.light_snapshot(tick=0, timestamp=TIMESTAMP), tick=0)
        self.lights.advance.assert_called_once_with(tick=0, enabled=True)
        system, lights, readings, _ = self.stored_bundle()
        self.assertTrue(validate_light_status(lights))
        self.assertEqual((system["tick"], system["mqtt_ready"], system["reason"]), (0, True, "sensor_stale"))
        self.assertEqual(len(readings), 4)

    def test_failed_write_raises_runtime_error_without_replaying_tick(self):
        self.start_runner()
        self.events.database.write_tick.side_effect = sqlite3.OperationalError("disk full")
        with self.assertRaisesRegex(RuntimeError, "Failed to persist simulation tick 0") as raised:
            self.runner.step()
        self.assertIsInstance(raised.exception.__cause__, sqlite3.OperationalError)
        self.events.database.write_tick.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "Cannot continue"):
            self.runner.step()
        self.events.database.write_tick.assert_called_once()
        self.mqtt.drain.assert_called_once()
        self.simulation.step.assert_called_once()
