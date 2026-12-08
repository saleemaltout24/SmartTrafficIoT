"""Unit tests for the WP-03 virtual actuator, driven by explicit ticks."""

import copy
import json
import unittest
from pathlib import Path

import config
from contracts import validate_light_status
from traffic_lights import TrafficLights

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RUN_ID = "79fe0454-639e-4d57-9a37-bedf74cdfa87"
OTHER_RUN_ID = "11111111-2222-4333-8444-555555555555"
TIMESTAMP = "2026-12-03T12:00:03.000Z"
ALL_RED = {"north": "red", "south": "red", "east": "red", "west": "red"}


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def command(*, tick, ready, group="ns", green_s=12, run_id=RUN_ID):
    return {
        "version": 1,
        "run_id": run_id,
        "tick": tick,
        "ready_since_tick": ready,
        "group": group,
        "green_s": green_s,
    }


class ActuatorHarness(unittest.TestCase):
    """Small helpers that play the role of main."""

    def setUp(self):
        self.lights = TrafficLights(RUN_ID)
        self.tick = -1

    def step(self, enabled=True):
        self.tick += 1
        self.lights.advance(tick=self.tick, enabled=enabled)
        return self.status()

    def status(self):
        status = self.lights.snapshot(tick=self.tick, timestamp=TIMESTAMP)
        self.assertTrue(validate_light_status(status), status)
        self.assert_no_conflict(status["lights"])
        return status

    def step_until_ready(self):
        for _ in range(100):
            status = self.step()
            if status["ready_since_tick"] is not None:
                return status
        self.fail("ready window never opened")

    def assert_no_conflict(self, lights):
        moving = {road for road, color in lights.items() if color != "red"}
        self.assertFalse(
            moving & set(config.GROUPS["ns"]) and moving & set(config.GROUPS["ew"]),
            f"conflicting groups released: {lights}",
        )

    def start_green(self, group="ns", green_s=12):
        ready = self.step_until_ready()["ready_since_tick"]
        self.assertTrue(
            self.lights.apply(command(tick=self.tick, ready=ready, group=group, green_s=green_s),
                              tick=self.tick)
        )
        return self.tick


class ConstructionTests(unittest.TestCase):
    def test_rejects_non_canonical_run_ids(self):
        for bad in ("", "not-a-uuid", RUN_ID.upper(), RUN_ID.replace("-", ""), None, 42):
            with self.subTest(run_id=bad), self.assertRaises(ValueError):
                TrafficLights(bad)

    def test_accepts_canonical_run_id(self):
        TrafficLights(RUN_ID)


class StartupTests(ActuatorHarness):
    def test_two_enabled_all_red_ticks_before_ready(self):
        for tick in (0, 1):
            status = self.step()
            self.assertEqual(status["phase"], "all_red")
            self.assertEqual(status["phase_started_tick"], 0)
            self.assertIsNone(status["ready_since_tick"], f"tick {tick}")
            self.assertEqual(status["next_group"], "ns")
            self.assertEqual(status["lights"], ALL_RED)
        status = self.step()
        self.assertEqual(status["ready_since_tick"], 2)
        self.assertEqual(status["phase_started_tick"], 0)
        # The token stays constant while it waits for a command.
        self.assertEqual(self.step()["ready_since_tick"], 2)
        self.assertEqual(self.step()["ready_since_tick"], 2)

    def test_fixture_command_produces_fixture_status(self):
        expected = fixture("light_status")
        for _ in range(3):  # ticks 0, 1, 2
            self.step()
        self.tick += 1
        self.lights.advance(tick=self.tick, enabled=True)  # tick 3
        self.assertTrue(self.lights.apply(fixture("light_command"), tick=3))
        self.assertEqual(self.lights.snapshot(tick=3, timestamp=expected["timestamp"]), expected)

    def test_command_can_apply_on_its_own_ready_tick(self):
        self.step(), self.step()
        ready = self.step()["ready_since_tick"]
        self.assertTrue(self.lights.apply(command(tick=2, ready=ready), tick=2))
        status = self.status()
        self.assertEqual((status["phase"], status["phase_started_tick"]), ("green", 2))

    def test_disabled_start_waits_for_enabled_clearance(self):
        for _ in range(3):
            status = self.step(enabled=False)
            self.assertEqual((status["phase"], status["ready_since_tick"]), ("all_red", None))
            self.assertEqual(status["phase_started_tick"], 0)
        status = self.step()  # tick 3, first enabled tick
        self.assertEqual((status["phase_started_tick"], status["ready_since_tick"]), (3, None))
        self.assertIsNone(self.step()["ready_since_tick"])
        self.assertEqual(self.step()["ready_since_tick"], 5)


