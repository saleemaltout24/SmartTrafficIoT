import unittest

from tests.v2.foundation.fakes import fixture
from v2.iot import Actuator
from v2.shared import ports


class NormalCycle(unittest.TestCase):
    def setUp(self):
        self.junction = fixture("map")["junctions"][0]
        self.run_id = fixture("spec")["run_id"]
        self.all = [link["id"] for link in self.junction["links"]]
        self.start = fixture("commands")[0]
        self.actuator = Actuator(self.junction, self.run_id)

    def step(self, tick, command=None, *, enabled=True, fresh=True, eligible=None):
        return self.actuator.advance(tick, enabled, fresh,
                                     self.all if eligible is None else eligible, command)

    def test_port(self):
        self.assertIsInstance(self.actuator, ports.Actuator)

    def test_fixture_trace(self):
        commands = {x["tick"]: x for x in fixture("commands")}
        for frame in fixture("frames"):
            tick = frame["tick"]
            with self.subTest(tick=tick):
                plan = self.step(tick, commands.get(tick), fresh=tick > 0)
                self.assertEqual(plan, frame["statuses"][0]["plan"])

    def test_rejected_start_stays_red(self):
        cases = {
            "stale": dict(fresh=False),
            "disabled": dict(enabled=False),
            "nothing eligible": dict(eligible=[]),
            "wrong epoch": dict(change={"epoch": 1}),
            "foreign run": dict(change={"run_id": "87654321-1234-4234-8234-123456789abc"}),
        }
        for name, case in cases.items():
            with self.subTest(name):
                self.actuator = Actuator(self.junction, self.run_id)
                self.step(0)
                self.step(1)
                command = dict(self.start, **case.pop("change", {}))
                self.assertEqual(self.step(2, command, **case)["state"], "red")

    def test_deadline_and_early_end_rejected(self):
        self.step(0)
        self.step(1)
        self.step(2, self.start)
        for tick in range(3, 11):
            self.step(tick)
        early = dict(fixture("commands")[1], tick=11, command_id="J01_11")
        self.assertEqual(self.step(11, early)["state"], "green")
        plan = self.step(12)
        self.assertEqual((plan["state"], plan["cause"]), ("yellow", "deadline"))

    def test_ticks_must_be_consecutive(self):
        self.step(0)
        for tick in (0, 2):
            with self.subTest(tick=tick), self.assertRaises(ValueError):
                self.step(tick)
