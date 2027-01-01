"""Isolate detector and tracking edge cases from the signal program."""
import unittest

import traci.constants as tc

from tests.v2.foundation.fakes import fixture
from tests.v2.wp02.test_engine import fake_connection
from v2.shared import config
from v2.simulation.network import NETWORK_DIR
from v2.simulation.telemetry import Telemetry

ENTRY = "J01.E.in.1"
EXIT = "J01.W.out.1"
A, B = "car_0_E", "car_1_E"


def reading(speed, lane=ENTRY, position=50):
    return {tc.VAR_LANE_ID: lane if lane.startswith(":") else config.sumo_lane(lane),
            tc.VAR_LANEPOSITION: position, tc.VAR_LENGTH: 5, tc.VAR_SPEED: speed,
            tc.VAR_POSITION: (100 - position, 4.8), tc.VAR_ANGLE: 270, tc.VAR_TYPE: "normal"}


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.client = fake_connection()
        self.tracker = Telemetry(NETWORK_DIR.parent / "balanced/42/demand.rou.xml",
                                 fixture("map")["junctions"][0], fixture("spec")["run_id"])
        self.tracker.subscribe(self.client)

    def collect(self, tick, readings, departed=(), arrived=(), detected=None):
        self.client.simulation.getDepartedIDList.return_value = departed
        self.client.simulation.getArrivedIDList.return_value = arrived
        self.client.vehicle.getAllSubscriptionResults.return_value = readings
        if detected is None:
            detected = [car for car, row in readings.items()
                        if row[tc.VAR_LANE_ID] == config.sumo_lane(ENTRY)]
        detectors = self.client.lanearea.getAllSubscriptionResults.return_value
        detectors[ENTRY][tc.LAST_STEP_VEHICLE_ID_LIST] = detected
        observation, vehicles, outcomes = self.tracker.collect(self.client, tick)
        samples = {s["lane_id"]: s for s in observation["samples"]}
        return samples, {v["id"]: v for v in vehicles}, {o["id"]: o for o in outcomes}

    def test_pending_insertion_and_snapshot_isolation(self):
        samples, vehicles, first = self.collect(0, {})
        self.assertEqual(set(first), {A})
        self.assertIsNone(first[A]["entered"])
        self.assertFalse(vehicles)
        self.assertEqual(list(samples), sorted(source for _, source, _ in config.links("J01")))
        for sample in samples.values():
            self.assertEqual(sample["exit_free_m"], 86.4)
            for key in ("queue", "count", "speed_mps", "wait_s"):
                self.assertEqual(sample[key], 0)
        _, _, second = self.collect(1, {A: reading(0)}, departed=[A])
        self.assertEqual(second[A]["scheduled"], 0)
        self.assertEqual(second[A]["entered"], 1)
        self.assertIsNone(second[B]["entered"])
        self.assertIsNone(first[A]["entered"])
        second[A]["wait_s"] = 999
        _, _, third = self.collect(2, {A: reading(0)})
        self.assertEqual(third[A]["wait_s"], 2)

    def test_continuous_queue_wait_and_cumulative_vehicle_wait(self):
        self.collect(0, {A: reading(0)}, departed=[A])
        samples, _, _ = self.collect(1, {A: reading(0.099), B: reading(0)}, departed=[B])
        self.assertEqual(samples[ENTRY]["queue"], 2)
        self.assertEqual(samples[ENTRY]["wait_s"], 2)
        samples, _, _ = self.collect(2, {A: reading(0.1), B: reading(4)})
        self.assertEqual(samples[ENTRY]["queue"], 0)
        self.assertEqual(samples[ENTRY]["wait_s"], 0)
        self.assertAlmostEqual(samples[ENTRY]["speed_mps"], 2.05)
        samples, vehicles, outcomes = self.collect(3, {A: reading(0), B: reading(3)})
        self.assertEqual(samples[ENTRY]["wait_s"], 1)
        self.assertEqual(vehicles[A]["wait_s"], 3)
        self.assertEqual(outcomes[A]["wait_s"], 3)
        self.assertEqual(vehicles[B]["wait_s"], 1)

    def test_passage_precedes_arrival_and_completed_vehicle_is_retained(self):
        self.collect(0, {A: reading(8)}, departed=[A])
        samples, vehicles, outcomes = self.collect(1, {A: reading(8, ":J01_4_0")}, detected=[A])
        self.assertEqual(samples[ENTRY]["count"], 0)
        self.assertIsNone(vehicles[A]["lane_id"])
        self.assertEqual(outcomes[A]["passed"], 2)
        self.assertIsNone(outcomes[A]["arrived"])
        _, vehicles, _ = self.collect(2, {A: reading(10, EXIT)})
        self.assertEqual(vehicles[A]["lane_id"], EXIT)
        self.collect(3, {}, arrived=[A])
        _, vehicles, outcomes = self.collect(4, {})
        self.assertNotIn(A, vehicles)
        self.assertEqual(outcomes[A]["passed"], 2)
        self.assertEqual(outcomes[A]["arrived"], 4)

    def test_exit_space_uses_nearest_rear_bumper_and_clamps(self):
        self.collect(0, {A: reading(10)}, departed=[A])
        self.collect(1, {A: reading(10, EXIT), B: reading(8)}, departed=[B])
        for tick, pos, expected in [(2, 3, 0), (3, 12, 7), (4, 105, 86.4)]:
            samples, _, outcomes = self.collect(tick, {A: reading(10, EXIT, pos + 20),
                                                       B: reading(10, EXIT, pos)})
            self.assertEqual(samples[ENTRY]["exit_free_m"], expected)
            self.assertEqual(samples["J01.E.in.0"]["exit_free_m"], 86.4)
            self.assertEqual(outcomes[B]["passed"], 3)

    def test_missing_or_corrupt_measurements_fail(self):
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            self.collect(0, {}, departed=[A])
        with self.assertRaisesRegex(RuntimeError, "Missing inbound"):
            self.collect(1, {A: reading(1)}, detected=[])
        with self.assertRaisesRegex(RuntimeError, "Invalid"):
            self.collect(2, {A: reading(float("nan"))})