class PhaseBoundaryTests(ActuatorHarness):
    def test_exact_green_yellow_red_edges(self):
        green_s = 12
        g = self.start_green(green_s=green_s)
        self.assertEqual(g, 2)
        timeline = {g: self.status()}
        while self.tick < g + green_s + config.YELLOW_S + config.ALL_RED_S + 1:
            status = self.step()
            timeline[self.tick] = status

        ns_green = {"north": "green", "south": "green", "east": "red", "west": "red"}
        ns_yellow = {"north": "yellow", "south": "yellow", "east": "red", "west": "red"}
        for tick in range(g, g + green_s):
            with self.subTest(tick=tick):
                status = timeline[tick]
                self.assertEqual((status["phase"], status["phase_started_tick"]), ("green", g))
                self.assertEqual((status["active_group"], status["green_s"]), ("ns", green_s))
                self.assertEqual(status["lights"], ns_green)
        yellow_start = g + green_s
        for tick in range(yellow_start, yellow_start + config.YELLOW_S):
            with self.subTest(tick=tick):
                status = timeline[tick]
                self.assertEqual((status["phase"], status["phase_started_tick"]),
                                 ("yellow", yellow_start))
                self.assertEqual(status["green_s"], green_s)  # Held through yellow.
                self.assertEqual(status["lights"], ns_yellow)
        red_start = yellow_start + config.YELLOW_S
        for tick in range(red_start, red_start + config.ALL_RED_S):
            with self.subTest(tick=tick):
                status = timeline[tick]
                self.assertEqual((status["phase"], status["phase_started_tick"]), ("all_red", red_start))
                self.assertIsNone(status["ready_since_tick"])
                self.assertEqual((status["active_group"], status["green_s"]), (None, None))
                self.assertEqual(status["lights"], ALL_RED)
        ready = timeline[red_start + config.ALL_RED_S]
        self.assertEqual(ready["ready_since_tick"], red_start + config.ALL_RED_S)
        self.assertEqual(ready["next_group"], "ew")

    def test_minimum_and_maximum_green(self):
        for green_s in (config.MIN_GREEN_S, config.MAX_GREEN_S):
            with self.subTest(green_s=green_s):
                self.setUp()
                g = self.start_green(green_s=green_s)
                for _ in range(green_s - 1):
                    self.assertEqual(self.step()["phase"], "green")
                status = self.step()
                self.assertEqual((status["phase"], status["phase_started_tick"]),
                                 ("yellow", g + green_s))

    def test_groups_alternate_even_without_demand(self):
        served = []
        for group in ("ns", "ew", "ns", "ew"):
            status = self.step_until_ready()
            self.assertEqual(status["next_group"], group)
            wrong = "ew" if group == "ns" else "ns"
            self.assertFalse(self.lights.apply(
                command(tick=self.tick, ready=status["ready_since_tick"], group=wrong),
                tick=self.tick))
            self.assertTrue(self.lights.apply(
                command(tick=self.tick, ready=status["ready_since_tick"], group=group,
                        green_s=config.MIN_GREEN_S),
                tick=self.tick))
            served.append(self.status()["active_group"])
        self.assertEqual(served, ["ns", "ew", "ns", "ew"])


