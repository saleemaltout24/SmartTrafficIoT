"""WP-02 TrafficSimulation tests.

Implementation phase 1: constructor, tick order and seeded arrivals.
Implementation phase 2: light validation, FIFO service and departure records.
"""

import json
import random
import unittest
from pathlib import Path

from config import DEFAULT_ARRIVAL_PROBABILITIES, DEFAULT_SEED, ROADS
from contracts import Departure
from simulation import TrafficSimulation

ALL_RED = dict.fromkeys(ROADS, "red")
ALL_GREEN = dict.fromkeys(ROADS, "green")
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def probabilities(north, south, east, west):
    return {"north": north, "south": south, "east": east, "west": west}


def lights(north, south, east, west):
    return {"north": north, "south": south, "east": east, "west": west}


# A realistic repeating signal cycle: NS green, NS yellow, all-red,
# EW green, EW yellow, all-red (two ticks each, short for testing).
CYCLE = (
    [lights("green", "green", "red", "red")] * 2
    + [lights("yellow", "yellow", "red", "red")] * 2
    + [ALL_RED] * 2
    + [lights("red", "red", "green", "green")] * 2
    + [lights("red", "red", "yellow", "yellow")] * 2
    + [ALL_RED] * 2
)


def cycling_lights(tick):
    return CYCLE[tick % len(CYCLE)]


def run_arrivals(sim, ticks, lights_for=lambda tick: ALL_RED):
    """Step through ticks 0..ticks-1 and return per-tick arrivals by road."""
    history = []
    for tick in range(ticks):
        result = sim.step(tick, lights_for(tick))
        history.append([result["roads"][road]["arrivals"] for road in ROADS])
    return history


def wait(departure):
    """Waiting time as defined in CONTRACT.md section 8."""
    return departure["departure_tick"] - departure["arrival_tick"]


class ConstructorTests(unittest.TestCase):
    def test_accepts_defaults_and_integer_bounds(self):
        TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)
        TrafficSimulation(0, probabilities(0, 1, 0, 1))

    def test_rejects_invalid_seed(self):
        for seed in (True, 1.0, "42", None):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                TrafficSimulation(seed, DEFAULT_ARRIVAL_PROBABILITIES)

    def test_rejects_wrong_road_keys(self):
        missing = dict(DEFAULT_ARRIVAL_PROBABILITIES)
        del missing["west"]
        extra = dict(DEFAULT_ARRIVAL_PROBABILITIES, centre=0.3)
        for value in (None, [0.3] * 4, {}, missing, extra):
            with self.subTest(value=value), self.assertRaises(ValueError):
                TrafficSimulation(DEFAULT_SEED, value)

    def test_rejects_invalid_probability_values(self):
        for bad in (-0.1, 1.1, float("nan"), float("inf"), True, "0.5", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                TrafficSimulation(DEFAULT_SEED, probabilities(0.3, 0.3, bad, 0.3))

    def test_keeps_private_copy_of_probabilities(self):
        supplied = probabilities(0, 0, 0, 0)
        sim = TrafficSimulation(DEFAULT_SEED, supplied)
        supplied["north"] = 1
        self.assertEqual(run_arrivals(sim, 5), [[0, 0, 0, 0]] * 5)


class TickOrderTests(unittest.TestCase):
    def setUp(self):
        self.sim = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)

    def test_first_tick_must_be_zero(self):
        with self.assertRaises(ValueError):
            self.sim.step(1, ALL_RED)

    def test_rejects_repeated_tick(self):
        self.sim.step(0, ALL_RED)
        with self.assertRaises(ValueError):
            self.sim.step(0, ALL_RED)

    def test_rejects_skipped_tick(self):
        self.sim.step(0, ALL_RED)
        with self.assertRaises(ValueError):
            self.sim.step(2, ALL_RED)

    def test_rejects_non_integer_tick(self):
        for tick in (False, 0.0, "0", None):
            with self.subTest(tick=tick), self.assertRaises(ValueError):
                self.sim.step(tick, ALL_RED)

    def test_rejected_tick_changes_nothing(self):
        for bad_tick in (1, -1, False):
            with self.assertRaises(ValueError):
                self.sim.step(bad_tick, ALL_RED)
        fresh = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)
        self.assertEqual(run_arrivals(self.sim, 20), run_arrivals(fresh, 20))


