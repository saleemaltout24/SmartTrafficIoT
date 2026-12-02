"""Broker-free tests for the shared foundation."""

import json
import re
import unittest
from pathlib import Path
from typing import get_args, is_typeddict

import config
import contracts

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures")
SCHEMAS = {
    "sensor_reading": (contracts.SensorReading, contracts.validate_sensor_reading),
    "light_command": (contracts.LightCommand, contracts.validate_light_command),
    "light_status": (contracts.LightStatus, contracts.validate_light_status),
    "system_status": (contracts.SystemStatus, contracts.validate_system_status),
}


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class ConfigurationTests(unittest.TestCase):
    def test_intersection_and_topics(self):
        self.assertEqual(config.ROADS, ("north", "south", "east", "west"))
        self.assertEqual(config.GROUPS, {"ns": ("north", "south"), "ew": ("east", "west")})
        self.assertEqual(config.LIGHT_STATES, ("red", "yellow", "green"))
        self.assertEqual(config.SENSOR_TOPICS, {road: f"traffic/sensors/{road}" for road in config.ROADS})
        self.assertEqual(config.LIGHT_COMMAND_TOPIC, "traffic/lights/command")
        self.assertEqual(config.LIGHT_STATUS_TOPIC, "traffic/lights/status")
        self.assertEqual(config.SYSTEM_STATUS_TOPIC, "traffic/system/status")
        self.assertEqual(config.DEFAULT_ARRIVAL_PROBABILITIES, dict.fromkeys(config.ROADS, 0.30))

    def test_timing_and_broker_defaults(self):
        self.assertEqual((config.SIMULATION_INTERVAL_S, config.SENSOR_INTERVAL_S,
                          config.DASHBOARD_REFRESH_S), (1, 1, 1))
        self.assertEqual((config.MIN_GREEN_S, config.MAX_GREEN_S, config.FIXED_GREEN_S,
                          config.YELLOW_S, config.ALL_RED_S), (10, 40, 30, 3, 2))
        self.assertEqual((config.SENSOR_STALE_TICKS, config.COMMAND_MAX_AGE_TICKS), (3, 2))
        self.assertEqual((config.MQTT_HOST, config.MQTT_PORT, config.MQTT_PROTOCOL,
                          config.MQTT_QOS), ("localhost", 1883, "3.1.1", 0))
        self.assertIs(config.MQTT_CLEAN_SESSION, True)
        self.assertIs(config.MQTT_RETAIN, False)
        self.assertEqual(config.SCHEMA_VERSION, 1)


class SharedTypeTests(unittest.TestCase):
    def test_literals_match_config(self):
        self.assertEqual(get_args(contracts.Road), config.ROADS)
        self.assertEqual(get_args(contracts.Group), tuple(config.GROUPS))
        self.assertEqual(get_args(contracts.Color), config.LIGHT_STATES)

    def test_non_message_shapes(self):
        shapes = {
            contracts.Lights: config.ROADS,
            contracts.RoadSample: ("arrivals", "departures", "queue_length"),
            contracts.Departure: ("road", "vehicle_id", "arrival_tick", "departure_tick"),
            contracts.TickResult: ("roads", "departures"),
            contracts.RunInfo: ("run_id", "mode", "seed", "arrival_probabilities",
                                "started_at", "ended_at"),
            contracts.Metrics: ("ticks", "arrived", "departed", "remaining", "mean_wait_s",
                                "max_wait_s", "throughput_vehicles_per_min", "mean_total_queue"),
            contracts.DashboardSnapshot: ("run", "system", "lights", "readings", "history", "metrics"),
        }
        for model, fields in shapes.items():
            with self.subTest(model=model.__name__):
                self.assertTrue(is_typeddict(model))
                self.assertEqual(model.__required_keys__, set(fields))
                self.assertFalse(model.__optional_keys__)


