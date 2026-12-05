"""WP-02 implementation phase 3: virtual sensor readings from a TickResult."""

import copy
import json
import unittest
from pathlib import Path

from config import DEFAULT_ARRIVAL_PROBABILITIES, DEFAULT_SEED, ROADS, SENSOR_TOPICS
from contracts import SensorReading, validate_mqtt_message, validate_sensor_reading
from sensors import build_readings
from simulation import TrafficSimulation

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RUN_ID = "79fe0454-639e-4d57-9a37-bedf74cdfa87"
TIMESTAMP = "2026-12-03T12:00:01.000Z"


def sample(arrivals, departures, queue_length):
    return {"arrivals": arrivals, "departures": departures, "queue_length": queue_length}


def tick_result(north, south, east, west, departures=()):
    """Build a TickResult from (arrivals, departures, queue_length) per road."""
    roads = {"north": north, "south": south, "east": east, "west": west}
    return {
        "roads": {road: sample(*values) for road, values in roads.items()},
        "departures": list(departures),
    }


def counts(reading):
    return (reading["arrivals"], reading["departures"], reading["queue_length"])


EMPTY = tick_result((0, 0, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0))
DISTINCT = tick_result((1, 0, 5), (0, 1, 0), (1, 1, 3), (0, 0, 0))


class FixtureTests(unittest.TestCase):
    def test_north_reading_matches_shared_fixture(self):
        fixture = json.loads((FIXTURES / "sensor_reading.json").read_text(encoding="utf-8"))
        result = tick_result((1, 0, 1), (0, 0, 0), (0, 0, 0), (0, 0, 0))
        readings = build_readings(fixture["run_id"], fixture["tick"], fixture["timestamp"], result)
        self.assertEqual(readings[0], fixture)


class FourSensorTests(unittest.TestCase):
    def test_four_valid_readings_in_road_order(self):
        readings = build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT)
        self.assertEqual(len(readings), 4)
        self.assertEqual(tuple(r["road"] for r in readings), ROADS)
        for reading in readings:
            with self.subTest(road=reading["road"]):
                self.assertEqual(set(reading), SensorReading.__required_keys__)
                self.assertTrue(validate_sensor_reading(reading))
                self.assertEqual(reading["version"], 1)
                self.assertEqual(reading["run_id"], RUN_ID)
                self.assertEqual(reading["tick"], 1)
                self.assertEqual(reading["timestamp"], TIMESTAMP)

    def test_each_sensor_reports_its_own_road(self):
        readings = build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT)
        reported = {r["road"]: counts(r) for r in readings}
        self.assertEqual(reported, {
            "north": (1, 0, 5),
            "south": (0, 1, 0),
            "east": (1, 1, 3),
            "west": (0, 0, 0),
        })

    def test_empty_queues(self):
        readings = build_readings(RUN_ID, 0, TIMESTAMP, EMPTY)
        for reading in readings:
            self.assertTrue(validate_sensor_reading(reading))
            self.assertEqual(counts(reading), (0, 0, 0))

    def test_many_waiting_vehicles(self):
        result = tick_result((1, 0, 250), (0, 1, 120), (1, 1, 75), (0, 0, 1))
        readings = build_readings(RUN_ID, 500, TIMESTAMP, result)
        self.assertEqual([r["queue_length"] for r in readings], [250, 120, 75, 1])
        self.assertTrue(all(validate_sensor_reading(r) for r in readings))


class SimulationIntegrationTests(unittest.TestCase):
    def test_readings_match_simulation_samples(self):
        cycle = (
            [{"north": "green", "south": "green", "east": "red", "west": "red"}] * 3
            + [{"north": "yellow", "south": "yellow", "east": "red", "west": "red"}] * 2
            + [dict.fromkeys(ROADS, "red")] * 2
            + [{"north": "red", "south": "red", "east": "green", "west": "green"}] * 3
            + [{"north": "red", "south": "red", "east": "yellow", "west": "yellow"}] * 2
            + [dict.fromkeys(ROADS, "red")] * 2
        )
        sim = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)
        for tick in range(60):
            result = sim.step(tick, cycle[tick % len(cycle)])
            readings = build_readings(RUN_ID, tick, TIMESTAMP, result)
            self.assertEqual(tuple(r["road"] for r in readings), ROADS)
            for reading in readings:
                self.assertTrue(validate_sensor_reading(reading))
                self.assertEqual(reading["tick"], tick)
                road_sample = result["roads"][reading["road"]]
                self.assertEqual(counts(reading), counts(road_sample))


class TopicCompatibilityTests(unittest.TestCase):
    """Checks readings fit the shared topics; publishing itself belongs to main."""

    def test_each_reading_routes_to_its_road_topic(self):
        published = []

        def record(topic, payload):  # Test-only stand-in for a publisher.
            published.append((topic, payload))

        for reading in build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT):
            record(SENSOR_TOPICS[reading["road"]], reading)

        self.assertEqual(
            [topic for topic, _ in published],
            ["traffic/sensors/north", "traffic/sensors/south",
             "traffic/sensors/east", "traffic/sensors/west"],
        )
        for topic, payload in published:
            self.assertTrue(validate_mqtt_message(topic, payload))

    def test_reading_on_wrong_topic_is_rejected(self):
        north = build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT)[0]
        self.assertFalse(validate_mqtt_message(SENSOR_TOPICS["south"], north))


class InvalidInputTests(unittest.TestCase):
    def assert_rejected(self, run_id=RUN_ID, tick=1, timestamp=TIMESTAMP, result=DISTINCT):
        with self.assertRaises(ValueError):
            build_readings(run_id, tick, timestamp, result)

    def test_rejects_invalid_run_id(self):
        for run_id in (RUN_ID.upper(), "not-a-uuid", "", None):
            with self.subTest(run_id=run_id):
                self.assert_rejected(run_id=run_id)

    def test_rejects_invalid_timestamp(self):
        for timestamp in ("2026-12-03T12:00:01Z", "2026-12-03T12:00:01.000",
                          "2026-12-03 12:00:01.000Z", "2026-13-03T12:00:01.000Z", None):
            with self.subTest(timestamp=timestamp):
                self.assert_rejected(timestamp=timestamp)

    def test_rejects_invalid_tick(self):
        for tick in (True, -1, 1.0, "1"):
            with self.subTest(tick=tick):
                self.assert_rejected(tick=tick)

    def test_rejects_missing_or_extra_road(self):
        missing = copy.deepcopy(DISTINCT)
        del missing["roads"]["west"]
        extra = copy.deepcopy(DISTINCT)
        extra["roads"]["centre"] = sample(0, 0, 0)
        for result in (missing, extra):
            with self.subTest(roads=list(result["roads"])):
                self.assert_rejected(result=result)

    def test_rejects_out_of_range_counts(self):
        for bad in (sample(2, 0, 2), sample(0, 2, 0), sample(0, 0, -1), sample(True, 0, 1)):
            result = copy.deepcopy(DISTINCT)
            result["roads"]["east"] = bad
            with self.subTest(sample=bad):
                self.assert_rejected(result=result)


class PurityTests(unittest.TestCase):
    def test_input_is_not_modified(self):
        result = copy.deepcopy(DISTINCT)
        build_readings(RUN_ID, 1, TIMESTAMP, result)
        self.assertEqual(result, DISTINCT)

    def test_repeated_calls_return_equal_but_separate_readings(self):
        first = build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT)
        second = build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)
        first[0]["queue_length"] = 99
        self.assertEqual(build_readings(RUN_ID, 1, TIMESTAMP, DISTINCT)[0]["queue_length"], 5)


if __name__ == "__main__":
    unittest.main()
