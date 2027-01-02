from copy import deepcopy
import unittest

from tests.v2.foundation.fakes import fixture
from v2.iot import Actuator
from v2.shared.validation import validate
from v2.shared import config as c

RUN = fixture("spec")["run_id"]
JUNCTION = fixture("map")["junctions"][0]
ALL = [link["id"] for link in JUNCTION["links"]]


def command(tick, action="start", road="N", epoch=0, duration=None):
    if duration is None:
        duration = 10 if action == "start" else 0
    return dict(v=2, run_id=RUN, junction_id="J01", tick=tick, command_id=f"J01_{tick}",
                epoch=epoch, action=action, phase=f"J01.P{road}", duration_s=duration)


class Safety(unittest.TestCase):
    def setUp(self):
        self.actuator = Actuator(JUNCTION, RUN)
        self.tick = 0
        self.plan = None

    def step(self, cmd=None, *, enabled=True, fresh=True, eligible=ALL):
        tick = self.tick
        self.plan = self.actuator.advance(tick, enabled, fresh, list(eligible), cmd)
        status = dict(v=2, run_id=RUN, junction_id="J01", tick=tick,
                      health="ok", plan=self.plan)
        self.assertTrue(validate(c.topic(RUN, "J01", "status"), status), self.plan)
        self.tick += 1
        return self.plan

    def green(self, road="N", duration=10, eligible=ALL):
        self.step()
        self.step()
        return self.step(command(2, road=road, duration=duration), eligible=eligible)

    def until(self, tick, **kwargs):
        while self.tick < tick:
            self.step(**kwargs)

    def assert_state(self, state, cause):
        self.assertEqual((self.plan["state"], self.plan["cause"]), (state, cause))

    def test_every_phase_pair_clears_first(self):
        for first in c.ROADS:
            for second in c.ROADS:
                with self.subTest(first=first, second=second):
                    self.setUp()
                    self.green(first)
                    # A start during green has no effect, whatever the phase.
                    self.step(command(3, road=second, epoch=1))
                    self.assertEqual(self.plan["phase"], f"J01.P{first}")
                    self.until(12)
                    for tick in range(12, 17):
                        self.step(command(tick, road=second, epoch=self.plan["epoch"]))
                        self.assertNotIn("G", self.plan["signals"])
                    self.step(command(17, road=second, epoch=3))
                    self.assertEqual(self.plan["phase"], f"J01.P{second}")
                    road = c.ROADS.index(second)
                    self.assertEqual({i // 3 for i, s in enumerate(self.plan["signals"])
                                      if s == "G"}, {road})

    def test_partial_mask(self):
        self.green(eligible=["J01.N.T"])
        self.assertEqual(self.plan["signals"], "rGr" + "r" * 9)
        self.step()  # reopening never adds movements during green
        self.assertEqual(self.plan["signals"], "rGr" + "r" * 9)

    def test_end_needs_minimum(self):
        self.green(duration=20)
        self.until(11)
        self.step(command(11, "end", epoch=1))
        self.assert_state("green", "start")
        self.step(command(12, "end", epoch=1))
        self.assert_state("yellow", "end")

    def test_extensions_stop_at_forty(self):
        self.green()
        self.until(12)
        for tick in range(12, 42):
            self.step(command(tick, "extend", epoch=1))
            self.assert_state("green", "start")
        self.assertEqual((self.plan["since"], self.plan["until"]), (2, 42))
        self.step(command(42, "extend", epoch=1))
        self.assert_state("yellow", "deadline")

    def test_invalid_commands_have_no_effect(self):
        good = command(2)
        bad = [dict(good, tick=1, command_id="J01_1"), dict(good, tick=3, command_id="J01_3"),
               dict(good, command_id="J01_1"), dict(good, epoch=1),
               dict(good, epoch=False), dict(good, phase="J02.PN"), dict(good, extra=1),
               dict(good, action="skip"), dict(good, duration_s=9),
               dict(good, duration_s=41), command(2, "end"), command(2, "extend"), {}]
        for item in bad:
            with self.subTest(item=item):
                self.setUp()
                self.step()
                self.step()
                self.assertEqual(self.step(item)["state"], "red")

    def test_no_start_before_red_release(self):
        self.step()
        self.assertEqual(self.step(command(1))["state"], "red")

    def test_closure_overrides_minimum(self):
        self.green()
        self.step(eligible=[m for m in ALL if m != "J01.N.L"])
        self.assert_state("yellow", "ineligible")
        self.assertEqual(self.plan["signals"], "yyy" + "r" * 9)

    def test_stale_finishes_minimum_then_clears(self):
        self.green(duration=30)
        self.until(12, fresh=False)
        self.assert_state("green", "start")
        self.step(fresh=False)
        self.assert_state("yellow", "stale")

    def test_stale_recovery_before_minimum(self):
        self.green(duration=30)
        self.until(8, fresh=False)
        self.until(13)
        self.assert_state("green", "start")

    def test_fault_forces_red_and_holds(self):
        for label, fault_tick in (("green", 5), ("yellow", 13), ("red", 16)):
            with self.subTest(label):
                self.setUp()
                self.green()
                self.until(fault_tick)
                before = self.plan
                self.step(enabled=False)
                self.assertEqual(self.plan["signals"], "r" * 12)
                self.assertEqual(self.plan["until"], fault_tick + 3)
                if before["state"] == "red":
                    self.assertEqual(self.plan["since"], before["since"])
                else:
                    self.assert_state("red", "fault")
                epoch = self.plan["epoch"]
                for tick in (fault_tick + 1, fault_tick + 2):
                    self.assertEqual(self.step(command(tick, epoch=epoch))["state"], "red")
                self.step(command(fault_tick + 3, epoch=epoch))
                self.assert_state("green", "start")

    def test_repeated_fault_moves_deadline(self):
        self.green()
        self.until(6, enabled=False)
        self.assertEqual((self.plan["since"], self.plan["until"], self.plan["epoch"]), (3, 8, 2))

    def test_unknown_movement_is_a_fault(self):
        self.green()
        self.step(eligible=ALL + ["J02.N.T"])
        self.assert_state("red", "fault")

    def test_conflicting_matrix_never_lights(self):
        junction = dict(JUNCTION, conflicts=[[True] * 12 for _ in range(12)])
        with self.assertRaises(ValueError):
            Actuator(junction, RUN)

    def test_runtime_pair_check_still_blocks_conflicts(self):
        # Simulate corruption after successful construction.
        self.actuator._junction["conflicts"][0][1] = True
        self.assertEqual(self.green()["state"], "red")


