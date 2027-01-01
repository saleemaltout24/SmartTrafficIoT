"""Baseline decisions using recorded observations and committed actuator states."""
import inspect
import json
import unittest
from copy import deepcopy

from tests.v2.foundation import fakes
from v2.control import Controller
from v2.shared import config as c, ports
from v2.shared.validation import live_command


def at_junction(record, junction):
    return json.loads(json.dumps(record).replace("J01", junction))


class Baselines(unittest.TestCase):
    def setUp(self):
        self.junction = fakes.fixture("map")["junctions"][0]
        self.frames = fakes.fixture("frames")
        self.events = fakes.fixture("events")
        self.run = self.frames[0]["run_id"]

    def inputs(self, tick=2, frame=1, junction="J01"):
        recorded = at_junction(self.frames[frame], junction)
        obs = recorded["observations"][0]
        status = recorded["statuses"][0]
        obs["tick"] = status["tick"] = tick - 1
        for sample in obs["samples"]:
            sample.update(queue=0, count=0, wait_s=0, speed_mps=0)
        return obs, status

    @staticmethod
    def queues(obs, road, values):
        for sample in obs["samples"]:
            _, arm, _, index = sample["lane_id"].split(".")
            if arm == road:
                q = values[int(index)]
                sample.update(queue=q, count=q)

    def test_frozen_signatures_and_config(self):
        for name in ("__init__", "decide"):
            self.assertEqual(inspect.signature(getattr(Controller, name)),
                             inspect.signature(getattr(ports.Controller, name)))
        for policy in ("adaptive", "adaptive_v3", "other"):
            with self.assertRaises(ValueError):
                Controller(policy, self.junction)
        with self.assertRaises(ValueError):
            Controller("fixed", dict(self.junction, links=[]))

    def test_fixed_echo_has_exact_identity_and_confirmed_epoch(self):
        obs, status = self.inputs(17, 16)
        self.queues(obs, "N", [11, 12, 13])
        cmd = Controller("fixed", self.junction).decide(17, obs, status, [])
        self.assertEqual(cmd, dict(v=2, run_id=self.run, junction_id="J01", tick=17,
                                   epoch=3, command_id="J01_17", action="start",
                                   phase="J01.PN", duration_s=30))
        bus = fakes.Bus()
        bus.publish(c.topic(self.run, "J01", "command"), cmd)
        _, echo = bus.drain()[0]
        self.assertTrue(live_command(echo, self.run, 17, status["plan"]))
        self.assertFalse(live_command(echo, self.run, 18, status["plan"]))

    def test_empty_approach_still_served(self):
        for policy, duration in [("fixed", 30), ("adaptive_v1", 10)]:
            obs, status = self.inputs()
            cmd = Controller(policy, self.junction).decide(2, obs, status, [])
            self.assertEqual((cmd["phase"], cmd["duration_s"]), ("J01.PN", duration))

    def test_eligible_queue_boundaries_and_no_opposing_demand(self):
        for values, expected in [([0, 0, 1], 12), ([2, 3, 4], 28), ([4, 5, 5], 38),
                                 ([5, 5, 5], 40), ([40, 50, 60], 40)]:
            with self.subTest(values=values):
                obs, status = self.inputs()
                self.queues(obs, "N", values)
                self.queues(obs, "S", [99]*3)
                for s in obs["samples"]:
                    s["count"] += 5
                cmd = Controller("adaptive_v1", self.junction).decide(2, obs, status, [])
                self.assertEqual(cmd["duration_s"], expected)

    def test_closure_excludes_queue_and_restores_service(self):
        ctl = Controller("adaptive_v1", self.junction)
        for tick, event, expected in [(45, self.events[5], 16), (105, self.events[6], 36)]:
            obs, status = self.inputs(tick)
            self.queues(obs, "N", [1, 10, 2])
            cmd = ctl.decide(tick, obs, status, [event])
            self.assertEqual((cmd["phase"], cmd["duration_s"]), ("J01.PN", expected))

    def test_blocked_exit_and_downstream_threshold(self):
        obs, status = self.inputs(45)
        self.queues(obs, "N", [8, 9, 3])
        for sample in obs["samples"]:
            if sample["lane_id"] == "J01.N.in.0":
                sample["exit_free_m"] = 7.99
            if sample["lane_id"] == "J01.N.in.2":
                sample["exit_free_m"] = 8
        closure = dict(self.events[5], lane_id="J01.S.out.1")
        cmd = Controller("adaptive_v1", self.junction).decide(45, obs, status, [closure])
        self.assertEqual(cmd["duration_s"], 16)

    def test_skips_multiple_unavailable_phases_and_holds_when_all_blocked(self):
        for policy in ("fixed", "adaptive_v1"):
            ctl = Controller(policy, self.junction)
            obs, status = self.inputs(45)
            closures = [dict(self.events[5], event_id=f"b{k}", lane_id=f"J01.N.in.{k}")
                        for k in range(3)]
            for s in obs["samples"]:
                if ".E." in s["lane_id"]:
                    s["exit_free_m"] = 0
            self.assertEqual(ctl.decide(45, obs, status, closures)["phase"], "J01.PS")
            obs, status = self.inputs(46)
            for s in obs["samples"]:
                s["exit_free_m"] = 0
            self.assertIsNone(ctl.decide(46, obs, status, []))

    def test_unconfirmed_request_and_skips_do_not_advance_history(self):
        ctl = Controller("fixed", self.junction)
        obs, status = self.inputs()
        for s in obs["samples"]:
            if ".N." in s["lane_id"]:
                s["exit_free_m"] = 0
        self.assertEqual(ctl.decide(2, obs, status, [])["phase"], "J01.PE")
        self.assertIsNone(ctl.decide(2, obs, status, []))
        for tick in (3, 4):
            cmd = ctl.decide(tick, *self.inputs(tick), [])
            self.assertEqual((cmd["phase"], cmd["command_id"]), ("J01.PN", f"J01_{tick}"))

    def test_confirmed_cycle_and_wrap(self):
        for policy in ("fixed", "adaptive_v1"):
            ctl = Controller(policy, self.junction)
            tick = 2
            for i, road in enumerate("NESWN"):
                obs, status = self.inputs(tick)
                status["plan"].update(epoch=3*i, since=tick-2, until=tick,
                                      cause="clearance" if i else "startup")
                cmd = ctl.decide(tick, obs, status, [])
                self.assertEqual(cmd["phase"], f"J01.P{road}")
                obs, status = self.inputs(tick+1, 2)
                start = 3 * c.ROADS.index(road)
                status["plan"].update(epoch=3*i+1, since=tick, until=tick+cmd["duration_s"],
                                      phase=cmd["phase"], ack_id=cmd["command_id"],
                                      signals="r"*start + "GGG" + "r"*(9-start))
                self.assertIsNone(ctl.decide(tick+1, obs, status, []))
                tick += cmd["duration_s"] + c.YELLOW_S + c.ALL_RED_S

    def test_recorded_clearance_and_no_extension_or_preemption(self):
        for policy in ("fixed", "adaptive_v1"):
            ctl = Controller(policy, self.junction)
            for tick in range(1, 18):
                frame = self.frames[tick-1]
                cmd = ctl.decide(tick, frame["observations"][0], frame["statuses"][0], [])
                if tick in (2, 17):
                    self.assertEqual(cmd["phase"], "J01.PN" if tick == 2 else "J01.PE")
                else:
                    self.assertIsNone(cmd, tick)

    def test_confirmed_phase_overrides_request_even_if_only_yellow_observed(self):
        ctl = Controller("fixed", self.junction)
        self.assertEqual(ctl.decide(2, *self.inputs(), [])["phase"], "J01.PN")
        obs, status = self.inputs(13, 12)
        status["plan"].update(phase="J01.PS", signals="rrrrrryyyrrr")
        self.assertIsNone(ctl.decide(13, obs, status, []))
        self.assertEqual(ctl.decide(17, *self.inputs(17, 16), [])["phase"], "J01.PW")

    def test_both_baselines_ignore_ambulance_priority(self):
        for policy in ("fixed", "adaptive_v1"):
            ctl = Controller(policy, self.junction)
            obs, status = self.inputs(45)
            self.queues(obs, "E", [0, 1, 0])
            self.assertEqual(ctl.decide(45, obs, status, [self.events[1]])["phase"], "J01.PN")

    def test_stale_future_unscoped_and_malformed_inputs(self):
        for policy in ("fixed", "adaptive_v1"):
            ctl = Controller(policy, self.junction)
            obs, status = self.inputs()
            for change in [dict(tick=0), dict(tick=2), dict(run_id=self.run[:-1]+"d"),
                           dict(junction_id="J02"), dict(v=1), dict(extra=1)]:
                self.assertIsNone(ctl.decide(2, dict(obs, **change), status, []))
                self.assertIsNone(ctl.decide(2, obs, dict(status, **change), []))
            for tick in (0, -1, True, 2.0, c.MAX_INT+1):
                self.assertIsNone(ctl.decide(tick, obs, status, []))
            self.assertIsNone(ctl.decide(2, dict(obs, samples=[]), status, []))
            self.assertIsNone(ctl.decide(2, obs, status, [{}]))
            self.assertIsNotNone(ctl.decide(2, obs, status, []))

    def test_fault_red_obeys_updated_release_deadline(self):
        ctl = Controller("fixed", self.junction)
        for tick, deadline in [(6, 8), (7, 9), (8, 9), (9, 9)]:
            obs, status = self.inputs(tick)
            status["plan"].update(epoch=2, since=5, until=deadline, cause="fault")
            status["health"] = "offline" if tick < 8 else "ok"
            cmd = ctl.decide(tick, obs, status, [])
            self.assertEqual(cmd is not None, tick == 9)

    def test_inconsistent_epoch_cannot_replace_confirmed_phase(self):
        ctl = Controller("fixed", self.junction)
        self.assertIsNone(ctl.decide(3, *self.inputs(3, 2), []))
        obs, status = self.inputs(4, 3)
        status["plan"].update(phase="J01.PS", signals="rrrrrrGGGrrr")
        self.assertIsNone(ctl.decide(4, obs, status, []))
        self.assertEqual(ctl.decide(17, *self.inputs(17, 16), [])["phase"], "J01.PE")

    def test_epoch_regression_and_out_of_order_status(self):
        ctl = Controller("fixed", self.junction)
        self.assertIsNotNone(ctl.decide(17, *self.inputs(17, 16), []))
        self.assertIsNone(ctl.decide(2, *self.inputs(), []))
        self.assertIsNone(ctl.decide(18, *self.inputs(18), []))

    def test_state_is_scoped_to_junction_and_run(self):
        first = Controller("fixed", self.junction)
        second = Controller("fixed", at_junction(self.junction, "J02"))
        self.assertIsNone(first.decide(3, *self.inputs(3, 2), []))
        self.assertEqual(first.decide(17, *self.inputs(17, 16), [])["phase"], "J01.PE")
        self.assertIsNone(second.decide(17, *self.inputs(17, 16), []))
        args = self.inputs(17, 16, "J02")
        original = deepcopy(args)
        cmd = second.decide(17, *args, [self.events[5]])
        self.assertEqual((cmd["phase"], cmd["command_id"]), ("J02.PN", "J02_17"))
        self.assertEqual(args, original)
        obs, status = self.inputs()
        obs["run_id"] = status["run_id"] = self.run[:-1]+"d"
        self.assertEqual(first.decide(2, obs, status, [])["phase"], "J01.PN")