class CommandCheckTests(ActuatorHarness):
    def setUp(self):
        super().setUp()
        self.ready = self.step_until_ready()["ready_since_tick"]  # tick 2

    def assert_rejected(self, cmd):
        before = self.status()
        self.assertFalse(self.lights.apply(cmd, tick=self.tick))
        self.assertEqual(self.status(), before)

    def test_rejects_wrong_run_token_or_group(self):
        self.assert_rejected(command(tick=self.tick, ready=self.ready, run_id=OTHER_RUN_ID))
        self.assert_rejected(command(tick=self.tick, ready=self.ready - 1))
        self.assert_rejected(command(tick=self.tick + 1, ready=self.ready + 1))
        self.assert_rejected(command(tick=self.tick, ready=self.ready, group="ew"))

    def test_rejects_future_and_expired_commands(self):
        self.assert_rejected(command(tick=self.tick + 1, ready=self.ready))
        issued = self.tick
        for _ in range(config.COMMAND_MAX_AGE_TICKS + 1):
            self.step()
        self.assertEqual(self.tick - issued, config.COMMAND_MAX_AGE_TICKS + 1)
        self.assert_rejected(command(tick=issued, ready=self.ready))

    def test_retry_of_unaccepted_command_applies_within_age_limit(self):
        cmd = command(tick=self.tick, ready=self.ready)
        for _ in range(config.COMMAND_MAX_AGE_TICKS):
            self.step()
        self.assertTrue(self.lights.apply(cmd, tick=self.tick))
        self.assertEqual(self.status()["phase_started_tick"], self.tick)

    def test_rejects_schema_violations(self):
        good = command(tick=self.tick, ready=self.ready)
        variants = []
        for key in good:
            missing = dict(good)
            del missing[key]
            variants.append(missing)
        variants += [
            {**good, "extra": 1},
            {**good, "version": 2},
            {**good, "green_s": config.MIN_GREEN_S - 1},
            {**good, "green_s": config.MAX_GREEN_S + 1},
            {**good, "green_s": True},
            {**good, "green_s": 12.0},
            {**good, "tick": str(self.tick)},
            {**good, "group": "north"},
            {**good, "ready_since_tick": self.tick + 1},  # Token after issue tick.
            None, [], "command",
        ]
        for cmd in variants:
            with self.subTest(command=cmd):
                self.assert_rejected(cmd)

    def test_duplicate_command_cannot_restart_or_extend_green(self):
        cmd = command(tick=self.tick, ready=self.ready)
        self.assertTrue(self.lights.apply(cmd, tick=self.tick))
        green = self.status()
        self.assertFalse(self.lights.apply(cmd, tick=self.tick))
        self.assertEqual(self.status(), green)
        self.step()
        self.assertFalse(self.lights.apply(cmd, tick=self.tick))
        self.assertEqual(self.status()["phase_started_tick"], green["phase_started_tick"])

    def test_commands_ignored_during_green_and_yellow(self):
        self.assertTrue(self.lights.apply(command(tick=self.tick, ready=self.ready), tick=self.tick))
        g = self.tick
        while self.status()["phase"] != "all_red":
            phase = self.status()["phase"]
            for group in ("ns", "ew"):
                self.assertFalse(self.lights.apply(
                    command(tick=self.tick, ready=self.tick, group=group, green_s=40), tick=self.tick))
                self.assertFalse(self.lights.apply(
                    command(tick=self.tick, ready=self.ready, group=group, green_s=40), tick=self.tick))
            self.assertEqual(self.status()["phase"], phase)
            self.step()
        self.assertEqual(self.tick, g + 12 + config.YELLOW_S)

    def test_apply_does_not_mutate_command(self):
        cmd = command(tick=self.tick, ready=self.ready)
        original = copy.deepcopy(cmd)
        self.lights.apply(cmd, tick=self.tick)
        self.assertEqual(cmd, original)

    def test_apply_requires_the_advanced_tick(self):
        cmd = command(tick=self.tick, ready=self.ready)
        for tick in (self.tick - 1, self.tick + 1, True):
            with self.subTest(tick=tick), self.assertRaises(ValueError):
                self.lights.apply(cmd, tick=tick)
        with self.assertRaises(ValueError):
            TrafficLights(RUN_ID).apply(cmd, tick=0)


class TickValidationTests(ActuatorHarness):
    def test_advance_requires_consecutive_nonnegative_int_ticks(self):
        for bad in (-1, True, 1.0, "0", None):
            with self.subTest(tick=bad), self.assertRaises(ValueError):
                self.lights.advance(tick=bad, enabled=True)
        self.step()
        for bad in (0, 2, 5):
            with self.subTest(tick=bad), self.assertRaises(ValueError):
                self.lights.advance(tick=bad, enabled=True)
        with self.assertRaises(ValueError):
            self.lights.advance(tick=1, enabled=1)
        self.step()  # tick 1 still accepted after the rejections.

    def test_first_tick_may_be_any_nonnegative_tick(self):
        self.lights.advance(tick=7, enabled=True)
        status = self.lights.snapshot(tick=7, timestamp=TIMESTAMP)
        self.assertEqual((status["phase_started_tick"], status["tick"]), (7, 7))

    def test_snapshot_requires_advanced_tick_and_wire_timestamp(self):
        with self.assertRaises(ValueError):
            self.lights.snapshot(tick=0, timestamp=TIMESTAMP)
        self.step()
        with self.assertRaises(ValueError):
            self.lights.snapshot(tick=1, timestamp=TIMESTAMP)
        for bad in ("2026-12-03T12:00:03Z", "2026-12-03 12:00:03.000Z", "", None):
            with self.subTest(timestamp=bad), self.assertRaises(ValueError):
                self.lights.snapshot(tick=0, timestamp=bad)