class ManifestValidation(unittest.TestCase):
    def test_incorrect_movement_mapping(self):
        for field, value in (("id", "J01.E.R"), ("from_lane", "J01.N.in.1"),
                             ("to_lane", "J01.S.out.0"), ("id", "J02.N.R")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                junction = deepcopy(JUNCTION)
                junction["links"][0][field] = value
                Actuator(junction, RUN)

    def test_invalid_indices_including_north_mapped_to_east(self):
        for index in (3, 1, -1, 12, False, 0.0):
            with self.subTest(index=index), self.assertRaises(ValueError):
                junction = deepcopy(JUNCTION)
                junction["links"][0]["index"] = index
                Actuator(junction, RUN)

    def test_wrong_order_missing_or_extra_links_and_lanes(self):
        for key in ("links", "lanes"):
            items = JUNCTION[key]
            for changed in (items[::-1], items[:-1], items + items[:1]):
                with self.subTest(key=key, size=len(changed)), self.assertRaises(ValueError):
                    Actuator(dict(JUNCTION, **{key: changed}), RUN)

    def test_matrix_dimensions_and_cell_types(self):
        rows = JUNCTION["conflicts"]
        for matrix in ([], rows[:-1], rows + rows[:1], [rows[0][:-1]] + rows[1:],
                       [[0] + rows[0][1:]] + rows[1:], None):
            with self.subTest(matrix=matrix), self.assertRaises(ValueError):
                Actuator(dict(JUNCTION, conflicts=matrix), RUN)

    def test_matrix_diagonal_symmetry_and_protected_origins(self):
        for i, k, symmetric in ((0, 0, True), (0, 3, False), (0, 3, True), (0, 1, True)):
            with self.subTest(i=i, k=k, symmetric=symmetric), self.assertRaises(ValueError):
                junction = deepcopy(JUNCTION)
                matrix = junction["conflicts"]
                matrix[i][k] = not matrix[i][k]
                if symmetric:
                    matrix[k][i] = matrix[i][k]
                Actuator(junction, RUN)
