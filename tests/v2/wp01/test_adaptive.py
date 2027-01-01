"""Policy decisions from prior-tick observations and confirmed protected plans."""
from copy import deepcopy
import json
import unittest

from tests.v2.foundation import fakes
from v2.control import Controller
from v2.control.adaptive import _rank
from v2.shared.validation import live_command


class AdaptiveTests(unittest.TestCase):
    def setUp(self):
        self.map = fakes.fixture("map")["junctions"][0]
        self.controller = Controller("adaptive_v2", self.map)
        self.frames = fakes.fixture("frames")
        self.run_id = self.frames[0]["run_id"]
        self.closure = fakes.fixture("events")[5]
        self.red = self.frames[1]["statuses"][0]["plan"]
        self.green = self.frames[3]["statuses"][0]["plan"]

    def inputs(self, tick, demand, plan=None):
        observation = deepcopy(self.frames[1]["observations"][0])
        observation["tick"] = tick - 1
        for sample in observation["samples"]:
            _, arm, _, lane = sample["lane_id"].split(".")
            queue, count, wait, space = demand.get(arm + lane, (0, 0, 0, 80))
            sample.update(queue=queue, count=count, wait_s=wait, exit_free_m=space)
        status = dict(self.frames[1]["statuses"][0], tick=tick-1, plan=plan or self.red)
        return observation, status

    def decide(self, tick, demand, plan=None, events=None):
        obs, status = self.inputs(tick, demand, plan)
        cmd = self.controller.decide(tick, obs, status, events or [])
        if cmd is not None:
            self.assertTrue(live_command(cmd, self.run_id, tick, status["plan"]))
        return cmd

    def test_score_uses_sums_longest_wait_and_smallest_space(self):
        obs, _ = self.inputs(2, {"N0": (2, 3, 18, 90), "N1": (1, 4, 25, 20)})
        north = [s for s in obs["samples"] if ".N." in s["lane_id"]]
        self.assertEqual(_rank(north), (0, 2*3 + 7 + 25/10 + 20/40))
        self.assertEqual(_rank(north[:1]), (0, 2*2 + 3 + 18/10 + 1))

    def test_demand_without_stopped_vehicles_can_start(self):
        self.assertIsNone(self.decide(2, {}))
        cmd = self.decide(3, {"S0": (0, 2, 0, 30)})
        self.assertEqual((cmd["phase"], cmd["duration_s"], cmd["action"]), ("J01.PS", 10, "start"))

    def test_score_changes_winner(self):
        for tick, (east, winner) in enumerate([
            ((2, 2, 0, 40), "E"),  # More queued.
            ((0, 5, 0, 40), "E"),  # Moving demand.
            ((1, 1, 10, 40), "E"),  # Longer wait.
            ((1, 1, 0, 20), "N"),  # Less exit space.
            ((1, 1, 0, 90), "N"),  # Capacity bonus caps at 40, cyclic tie.
        ], start=2):
            with self.subTest(east=east):
                cmd = self.decide(tick, {"N1": (1, 1, 0, 40), "E1": east})
                self.assertEqual(cmd["phase"], f"J01.P{winner}")

    def test_overdue_priority_then_longest_wait_then_score(self):
        for tick, (north_wait, east_wait, winner) in enumerate([
            (1, 59.9, "N"), (1, 60, "E"), (61, 62, "E"), (62, 62, "N")
        ], start=2):
            demand = {"N1": (20, 20, north_wait, 80), "E1": (1, 1, east_wait, 80)}
            self.assertEqual(self.decide(tick, demand)["phase"], f"J01.P{winner}")

    def test_ties_follow_confirmed_service_and_reset_on_run_change(self):
        equal = {road+"1": (1, 1, 0, 80) for road in "NESW"}
        self.assertEqual(self.decide(2, equal)["phase"], "J01.PN")
        self.assertIsNone(self.decide(3, equal, self.green))
        ready = self.frames[16]["statuses"][0]["plan"]
        self.assertEqual(self.decide(17, equal, ready)["phase"], "J01.PE")
        self.assertEqual(self.decide(18, equal, ready)["phase"], "J01.PE")
        obs, status = self.inputs(2, equal)
        obs["run_id"] = status["run_id"] = self.run_id[:-1] + "d"
        self.assertEqual(self.controller.decide(2, obs, status, [])["phase"], "J01.PN")

    def test_blocked_lanes_excluded_from_all_score_terms(self):
        demand = {"N1": (99, 99, 120, 40), "N0": (1, 1, 0, 20), "E2": (2, 2, 0, 40)}
        for tick, lane in enumerate(["J01.N.in.1", "J01.S.out.1"], start=45):
            cmd = self.decide(tick, demand, events=[dict(self.closure, lane_id=lane)])
            self.assertEqual(cmd["phase"], "J01.PE")
        cleared = fakes.fixture("events")[6]
        self.assertEqual(self.decide(105, demand, events=[cleared])["phase"], "J01.PN")

    def test_partial_phase_and_exit_cutoff(self):
        self.assertIsNone(self.decide(2, {"N0": (10, 10, 70, 7.99)}))
        cmd = self.decide(3, {"N0": (10, 10, 70, 7.99), "N1": (0, 1, 0, 8)})
        self.assertEqual(cmd["phase"], "J01.PN")

    def test_active_ambulance_precedes_counts_and_overdue_wait(self):
        active = fakes.fixture("events")[1]
        self.assertEqual(self.decide(45, {}, events=[active])["phase"], "J01.PE")
        demand = {"N0": (30, 30, 90, 80)}
        self.assertEqual(self.decide(46, demand, events=[active])["phase"], "J01.PE")

    def test_priority_by_activation_then_id_independent_of_order(self):
        east = fakes.fixture("events")[1]
        west = dict(east, lane_id="J01.W.in.0", event_id="a", vehicle_id="em2")
        for tick, events in enumerate(([east, west], [west, east]), 45):
            self.assertEqual(self.decide(tick, {}, events=events)["phase"], "J01.PW")
        later = dict(west, activated=46)
        self.assertEqual(self.decide(47, {}, events=[later, east])["phase"], "J01.PE")
        blocked = {"E1": (1, 1, 0, 7.99)}
        self.assertEqual(self.decide(48, blocked, events=[east, later])["phase"], "J01.PW")

    def test_scheduled_foreign_future_and_terminal_events(self):
        scheduled, active, passed, rejected, *rest = fakes.fixture("events")
        foreign = dict(active, junction_id="J02", lane_id="J02.E.in.1")
        for tick, event in [(44, active), (45, scheduled), (46, rejected), (47, foreign),
                            (48, dict(active, activated=50)), (62, passed),
                            (180, active), (181, rest[-1])]:
            with self.subTest(tick=tick):
                self.assertIsNone(self.decide(tick, {}, events=[event]))

    def test_conflicting_emergency_waits_for_minimum_and_clearance(self):
        east = dict(fakes.fixture("events")[1], at=5, activated=5)
        demand = {"N0": (40, 40, 90, 80)}
        for tick in range(5, 12):
            self.assertIsNone(self.decide(tick, demand, self.green, [east]))
        self.assertEqual(self.decide(12, demand, self.green, [east])["action"], "end")
        for tick in range(13, 18):
            plan = self.frames[tick-1]["statuses"][0]["plan"]
            cmd = self.decide(tick, demand, plan, [east])
            if tick < 17:
                self.assertIsNone(cmd)
            else:
                self.assertEqual(cmd["phase"], "J01.PE")

    def test_compatible_priority_stale_input_maximum_and_reselection(self):
        north = dict(fakes.fixture("events")[1], at=4, activated=4, lane_id="J01.N.in.1")
        demand = {"E0": (1, 1, 80, 40)}
        obs, status = self.inputs(12, demand, self.green)
        self.assertIsNone(self.controller.decide(12, dict(obs, tick=10), status, [north]))
        for tick in range(12, 42):
            cmd = self.decide(tick, demand, dict(self.green, until=tick), [north])
            self.assertEqual((cmd["action"], cmd["duration_s"]), ("extend", 0))
        self.assertIsNone(self.decide(42, demand, dict(self.green, until=42), [north]))
        ready = dict(self.red, epoch=3, since=45, until=47, cause="clearance")
        self.assertEqual(self.decide(47, demand, ready, [north])["phase"], "J01.PN")
        passed = dict(north, state="passed", resolved=48)
        self.assertEqual(self.decide(48, demand, ready, [passed])["phase"], "J01.PE")

    def test_unlit_priority_link_requires_new_phase(self):
        north = dict(fakes.fixture("events")[1], at=5, activated=5, lane_id="J01.N.in.1")
        partial = dict(self.green, signals="Grrrrrrrrrrr")
        cmd = self.decide(12, {"N0": (1, 1, 1, 40)}, partial, [north])
        self.assertEqual(cmd["action"], "end")

    def test_exact_route_closure_capacity_and_restoration(self):
        east = fakes.fixture("events")[1]
        demand = {"N0": (1, 1, 65, 40), "E0": (5, 5, 0, 40)}
        for tick, lane in enumerate(("J01.E.in.1", "J01.W.out.1"), 45):
            closure = dict(self.closure, lane_id=lane)
            self.assertEqual(self.decide(tick, demand, events=[east, closure])["phase"], "J01.PN")
        demand["E1"] = (0, 0, 0, 7.99)
        self.assertEqual(self.decide(47, demand, events=[east])["phase"], "J01.PN")
        demand["E1"] = (0, 0, 0, 8)
        cleared = dict(closure, state="cleared", resolved=105)
        self.assertEqual(self.decide(105, demand, events=[east, cleared])["phase"], "J01.PE")

    def test_passage_restores_longest_overdue_wait(self):
        active, passed = fakes.fixture("events")[1:3]
        demand = {"N1": (20, 20, 60, 80), "W1": (1, 1, 75, 40)}
        self.assertEqual(self.decide(61, demand, events=[active])["phase"], "J01.PE")
        self.assertEqual(self.decide(62, demand, events=[passed])["phase"], "J01.PW")

    def test_minimum_and_early_end(self):
        later_deadline = dict(self.green, until=20)
        for tick in range(3, 12):
            self.assertIsNone(self.decide(tick, {}, later_deadline))
        cmd = self.decide(12, {}, later_deadline)
        self.assertEqual((cmd["action"], cmd["phase"], cmd["duration_s"]), ("end", "J01.PN", 0))

    def test_higher_rank_ends_current_without_direct_switch(self):
        demand = {"N1": (12, 12, 10, 80), "W0": (1, 1, 60, 30)}
        self.assertEqual(self.decide(12, demand, self.green), fakes.fixture("commands")[1])

    def test_deadline_only_and_no_new_links_during_green(self):
        demand = {"N0": (2, 2, 0, 40)}
        self.assertIsNone(self.decide(12, demand, dict(self.green, until=13)))
        self.controller = Controller("adaptive_v2", self.map)
        partial = dict(self.green, signals="rGrrrrrrrrrr", until=13)
        self.assertEqual(self.decide(13, demand, partial)["action"], "end")

    def test_active_link_loses_capacity(self):
        demand = {"N0": (2, 2, 0, 40), "N1": (0, 0, 0, 2)}
        self.assertEqual(self.decide(12, demand, self.green)["action"], "end")

    def test_extensions_stop_at_maximum_then_yield_to_competitor(self):
        north = {"N1": (20, 20, 0, 80)}
        for tick in range(12, 42):
            cmd = self.decide(tick, north, dict(self.green, until=tick))
            self.assertEqual((cmd["action"], cmd["duration_s"], cmd["epoch"]), ("extend", 0, 1))
        self.assertIsNone(self.decide(42, north, dict(self.green, until=42)))
        yellow = dict(self.frames[13]["statuses"][0]["plan"], since=42, until=45, cause="deadline")
        red = dict(self.red, since=45, until=47, epoch=3, cause="clearance")
        competing = {**north, "S1": (1, 1, 0, 30)}
        for tick in range(43, 46):
            self.assertIsNone(self.decide(tick, competing, yellow))
        self.assertIsNone(self.decide(46, competing, red))
        self.assertEqual(self.decide(47, competing, red)["phase"], "J01.PS")
        # A dropped request is not service. Reconsider the current demand.
        self.assertEqual(self.decide(48, competing, red)["phase"], "J01.PS")
        self.assertEqual(self.decide(49, north, red)["phase"], "J01.PN")

    def test_recompute_after_clearance(self):
        self.assertEqual(self.decide(12, {"E0": (3, 3, 0, 40)}, self.green)["action"], "end")
        ready = self.frames[16]["statuses"][0]["plan"]
        self.assertEqual(self.decide(17, {"W1": (1, 1, 0, 30)}, ready)["phase"], "J01.PW")

    def test_stale_or_duplicate_cannot_extend(self):
        obs, status = self.inputs(12, {"N1": (2, 2, 0, 40)}, self.green)
        self.assertIsNone(self.controller.decide(12, dict(obs, tick=10), status, []))
        self.assertEqual(self.controller.decide(12, obs, status, [])["action"], "extend")
        self.assertIsNone(self.controller.decide(12, obs, status, []))

    def test_junction_scope(self):
        def second(value):
            return json.loads(json.dumps(value).replace("J01", "J02"))
        controller = Controller("adaptive_v2", second(self.map))
        obs, status = self.inputs(2, {"W1": (1, 1, 0, 80)})
        self.assertIsNone(controller.decide(2, obs, status, []))
        cmd = controller.decide(2, second(obs), second(status), [])
        self.assertEqual((cmd["phase"], cmd["command_id"]), ("J02.PW", "J02_2"))
