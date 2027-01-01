"""Paired-run comparisons and hand-computed performance metrics."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from tests.v2.foundation import fakes
from v2.backend import Api, Store, compare
from v2.backend.evaluation import metrics_for_run
from v2.shared import config as c


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "results.sqlite3")
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.info = fakes.fixture("run")
        self.network = fakes.fixture("map")
        self.frames = fakes.fixture("frames")
        self.expected = fakes.fixture("comparison")

    def trace(self, policy, run_id, *, seed=42):
        info = deepcopy(self.info)
        info["spec"].update(
            policy=policy, run_id=run_id, seed=seed, demand_id=f"balanced_{seed}"
        )
        frames = deepcopy(self.frames)
        for frame in frames:
            frame["run_id"] = run_id
            for record in frame["statuses"] + frame["observations"]:
                record["run_id"] = run_id
        return info, frames

    def persist(self, info, frames, network=None, *, finish=True):
        self.store.start(
            dict(info, state="running", ended_at=None, reason=None),
            network or self.network,
        )
        for frame in frames:
            self.store.write(frame)
        if finish:
            self.store.finish(info)
        return info["spec"]["run_id"]

    def trio(self, mutate=None):
        run_ids = []
        for row in self.expected["rows"]:
            info, frames = self.trace(row["policy"], row["run_id"])
            network = deepcopy(self.network)
            if mutate:
                mutate(info, frames, network)
            run_ids.append(self.persist(info, frames, network))
        return run_ids

    def test_fixture_metrics_exact(self):
        self.assertEqual(
            metrics_for_run(self.info, self.network, self.frames),
            self.expected["rows"][-1],
        )

    def test_complete_trio_matches_fixture_and_policy_order(self):
        ids = self.trio()
        self.assertEqual(compare(self.path, list(reversed(ids))), self.expected)

    def test_actual_api_uses_evaluator_not_mock(self):
        ids = self.trio()
        # The API lifecycle needs an active run, while the compared trio is terminal.
        active, _frames = self.trace("fixed", "12345678-1234-4234-8234-123456789aad")
        self.persist(active, [], finish=False)
        api = Api()
        self.addCleanup(api.close)
        with TestClient(api._prepare(self.path, active["spec"]["run_id"])) as client:
            result = client.post(c.API_PREFIX + "/comparisons", json={"run_ids": ids})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), self.expected)

    def test_multi_seed_sorted_rows(self):
        ids = self.trio()
        for suffix, policy in zip("def", c.POLICIES):
            info, frames = self.trace(
                policy, "12345678-1234-4234-8234-123456789ab" + suffix, seed=7
            )
            info["input_hash"] = "1" * 64
            ids.append(self.persist(info, frames))
        result = compare(self.path, list(reversed(ids)))
        self.assertEqual(result["seeds"], [7, 42])
        self.assertEqual(
            [(r["seed"], r["policy"]) for r in result["rows"]],
            [(seed, p) for seed in (7, 42) for p in c.POLICIES],
        )

    def test_pending_age_and_unfinished_included(self):
        frames = deepcopy(self.frames)
        for f in frames[4:]:
            f["outcomes"].append(
                dict(
                    id="pending",
                    kind="normal",
                    origin="W",
                    junction_id="J01",
                    scheduled=4,
                    entered=None,
                    passed=None,
                    arrived=None,
                    wait_s=0,
                )
            )
        result = metrics_for_run(self.info, self.network, frames)
        self.assertEqual(
            (
                result["scheduled"],
                result["pending"],
                result["unfinished"],
                result["unfinished_wait_s"],
            ),
            (3, 1, 2, 22),
        )
        self.assertEqual(result["mean_wait_s"], 2)

    def test_insertion_differences_are_not_mistaken_for_unfair_demand(self):
        def mutate(info, frames, network):
            if info["spec"]["policy"] != "fixed":
                return
            for frame in frames:
                frame["vehicles"] = [v for v in frame["vehicles"] if v["id"] != "carE"]
                for o in frame["outcomes"]:
                    if o["id"] == "carE":
                        o.update(entered=None, wait_s=0)
                for sample in frame["observations"][0]["samples"]:
                    if sample["lane_id"] == "J01.E.in.1":
                        sample.update(queue=0, count=0, speed_mps=0, wait_s=0)

        result = compare(self.path, self.trio(mutate))
        fixed = result["rows"][0]
        self.assertEqual(
            (
                fixed["scheduled"],
                fixed["inserted"],
                fixed["pending"],
                fixed["unfinished_wait_s"],
            ),
            (2, 1, 1, 8),
        )
        self.assertEqual(result["rows"][2]["inserted"], 2)

    def test_null_metrics_when_no_applicable_vehicles(self):
        frames = deepcopy(self.frames)
        for f in frames:
            f["vehicles"] = []
            f["outcomes"] = []
            for sample in f["observations"][0]["samples"]:
                sample.update(count=0, queue=0, speed_mps=0, wait_s=0)
        m = metrics_for_run(self.info, self.network, frames)
        self.assertEqual(m["throughput_per_min"], 0)
        self.assertEqual(m["wasted_green_s"], 11)
        for key in (
            "mean_travel_s",
            "mean_wait_s",
            "fairness_gap_s",
            "ambulance_delay_s",
            "normal_wait_s",
            "recovery_s",
        ):
            self.assertIsNone(m[key])
        self.assertEqual(m["road_wait_s"], dict.fromkeys(c.ROADS))

    def event_trace(self, kind):
        info = deepcopy(self.info)
        frames = deepcopy(self.frames)
        if kind == "passed":
            request = dict(
                event_id="amb1",
                junction_id="J01",
                kind="ambulance",
                at=0,
                end=18,
                lane_id="J01.N.in.1",
                vehicle_id="carN",
            )
            for frame in frames:
                for v in frame["vehicles"] + frame["outcomes"]:
                    if v["id"] == "carN":
                        v["kind"] = "ambulance"
                frame["events"] = [
                    dict(
                        request,
                        state="active" if frame["tick"] < 2 else "passed",
                        activated=0,
                        resolved=None if frame["tick"] < 2 else 3,
                        reason=None,
                    )
                ]
        elif kind == "expired":
            request = dict(
                event_id="amb1",
                junction_id="J01",
                kind="ambulance",
                at=10,
                end=18,
                lane_id="J01.E.in.1",
                vehicle_id="carE",
            )
            for frame in frames:
                tick = frame["tick"]
                for v in frame["vehicles"] + frame["outcomes"]:
                    if v["id"] == "carE":
                        v["kind"] = "ambulance"
                frame["events"] = [
                    dict(
                        request,
                        state="scheduled"
                        if tick < 10
                        else "active"
                        if tick < 17
                        else "expired",
                        activated=None if tick < 10 else 10,
                        resolved=18 if tick == 17 else None,
                        reason=None,
                    )
                ]
        else:
            request = dict(
                event_id="block1",
                junction_id="J01",
                kind="blockage",
                at=6,
                end=10,
                lane_id="J01.E.in.0",
                vehicle_id=None,
            )
            for frame in frames:
                tick = frame["tick"]
                frame["events"] = [
                    dict(
                        request,
                        state="scheduled"
                        if tick < 6
                        else "active"
                        if tick < 10
                        else "cleared",
                        activated=None if tick < 6 else 6,
                        resolved=10 if tick >= 10 else None,
                        reason=None,
                    )
                ]
        info["spec"].update(
            scenario=request["kind"],
            demand_id=f"{request['kind']}_42",
            schedule=[request],
        )
        return info, frames

    def test_ambulance_passage_delay_and_recovery(self):
        info, frames = self.event_trace("passed")
        m = metrics_for_run(info, self.network, frames)
        self.assertEqual(
            (m["ambulance_delay_s"], m["recovery_s"], m["normal_wait_s"]), (3, 14, 8)
        )

    def test_expired_ambulance_reports_null_not_zero(self):
        info, frames = self.event_trace("expired")
        m = metrics_for_run(info, self.network, frames)
        self.assertIsNone(m["ambulance_delay_s"])
        self.assertIsNone(m["recovery_s"])
        self.assertEqual(m["normal_wait_s"], 2)

    def test_blockage_recovery(self):
        info, frames = self.event_trace("blockage")
        m = metrics_for_run(info, self.network, frames)
        self.assertEqual(m["recovery_s"], 7)
        self.assertIsNone(m["ambulance_delay_s"])

    def test_rejects_degraded_missing_ticks_and_unsafe_transition(self):
        for name, mutate in (
            ("degraded", lambda f: f[1]["statuses"][0].update(health="timeout")),
            ("gap", lambda f: f.pop(3)),
            (
                "unsafe",
                lambda f: f[13]["statuses"][0]["plan"].update(
                    state="red",
                    phase=None,
                    since=13,
                    until=15,
                    signals="r" * 12,
                    cause="clearance",
                    ack_id=None,
                ),
            ),
        ):
            frames = deepcopy(self.frames)
            mutate(frames)
            with self.subTest(name=name), self.assertRaises(ValueError):
                metrics_for_run(self.info, self.network, frames)

    def test_rejects_different_paired_input_hash(self):
        def mutate(info, frames, network):
            if info["spec"]["policy"] == "fixed":
                info["input_hash"] = "1" * 64

        with self.assertRaisesRegex(ValueError, "different inputs"):
            compare(self.path, self.trio(mutate))

    def test_rejects_geometry_difference_even_with_same_network_id(self):
        def mutate(info, frames, network):
            if info["spec"]["policy"] == "fixed":
                network["junctions"][0]["lanes"][0]["width_m"] += 0.2

        with self.assertRaisesRegex(ValueError, "geometry"):
            compare(self.path, self.trio(mutate))

    def test_rejects_interactive_event_in_benchmark(self):
        frames = deepcopy(self.frames)
        request = dict(
            event_id="interactive",
            junction_id="J01",
            kind="blockage",
            at=3,
            end=5,
            lane_id="J01.E.in.0",
            vehicle_id=None,
        )
        for f in frames:
            f["events"] = [
                dict(
                    request,
                    state="scheduled"
                    if f["tick"] < 3
                    else "active"
                    if f["tick"] < 5
                    else "cleared",
                    activated=None if f["tick"] < 3 else 3,
                    resolved=None if f["tick"] < 5 else 5,
                    reason=None,
                )
            ]
        with self.assertRaisesRegex(ValueError, "Interactive"):
            metrics_for_run(self.info, self.network, frames)

    def test_rejects_different_intended_demand_even_if_hash_matches(self):
        def mutate(info, frames, network):
            if info["spec"]["policy"] != "fixed":
                return
            for f in frames[4:]:
                f["outcomes"].append(
                    dict(
                        id="pending",
                        kind="normal",
                        origin="W",
                        junction_id="J01",
                        scheduled=4,
                        entered=None,
                        passed=None,
                        arrived=None,
                        wait_s=0,
                    )
                )

        with self.assertRaisesRegex(ValueError, "different inputs"):
            compare(self.path, self.trio(mutate))

    def test_rejects_incomplete_and_duplicate_trios(self):
        ids = self.trio()
        for selection in (ids[:2], [ids[0], ids[0], ids[1]]):
            with self.assertRaises(ValueError):
                compare(self.path, selection)
        with self.assertRaises(KeyError):
            compare(self.path, [ids[0], ids[1], "12345678-1234-4234-8234-123456789aad"])

    def test_unfinished_run_rejected(self):
        ids = []
        for row in self.expected["rows"]:
            info, frames = self.trace(row["policy"], row["run_id"])
            ids.append(self.persist(info, frames[:1], finish=row["policy"] != "fixed"))
        with self.assertRaises(ValueError):
            compare(self.path, ids)