class SnapshotTests(ActuatorHarness):
    def test_snapshots_are_detached(self):
        self.start_green()
        first = self.status()
        first["phase"] = "yellow"
        first["lights"]["east"] = "green"
        second = self.status()
        self.assertEqual(second["phase"], "green")
        self.assertEqual(second["lights"]["east"], "red")
        self.assertIsNot(second, self.status())
        self.assertIsNot(second["lights"], self.status()["lights"])


class FailSafeTests(ActuatorHarness):
    def test_disable_during_green_latches_all_red_and_keeps_next_group(self):
        self.start_green()
        self.step()
        status = self.step(enabled=False)
        self.assertEqual(status["lights"], ALL_RED)
        self.assertEqual((status["phase"], status["phase_started_tick"]), ("all_red", self.tick))
        self.assertEqual((status["ready_since_tick"], status["next_group"]), (None, "ew"))
        self.assertIsNone(status["active_group"])

    def test_disable_during_yellow_latches_all_red(self):
        self.start_green(green_s=config.MIN_GREEN_S)
        while self.step()["phase"] != "yellow":
            pass
        status = self.step(enabled=False)
        self.assertEqual((status["phase"], status["lights"]), ("all_red", ALL_RED))

    def test_reenable_requires_fresh_two_tick_clearance(self):
        self.start_green()
        self.step(enabled=False)
        self.step(enabled=False)
        status = self.step()
        reenabled = self.tick
        self.assertEqual((status["phase_started_tick"], status["ready_since_tick"]), (reenabled, None))
        self.assertIsNone(self.step()["ready_since_tick"])
        status = self.step()
        self.assertEqual(status["ready_since_tick"], reenabled + config.ALL_RED_S)
        self.assertEqual(status["next_group"], "ew")
        self.assertTrue(self.lights.apply(
            command(tick=self.tick, ready=status["ready_since_tick"], group="ew"), tick=self.tick))

    def test_disable_invalidates_open_ready_token(self):
        old = self.step_until_ready()["ready_since_tick"]
        stale = command(tick=self.tick, ready=old)
        disabled = self.step(enabled=False)
        self.assertIsNone(disabled["ready_since_tick"])
        self.assertEqual(disabled["lights"], ALL_RED)
        self.assertFalse(self.lights.apply(stale, tick=self.tick))
        status = self.step()
        self.assertEqual(status["phase_started_tick"], self.tick)  # Reset even though already red.
        self.assertFalse(self.lights.apply(stale, tick=self.tick))
        new = self.step_until_ready()["ready_since_tick"]
        self.assertGreater(new, old)
        self.assertFalse(self.lights.apply(command(tick=self.tick, ready=old), tick=self.tick))
        self.assertTrue(self.lights.apply(command(tick=self.tick, ready=new), tick=self.tick))

    def test_disable_during_clearance_restarts_clearance(self):
        self.step()
        self.step(enabled=False)
        status = self.step()
        self.assertEqual((status["phase_started_tick"], status["ready_since_tick"]), (2, None))
        self.assertIsNone(self.step()["ready_since_tick"])
        self.assertEqual(self.step()["ready_since_tick"], 4)

    def test_apply_rejected_while_disabled(self):
        ready = self.step_until_ready()["ready_since_tick"]
        self.tick += 1
        self.lights.advance(tick=self.tick, enabled=False)
        self.assertFalse(self.lights.apply(command(tick=self.tick - 1, ready=ready), tick=self.tick))
        self.assertEqual(self.status()["lights"], ALL_RED)


class LongRunTests(ActuatorHarness):
    def test_status_valid_and_conflict_free_through_outages(self):
        """Mix cycles, retries and outages; every tick must stay a valid, safe status."""
        outages = {40, 41, 75, 120, 121, 122}
        pending = None
        greens = 0
        for _ in range(200):
            status = self.step(enabled=self.tick + 1 not in outages)
            if status["ready_since_tick"] is not None:
                if pending is None or pending["ready_since_tick"] != status["ready_since_tick"]:
                    pending = command(tick=self.tick, ready=status["ready_since_tick"],
                                      group=status["next_group"], green_s=10 + self.tick % 31)
                    continue  # Delivered on a later tick, as through MQTT.
                if self.lights.apply(pending, tick=self.tick):
                    greens += 1
                    pending = None
        self.assertGreaterEqual(greens, 4)


if __name__ == "__main__":
    unittest.main()