class ArrivalTests(unittest.TestCase):
    def test_probability_one_adds_one_vehicle_per_tick(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 1, 1, 1))
        for tick in range(5):
            result = sim.step(tick, ALL_RED)
            for road in ROADS:
                self.assertEqual(result["roads"][road]["arrivals"], 1)
                self.assertEqual(result["roads"][road]["queue_length"], tick + 1)

    def test_probability_zero_adds_nothing(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(0, 0, 0, 0))
        for tick in range(5):
            result = sim.step(tick, ALL_RED)
            for road in ROADS:
                self.assertEqual(result["roads"][road]["arrivals"], 0)
                self.assertEqual(result["roads"][road]["queue_length"], 0)

    def test_mixed_probabilities_grow_only_selected_roads(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 0, 1, 0))
        for tick in range(3):
            result = sim.step(tick, ALL_RED)
        queues = {road: result["roads"][road]["queue_length"] for road in ROADS}
        self.assertEqual(queues, {"north": 3, "south": 0, "east": 3, "west": 0})

    def test_matches_reference_stream_with_one_draw_per_road(self):
        # Probabilities 0 and 1 must still consume their draw, or the
        # 0.5 roads would read the wrong numbers from the stream.
        chances = probabilities(0, 0.5, 1, 0.5)
        sim = TrafficSimulation(7, chances)
        reference = random.Random(7)
        expected = [
            [int(reference.random() < chances[road]) for road in ROADS]
            for _ in range(50)
        ]
        self.assertEqual(run_arrivals(sim, 50), expected)

    def test_same_seed_repeats_and_different_seed_differs(self):
        first = run_arrivals(TrafficSimulation(42, DEFAULT_ARRIVAL_PROBABILITIES), 50)
        second = run_arrivals(TrafficSimulation(42, DEFAULT_ARRIVAL_PROBABILITIES), 50)
        other = run_arrivals(TrafficSimulation(43, DEFAULT_ARRIVAL_PROBABILITIES), 50)
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)

    def test_result_shape_under_all_red(self):
        sim = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)
        total = dict.fromkeys(ROADS, 0)
        for tick in range(30):
            result = sim.step(tick, ALL_RED)
            self.assertEqual(set(result), {"roads", "departures"})
            self.assertEqual(tuple(result["roads"]), ROADS)
            self.assertEqual(result["departures"], [])
            for road in ROADS:
                sample = result["roads"][road]
                self.assertEqual(set(sample), {"arrivals", "departures", "queue_length"})
                self.assertEqual(sample["departures"], 0)
                total[road] += sample["arrivals"]
                # Nothing leaves under all-red, so the queue equals all arrivals so far.
                self.assertEqual(sample["queue_length"], total[road])
                self.assertGreaterEqual(sample["queue_length"], 0)


class LightValidationTests(unittest.TestCase):
    def setUp(self):
        self.sim = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)

    def test_rejects_wrong_road_keys(self):
        missing = dict(ALL_RED)
        del missing["east"]
        extra = dict(ALL_RED, centre="red")
        for value in (None, ["red"] * 4, {}, missing, extra):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.sim.step(0, value)

    def test_rejects_invalid_colours(self):
        for colour in ("blue", "Green", "", None, 1):
            with self.subTest(colour=colour), self.assertRaises(ValueError):
                self.sim.step(0, lights("red", colour, "red", "red"))

    def test_rejected_lights_change_nothing(self):
        for bad in (None, lights("red", "red", "blue", "red")):
            with self.assertRaises(ValueError):
                self.sim.step(0, bad)
        fresh = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)
        self.assertEqual(run_arrivals(self.sim, 20), run_arrivals(fresh, 20))

    def test_accepts_shared_fixture_lights(self):
        status = json.loads((FIXTURES / "light_status.json").read_text(encoding="utf-8"))
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 1, 1, 1))
        result = sim.step(0, status["lights"])
        # The fixture has north and south green, east and west red.
        served = [d["road"] for d in result["departures"]]
        self.assertEqual(served, ["north", "south"])


