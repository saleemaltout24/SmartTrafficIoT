"""Controller decisions using fixture messages and logical ticks."""

import json
import unittest
from pathlib import Path

from config import ALL_RED_S, COMMAND_MAX_AGE_TICKS, FIXED_GREEN_S, ROADS, SENSOR_STALE_TICKS
from contracts import validate_light_command, validate_light_status
from controller import TrafficController


FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
OTHER_RUN = "11111111-1111-4111-8111-111111111111"


def load_fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def ready_status(tick, *, group="ns", token=2):
    status = load_fixture("light_status")
    return dict(
        status, tick=tick, phase="all_red", phase_started_tick=token - ALL_RED_S,
        active_group=None, next_group=group, ready_since_tick=token,
        green_s=None, lights=dict.fromkeys(ROADS, "red"),
    )


def reading(road, tick, queue=0):
    return dict(load_fixture("sensor_reading"), road=road, tick=tick, queue_length=queue)


class TrafficControllerTests(unittest.TestCase):
    def setUp(self):
        self.controller = TrafficController("adaptive")

    def seed_readings(self, tick, *, queues=None):
        queues = queues or {}
        for road in ROADS:
            self.assertTrue(self.controller.ingest(reading(road, tick, queues.get(road, 0))))

    def test_invalid_mode_raises(self):
        with self.assertRaises(ValueError):
            TrafficController("unknown")

    def test_fixed_uses_configured_duration_without_readings(self):
        controller = TrafficController("fixed")
        command = controller.decide(ready_status(2), tick=2)
        self.assertTrue(validate_light_command(command))
        self.assertEqual(command["green_s"], FIXED_GREEN_S)

    def test_fixed_continues_with_stale_readings(self):
        controller = TrafficController("fixed")
        for road in ROADS:
            self.assertTrue(controller.ingest(reading(road, 0, queue=100)))
        tick = SENSOR_STALE_TICKS + 1
        command = controller.decide(ready_status(tick, group="ew"), tick=tick)
        self.assertEqual((command["group"], command["green_s"]), ("ew", FIXED_GREEN_S))

    def test_adaptive_zero_intermediate_and_saturated_demand_for_both_groups(self):
        for group, roads in (("ns", ("north", "south")), ("ew", ("east", "west"))):
            for queues, expected in (((0, 0), 10), ((2, 3), 20), ((10, 5), 40), ((20, 5), 40)):
                with self.subTest(group=group, queues=queues):
                    self.controller.reset()
                    # Large queues on the other group must not change this duration.
                    demand = dict.fromkeys(ROADS, 100)
                    demand.update(zip(roads, queues))
                    self.seed_readings(1, queues=demand)
                    command = self.controller.decide(ready_status(2, group=group), tick=2)
                    self.assertTrue(validate_light_command(command))
                    self.assertEqual((command["group"], command["green_s"]), (group, expected))

    def test_adaptive_command_matches_fixture(self):
        self.seed_readings(1, queues={"north": 1})
        self.assertEqual(self.controller.decide(ready_status(2), tick=2), load_fixture("light_command"))

    def test_invalid_duplicate_and_older_readings_preserve_latest(self):
        self.seed_readings(2, queues={"north": 2})
        candidates = [
            None,
            dict(reading("north", 3), queue_length=-1),
            dict(reading("north", 3), tick=True),
            reading("up", 3, 100),
            reading("north", 2, 100),
            reading("north", 1, 100),
        ]
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                self.assertFalse(self.controller.ingest(candidate))
        self.assertEqual(self.controller.decide(ready_status(3), tick=3)["green_s"], 14)

    def test_newer_reading_replaces_only_its_road_and_is_copied(self):
        self.seed_readings(1, queues={"north": 1, "south": 2})
        latest = reading("north", 2, 3)
        self.assertTrue(self.controller.ingest(latest))
        latest["queue_length"] = 100
        self.assertEqual(self.controller.decide(ready_status(2), tick=2)["green_s"], 20)

    def test_missing_stale_or_future_reading_blocks_adaptive_even_on_other_group(self):
        for east_tick in (None, 0, SENSOR_STALE_TICKS + 2):
            with self.subTest(east_tick=east_tick):
                self.controller.reset()
                tick = SENSOR_STALE_TICKS + 1
                for road in ("north", "south", "west"):
                    self.assertTrue(self.controller.ingest(reading(road, tick)))
                if east_tick is not None:
                    self.assertTrue(self.controller.ingest(reading("east", east_tick)))
                self.assertIsNone(self.controller.decide(ready_status(tick), tick=tick))

    def test_adaptive_accepts_age_zero_through_configured_limit(self):
        tick = SENSOR_STALE_TICKS + 2
        self.seed_readings(tick - SENSOR_STALE_TICKS, queues={"north": 2})
        self.assertTrue(self.controller.ingest(reading("south", tick, 1)))
        self.assertEqual(self.controller.decide(ready_status(tick), tick=tick)["green_s"], 16)

    def test_adaptive_does_not_use_readings_from_another_run(self):
        self.seed_readings(1)
        self.assertTrue(self.controller.ingest(dict(reading("east", 2), run_id=OTHER_RUN)))
        self.assertIsNone(self.controller.decide(ready_status(2), tick=2))

    def test_retry_keeps_original_payload_through_max_age_then_recalculates(self):
        self.seed_readings(1, queues={"north": 1})
        first = self.controller.decide(ready_status(2), tick=2)
        self.seed_readings(3, queues={"north": 6})
        for tick in range(3, 2 + COMMAND_MAX_AGE_TICKS + 1):
            self.assertEqual(self.controller.decide(ready_status(tick), tick=tick), first)
        tick = 2 + COMMAND_MAX_AGE_TICKS + 1
        command = self.controller.decide(ready_status(tick), tick=tick)
        self.assertEqual(command, dict(first, tick=tick, green_s=22))

    def test_stale_reading_suppresses_pending_retry_until_fresh(self):
        self.seed_readings(0)
        first = self.controller.decide(ready_status(3), tick=3)
        self.assertTrue(validate_light_command(first))
        self.assertIsNone(self.controller.decide(ready_status(4), tick=4))
        self.seed_readings(5, queues={"north": 1})
        self.assertEqual(self.controller.decide(ready_status(5), tick=5), first)

    def test_closed_readiness_clears_pending_command(self):
        controller = TrafficController("fixed")
        controller.decide(ready_status(2), tick=2)
        green = load_fixture("light_status")
        self.assertIsNone(controller.decide(green, tick=3))
        # A missing token also means no request while the actuator is all red.
        self.assertIsNone(controller.decide(dict(ready_status(4), ready_since_tick=None), tick=4))
        command = controller.decide(ready_status(5, group="ew", token=5), tick=5)
        self.assertEqual((command["tick"], command["ready_since_tick"], command["group"]), (5, 5, "ew"))

    def test_changed_token_replaces_unexpired_pending_command(self):
        controller = TrafficController("fixed")
        controller.decide(ready_status(2), tick=2)
        command = controller.decide(ready_status(3, token=3), tick=3)
        self.assertEqual((command["tick"], command["ready_since_tick"]), (3, 3))

    def test_retry_does_not_cross_runs(self):
        controller = TrafficController("fixed")
        controller.decide(ready_status(2), tick=2)
        status = dict(ready_status(3), run_id=OTHER_RUN)
        command = controller.decide(status, tick=3)
        self.assertEqual((command["tick"], command["run_id"]), (3, OTHER_RUN))

    def test_invalid_status_and_ticks_preserve_pending_and_returned_copy_is_safe(self):
        self.seed_readings(1)
        expected = self.controller.decide(ready_status(2), tick=2)
        duplicate = self.controller.decide(ready_status(3), tick=3)
        duplicate["green_s"] = 39
        conflicting = ready_status(3)
        conflicting["lights"]["east"] = "green"
        self.assertFalse(validate_light_status(conflicting))
        for status, tick in ((conflicting, 3), (ready_status(4), 3), (ready_status(3), True),
                             (ready_status(3), -1), (ready_status(3), "3")):
            self.assertIsNone(self.controller.decide(status, tick=tick))
        self.assertEqual(self.controller.decide(ready_status(4), tick=4), expected)

    def test_reset_clears_readings_and_pending_command(self):
        self.seed_readings(1, queues={"north": 1})
        self.assertTrue(validate_light_command(self.controller.decide(ready_status(2), tick=2)))
        self.controller.reset()
        self.assertIsNone(self.controller.decide(ready_status(3), tick=3))
        self.seed_readings(1, queues={"north": 4})
        command = self.controller.decide(ready_status(3), tick=3)
        self.assertEqual((command["tick"], command["green_s"]), (3, 18))