class MessageValidationTests(unittest.TestCase):
    def test_fixtures_match_documented_examples_and_types(self):
        examples = re.findall(r"```json\n(.*?)\n```", (ROOT / "CONTRACT.md").read_text(), re.S)
        self.assertEqual(len(examples), len(SCHEMAS))
        for (name, (model, validator)), example in zip(SCHEMAS.items(), examples):
            with self.subTest(name=name):
                payload = fixture(name)
                self.assertEqual(payload, json.loads(example))
                self.assertEqual(payload.keys(), model.__required_keys__)
                self.assertTrue(validator(payload))
                self.assertEqual(payload, fixture(name))

    def test_missing_unexpected_and_non_object_payloads(self):
        for name, (_, validator) in SCHEMAS.items():
            original = fixture(name)
            for field in original:
                with self.subTest(name=name, missing=field):
                    payload = original.copy()
                    del payload[field]
                    self.assertFalse(validator(payload))
            for bad in (None, [], "{}", dict(original, unexpected=1)):
                with self.subTest(name=name, bad=bad):
                    self.assertFalse(validator(bad))

    def test_common_wrong_types_and_values(self):
        for name, (_, validator) in SCHEMAS.items():
            payload = fixture(name)
            for field, values in {
                "version": (True, 1.0, "1", 2),
                "tick": (False, 1.5, "3", -1, config.MAX_WIRE_INTEGER + 1),
                "run_id": ([], 1, "invalid", payload["run_id"].upper()),
                "timestamp": (None, "2026-02-30T12:00:00.000Z",
                              "2026-12-03T12:00:00.00Z", "2026-12-03T12:00:00.000+00:00"),
            }.items():
                if field in payload:
                    for value in values:
                        with self.subTest(name=name, field=field, value=value):
                            self.assertFalse(validator(dict(payload, **{field: value})))

    def test_all_topics_and_unknown_topic(self):
        for road, topic in config.SENSOR_TOPICS.items():
            payload = dict(fixture("sensor_reading"), road=road)
            self.assertTrue(contracts.validate_mqtt_message(topic, payload))
        for name, topic in (
            ("light_command", config.LIGHT_COMMAND_TOPIC),
            ("light_status", config.LIGHT_STATUS_TOPIC),
            ("system_status", config.SYSTEM_STATUS_TOPIC),
        ):
            self.assertTrue(contracts.validate_mqtt_message(topic, fixture(name)))
            self.assertFalse(contracts.validate_mqtt_message(topic, fixture("sensor_reading")))
        self.assertFalse(contracts.validate_mqtt_message(config.SENSOR_TOPICS["south"], fixture("sensor_reading")))
        self.assertFalse(contracts.validate_mqtt_message("traffic/sensors/up", fixture("sensor_reading")))

    def test_sensor_bounds(self):
        payload = fixture("sensor_reading")
        for changes in ({"road": []}, {"road": "up"}, {"arrivals": 2}, {"departures": -1},
                        {"departures": True}, {"queue_length": -1}, {"queue_length": 0.0}):
            with self.subTest(changes=changes):
                self.assertFalse(contracts.validate_sensor_reading(dict(payload, **changes)))
        self.assertTrue(contracts.validate_sensor_reading(dict(payload, queue_length=config.MAX_WIRE_INTEGER)))

    def test_command_bounds(self):
        payload = fixture("light_command")
        for changes in ({"ready_since_tick": 3}, {"ready_since_tick": False},
                        {"group": {}}, {"group": "north"}, {"green_s": 9},
                        {"green_s": 41}, {"green_s": "30"}):
            with self.subTest(changes=changes):
                self.assertFalse(contracts.validate_light_command(dict(payload, **changes)))
        for duration in (config.MIN_GREEN_S, config.MAX_GREEN_S):
            self.assertTrue(contracts.validate_light_command(dict(payload, green_s=duration)))

    def test_light_maps_and_green_invariants(self):
        payload = fixture("light_status")
        for changes in (
            {"lights": dict(payload["lights"], east="green")},
            {"lights": dict(payload["lights"], south="red")},
            {"lights": dict(payload["lights"], north="yellow")},
            {"lights": dict(payload["lights"], north=[])},
            {"lights": dict(payload["lights"], other="red")},
            {"lights": {"north": "green"}},
            {"lights": []},
            {"active_group": []},
            {"phase": ["green"]},
            {"next_group": "ns"},
            {"ready_since_tick": 3},
            {"phase_started_tick": 4},
            {"tick": 15},
            {"green_s": None},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(contracts.validate_light_status(dict(payload, **changes)))
        self.assertTrue(contracts.validate_light_status(dict(payload, tick=14)))

    def test_yellow_and_all_red_invariants(self):
        payload = fixture("light_status")
        yellow = dict(payload, tick=17, phase_started_tick=15, phase="yellow",
                      lights=dict(payload["lights"], north="yellow", south="yellow"))
        self.assertTrue(contracts.validate_light_status(yellow))
        self.assertFalse(contracts.validate_light_status(dict(yellow, tick=18)))
        red = dict(payload, tick=20, phase_started_tick=18, phase="all_red",
                   active_group=None, green_s=None, ready_since_tick=20,
                   lights=dict.fromkeys(config.ROADS, "red"))
        self.assertTrue(contracts.validate_light_status(red))
        self.assertTrue(contracts.validate_light_status(dict(red, ready_since_tick=None)))
        for changes in ({"ready_since_tick": 19}, {"ready_since_tick": 21},
                        {"active_group": "ns"}, {"green_s": 12},
                        {"lights": dict(red["lights"], west="yellow")}):
            with self.subTest(changes=changes):
                self.assertFalse(contracts.validate_light_status(dict(red, **changes)))

    def test_system_health_combinations(self):
        payload = fixture("system_status")
        conditions = (
            ("running", True, None), ("degraded", True, "sensor_stale"),
            ("degraded", False, "mqtt_unavailable"), ("stopped", True, "completed"),
            ("stopped", False, "interrupted"), ("stopped", False, "error"),
        )
        for mode in ("fixed", "adaptive"):
            for state, ready, reason in conditions:
                with self.subTest(mode=mode, state=state, ready=ready, reason=reason):
                    self.assertTrue(contracts.validate_system_status(
                        dict(payload, mode=mode, state=state, mqtt_ready=ready, reason=reason)
                    ))
        for changes in (
            {"mode": "manual"}, {"mqtt_ready": 1}, {"mqtt_ready": False},
            {"reason": "sensor_stale"}, {"state": "stopped"},
            {"state": "degraded", "reason": "mqtt_unavailable"},
            {"state": "degraded", "mqtt_ready": False, "reason": "sensor_stale"},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(contracts.validate_system_status(dict(payload, **changes)))


if __name__ == "__main__":
    unittest.main()