class ServiceTests(unittest.TestCase):
    def test_green_gives_immediate_service(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 0, 0, 0))
        green_north = lights("green", "red", "red", "red")
        for tick in range(4):
            result = sim.step(tick, green_north)
            north = result["roads"]["north"]
            self.assertEqual((north["arrivals"], north["departures"], north["queue_length"]), (1, 1, 0))
            [departure] = result["departures"]
            self.assertEqual(departure["arrival_tick"], tick)
            self.assertEqual(wait(departure), 0)

    def test_red_and_yellow_serve_nobody(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 1, 1, 1))
        sim.step(0, ALL_RED)
        sim.step(1, ALL_RED)
        for tick, colour in ((2, "yellow"), (3, "red"), (4, "yellow")):
            result = sim.step(tick, dict.fromkeys(ROADS, colour))
            self.assertEqual(result["departures"], [])
            for road in ROADS:
                self.assertEqual(result["roads"][road]["departures"], 0)
                self.assertEqual(result["roads"][road]["queue_length"], tick + 1)

    def test_fifo_with_older_vehicles_waiting(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 0, 0, 0))
        for tick in range(3):  # Red builds a queue of vehicles 1, 2, 3.
            sim.step(tick, ALL_RED)
        green_north = lights("green", "red", "red", "red")
        departed = []
        for tick in range(3, 8):
            result = sim.step(tick, green_north)
            # One in, one out: the queue stays at three.
            self.assertEqual(result["roads"]["north"]["queue_length"], 3)
            departed.extend(result["departures"])
        self.assertEqual([d["vehicle_id"] for d in departed], [1, 2, 3, 4, 5])
        self.assertEqual([d["arrival_tick"] for d in departed], [0, 1, 2, 3, 4])
        self.assertEqual([d["departure_tick"] for d in departed], [3, 4, 5, 6, 7])
        self.assertEqual([wait(d) for d in departed], [3, 3, 3, 3, 3])

    def test_at_most_one_departure_per_green_road_per_tick(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 1, 1, 1))
        for tick in range(5):
            sim.step(tick, ALL_RED)  # Five vehicles on every road.
        for tick in range(5, 10):
            result = sim.step(tick, lights("green", "red", "green", "red"))
            # Only one vehicle leaves each green road, despite five waiting.
            self.assertEqual([d["road"] for d in result["departures"]], ["north", "east"])
            # Green: one in, one out, so the queue stays at five. Red: it keeps growing.
            self.assertEqual(result["roads"]["north"]["queue_length"], 5)
            self.assertEqual(result["roads"]["south"]["queue_length"], tick + 1)

    def test_green_with_empty_queue_serves_nobody(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(0, 0, 0, 0))
        for tick in range(3):
            result = sim.step(tick, ALL_GREEN)
            self.assertEqual(result["departures"], [])
            for road in ROADS:
                self.assertEqual(result["roads"][road]["departures"], 0)
                self.assertEqual(result["roads"][road]["queue_length"], 0)

    def test_vehicle_ids_follow_arrival_order_across_roads(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 1, 1, 1))
        result = sim.step(0, ALL_GREEN)
        self.assertEqual(
            [(d["road"], d["vehicle_id"]) for d in result["departures"]],
            [("north", 1), ("south", 2), ("east", 3), ("west", 4)],
        )
        result = sim.step(1, ALL_GREEN)
        self.assertEqual([d["vehicle_id"] for d in result["departures"]], [5, 6, 7, 8])

    def test_departure_record_shape(self):
        sim = TrafficSimulation(DEFAULT_SEED, probabilities(1, 1, 1, 1))
        result = sim.step(0, ALL_GREEN)
        for departure in result["departures"]:
            self.assertEqual(set(departure), Departure.__required_keys__)
            self.assertIn(departure["road"], ROADS)
            for field in ("vehicle_id", "arrival_tick", "departure_tick"):
                self.assertIs(type(departure[field]), int)
            self.assertEqual(departure["departure_tick"], 0)


class ConsistencyTests(unittest.TestCase):
    def test_records_counts_and_queues_agree_over_a_long_run(self):
        sim = TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES)
        previous = dict.fromkeys(ROADS, 0)
        served = {road: [] for road in ROADS}
        arrived = departed = 0
        for tick in range(200):
            light_map = cycling_lights(tick)
            result = sim.step(tick, light_map)
            for road in ROADS:
                sample = result["roads"][road]
                records = [d for d in result["departures"] if d["road"] == road]
                self.assertEqual(sample["departures"], len(records))
                self.assertLessEqual(sample["departures"], 1)
                if light_map[road] != "green":
                    self.assertEqual(records, [])
                self.assertEqual(
                    sample["queue_length"],
                    previous[road] + sample["arrivals"] - sample["departures"],
                )
                self.assertGreaterEqual(sample["queue_length"], 0)
                previous[road] = sample["queue_length"]
                arrived += sample["arrivals"]
                departed += sample["departures"]
            for departure in result["departures"]:
                self.assertEqual(departure["departure_tick"], tick)
                self.assertLessEqual(0, departure["arrival_tick"])
                self.assertLessEqual(departure["arrival_tick"], departure["departure_tick"])
                served[departure["road"]].append(departure)
        self.assertGreater(departed, 0)
        self.assertEqual(arrived, departed + sum(previous.values()))
        for road, records in served.items():
            ids = [d["vehicle_id"] for d in records]
            ticks = [d["arrival_tick"] for d in records]
            with self.subTest(road=road):
                self.assertEqual(ids, sorted(set(ids)))  # Strictly increasing: FIFO.
                self.assertEqual(ticks, sorted(set(ticks)))

    def test_same_seed_same_arrivals_under_different_lights(self):
        schedules = (lambda tick: ALL_RED, cycling_lights, lambda tick: ALL_GREEN)
        streams = [
            run_arrivals(TrafficSimulation(DEFAULT_SEED, DEFAULT_ARRIVAL_PROBABILITIES), 100, schedule)
            for schedule in schedules
        ]
        self.assertEqual(streams[0], streams[1])
        self.assertEqual(streams[0], streams[2])


if __name__ == "__main__":
    unittest.main()
