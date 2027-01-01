"""Independent benchmark preparation and reporting tests (no native SUMO)."""

import unittest
import xml.etree.ElementTree as ET
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.v2.foundation import fakes
from v2.backend import Store
from v2.backend.benchmark import (
    INPUTS,
    build_plan,
    collect_report,
    event_schedule,
    expected_demand,
    input_manifest,
    markdown_report,
    paired_deltas,
    preview,
    validate_plan,
    verify_routes,
)
from v2.shared import config as c


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.inputs = self.root / "scenarios"

    def case_files(self, scenario="balanced", seed=42):
        folder = self.inputs / scenario / str(seed)
        folder.mkdir(parents=True, exist_ok=True)
        routes = ET.Element("routes")
        for d in expected_demand(scenario, seed):
            v = ET.SubElement(
                routes,
                "vehicle",
                id=d["id"],
                depart=str(d["scheduled"]),
                departLane=str(d["lane"]),
            )
            ET.SubElement(
                v, "route", edges=f"J01.{d['origin']}.in J01.{d['destination']}.out"
            )
        ET.ElementTree(routes).write(folder / "demand.rou.xml", encoding="utf-8")
        for name in INPUTS:
            if name != "demand.rou.xml":
                (folder / name).write_text(
                    "{}" if name.endswith(".json") else "<test/>", encoding="utf-8"
                )
        return folder

    def test_preview_counts_and_repeatability(self):
        full = preview()
        pilot = preview(True)
        self.assertEqual(
            (full["runs"], full["logical_seconds"], len(full["cases"])), (45, 8100, 15)
        )
        self.assertEqual(
            (pilot["runs"], pilot["logical_seconds"], pilot["cases"][0]["scheduled"]),
            (3, 540, 206),
        )
        balanced = expected_demand("balanced", 42)
        self.assertEqual(balanced, expected_demand("balanced", 42))
        self.assertEqual(balanced, expected_demand("blockage", 42))
        self.assertEqual(
            [r for r in expected_demand("ambulance", 42) if r["id"] != "em1"], balanced
        )
        self.assertEqual(len(expected_demand("ambulance", 42)), 207)
        self.assertEqual(event_schedule("blockage")[0]["end"], 105)
        self.assertNotEqual(expected_demand("balanced", 7), balanced)

    def test_hash_uses_relative_names_lengths_and_exact_bytes(self):
        folder = self.case_files()
        manifest = input_manifest(folder)
        digest = sha256()
        for name in sorted(INPUTS):
            name_bytes = name.encode()
            data = (folder / name).read_bytes()
            digest.update(
                len(name_bytes).to_bytes(8, "big")
                + name_bytes
                + len(data).to_bytes(8, "big")
                + data
            )
        self.assertEqual(manifest["input_hash"], digest.hexdigest())
        self.assertEqual(len(manifest["files"]), 5)
        (folder / "timing.json").write_bytes(b'{"changed":1}')
        self.assertNotEqual(
            input_manifest(folder)["input_hash"], manifest["input_hash"]
        )
        (folder / "timing.json").unlink()
        with self.assertRaisesRegex(ValueError, "Missing WP-02 input"):
            input_manifest(folder)

    def test_route_input_rejects_wrong_departure_or_route(self):
        folder = self.case_files()
        verify_routes(folder, "balanced", 42)
        path = folder / "demand.rou.xml"
        tree = ET.parse(path)
        tree.getroot().find("vehicle").set("depart", "999")
        tree.write(path, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "departure mismatch"):
            verify_routes(folder, "balanced", 42)
        folder = self.case_files()
        tree = ET.parse(path)
        tree.getroot().find("vehicle/route").set("edges", "wrong edge")
        tree.write(path, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "wrong route"):
            verify_routes(folder, "balanced", 42)

    def test_forbids_blue_light_signal_bypass(self):
        folder = self.case_files("ambulance", 42)
        path = folder / "run.sumocfg"
        path.write_text(
            '<configuration><device.bluelight.probability value="1"/></configuration>',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Blue-light"):
            verify_routes(folder, "ambulance", 42)

    def test_pilot_plan_has_distinct_ids_same_inputs_and_scope(self):
        self.case_files()
        plan = build_plan(self.inputs, "integrated-test-revision", pilot=True)
        validate_plan(plan)
        entries = plan["entries"]
        self.assertEqual(len(entries), 3)
        self.assertEqual(len({row["spec"]["run_id"] for row in entries}), 3)
        self.assertEqual(len({row["input_hash"] for row in entries}), 1)
        self.assertEqual([row["spec"]["policy"] for row in entries], list(c.POLICIES))
        malformed = deepcopy(plan)
        malformed["entries"][1]["input_hash"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "Different input hashes"):
            validate_plan(malformed)

    def test_missing_runs_have_no_fabricated_results(self):
        self.case_files()
        plan = build_plan(self.inputs, "synthetic", pilot=True)
        path = str(self.root / "partial.sqlite3")
        store = Store(path)
        try:
            spec = plan["entries"][0]["spec"]
            info = dict(
                fakes.fixture("run"),
                spec=spec,
                state="running",
                ended_at=None,
                revision="synthetic",
                input_hash=plan["entries"][0]["input_hash"],
            )
            store.start(info, fakes.fixture("map"))
            report = collect_report(path, plan)
            self.assertEqual(
                (
                    report["paired_runs"],
                    report["expected_runs"],
                    len(report["excluded_runs"]),
                ),
                (0, 3, 3),
            )
            self.assertEqual(report["comparisons"], [])
            self.assertEqual(report["incomplete_trios"][0]["valid_runs"], 0)
            self.assertIn("Missing runs are not zero", markdown_report(report))
        finally:
            store.close()

    def test_report_delta_marks_worse_and_preserves_null(self):
        comparison = fakes.fixture("comparison")
        comparison["rows"][2]["mean_wait_s"] = 3
        delta = paired_deltas(comparison)[0]
        self.assertEqual(delta["v2_minus_baseline"]["mean_wait_s"], 1)
        self.assertIn("mean_wait_s", delta["unfavorable_metrics"])
        self.assertIsNone(delta["v2_minus_baseline"]["ambulance_delay_s"])

    def test_complete_synthetic_pilot_reports_actual_insertion_coverage(self):
        """These scripted red-only frames test the reporter, not a traffic policy."""
        self.case_files()
        plan = build_plan(self.inputs, "synthetic", pilot=True)
        path = str(self.root / "pilot.sqlite3")
        store = Store(path)
        try:
            for entry in plan["entries"]:
                spec = entry["spec"]
                run_id = spec["run_id"]
                info = dict(
                    fakes.fixture("run"),
                    spec=spec,
                    state="running",
                    ended_at=None,
                    revision="synthetic",
                    input_hash=entry["input_hash"],
                )
                store.start(info, fakes.fixture("map"))
                demand = expected_demand("balanced", 42)
                frame0 = fakes.fixture("frames")[0]
                for tick in range(c.HORIZON):
                    f = deepcopy(frame0)
                    f.update(
                        run_id=run_id,
                        tick=tick,
                        time_s=tick + 1,
                        vehicles=[],
                        outcomes=[],
                    )
                    for status in f["statuses"]:
                        status.update(
                            run_id=run_id,
                            tick=tick,
                            health="warming" if tick == 0 else "ok",
                        )
                    for observation in f["observations"]:
                        observation.update(run_id=run_id, tick=tick)
                        for sample in observation["samples"]:
                            sample.update(queue=0, count=0, speed_mps=0, wait_s=0)
                    f["outcomes"] = sorted(
                        [
                            dict(
                                id=d["id"],
                                kind=d["kind"],
                                origin=d["origin"],
                                junction_id="J01",
                                scheduled=d["scheduled"],
                                entered=None,
                                passed=None,
                                arrived=None,
                                wait_s=0,
                            )
                            for d in demand
                            if d["scheduled"] <= tick
                        ],
                        key=lambda o: o["id"],
                    )
                    store.write(f)
                store.finish(
                    dict(info, state="finished", ended_at="2027-01-01T00:03:00.000Z")
                )
            report = collect_report(path, plan)
            self.assertEqual(
                (
                    report["paired_runs"],
                    report["complete_trios"],
                    report["excluded_runs"],
                ),
                (3, 1, []),
            )
            for row in report["comparisons"][0]["comparison"]["rows"]:
                self.assertEqual(
                    (row["scheduled"], row["inserted"], row["pending"], row["arrived"]),
                    (206, 0, 206, 0),
                )
                self.assertIsNone(row["mean_wait_s"])
            self.assertIn("Paired coverage: **3/3 runs**", markdown_report(report))
        finally:
            store.close()
