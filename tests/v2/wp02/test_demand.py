"""Verify the packaged demand inputs and exercise them in headless SUMO."""
import json
import random
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from tests.v2.foundation.fakes import fixture
from v2.shared import config
from v2.shared.types import Request
from v2.simulation import demand
from v2.simulation.network import NETWORK_DIR

ROOT = NETWORK_DIR.parent
LINKS = {link["id"]: link for link in fixture("map")["junctions"][0]["links"]}
PROFILES = {
    "low": (0.10,) * 4,
    "balanced": (0.30,) * 4,
    "uneven": (0.80, 0.20, 0.80, 0.20),
    "ambulance": (0.30,) * 4,
    "blockage": (0.30,) * 4,
}
CASES = [(name, seed) for name in PROFILES for seed in (7, 42, 99)]


def expected_departures(scenario, seed):
    # Independent oracle using the contract's literal draw order and thresholds.
    rng = random.Random(seed)
    rows = []
    for second in range(180):
        for arm, probability in zip("NESW", PROFILES[scenario]):
            chance, direction = rng.random(), rng.random()
            if chance < probability:
                lane = int(direction >= 0.2) + int(direction >= 0.8)
                rows.append((second, f"car_{second}_{arm}", "normal",
                             f"J01.{arm}.{'RTL'[lane]}", str(lane)))
    if scenario == "ambulance":
        rows.append((45, "em1", "ambulance", "J01.E.T", "1"))
    return sorted(rows)


class DemandInputs(unittest.TestCase):
    def test_every_departure_and_route_matches_contract(self):
        for name, seed in CASES:
            with self.subTest(scenario=name, seed=seed):
                routes = ET.parse(ROOT / name / str(seed) / "demand.rou.xml")
                self.assertCountEqual([r.get("id") for r in routes.findall("route")], list(LINKS))
                for route in routes.findall("route"):
                    link = LINKS[route.get("id")]
                    edges = [link[key].rsplit(".", 1)[0] for key in ("from_lane", "to_lane")]
                    self.assertEqual(route.get("edges").split(), edges)
                self.assertEqual(routes.find("vType[@id='ambulance']").get("vClass"), "emergency")
                rows = [(int(v.get("depart")), v.get("id"), v.get("type"), v.get("route"),
                         v.get("departLane")) for v in routes.findall("vehicle")]
                self.assertEqual(rows, expected_departures(name, seed))

    def test_manifest_schedules_and_hashes(self):
        manifest = json.loads((ROOT / "manifest.json").read_bytes())
        self.assertEqual(manifest["network_id"], "single")
        demands = manifest["demands"]
        self.assertEqual(set(demands), {f"{name}_{seed}" for name, seed in CASES})
        events = {e["kind"]: {k: e[k] for k in Request.__annotations__}
                  for e in fixture("events") if e["state"] == "scheduled"}
        for name, seed in CASES:
            with self.subTest(scenario=name, seed=seed):
                case = demands[f"{name}_{seed}"]
                self.assertEqual(case["directory"], f"{name}/{seed}")
                self.assertEqual((case["scenario"], case["seed"]), (name, seed))
                self.assertEqual(case["schedule"], [events[name]] if name in events else [])
                directory = ROOT / case["directory"]
                self.assertEqual(case["input_hash"], demand.input_hash(directory))
                cfg = ET.parse(directory / "run.sumocfg")
                self.assertEqual(cfg.find("time/end").get("value"), "180")
                self.assertEqual(cfg.find("time/step-length").get("value"), "1")
                self.assertEqual(cfg.find("random_number/seed").get("value"), str(seed))
                self.assertEqual(cfg.find("processing/time-to-teleport").get("value"), "-1")
        for seed in config.SEEDS:
            self.assertEqual(demands[f"balanced_{seed}"]["input_hash"],
                             demands[f"blockage_{seed}"]["input_hash"])

    def test_rebuild_is_byte_identical(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp)
            demand.build(output)
            self.assertEqual((output / "manifest.json").read_bytes(),
                             (ROOT / "manifest.json").read_bytes())
            for name, seed in CASES:
                for filename in demand.INPUTS:
                    relative = Path(name) / str(seed) / filename
                    self.assertEqual((output / relative).read_bytes(),
                                     (ROOT / relative).read_bytes(), str(relative))

    def test_turn_boundaries_and_invalid_inputs(self):
        self.assertEqual([demand._turn(x) for x in (0, 0.1999, 0.2, 0.7999, 0.8, 0.9999)],
                         list("RRTTLL"))
        for name, seed in (("unknown", 7), ("low", 0), ("uneven", 42.0)):
            with self.assertRaises(ValueError):
                demand.routes(name, seed)


def write_test_signals(path):
    # Test fixture only. The distributed network stays all-red without an actuator.
    additional = ET.Element("additional")
    signals = ET.SubElement(additional, "tlLogic", id="J01", type="static",
                            programID="probe", offset="0")
    for arm in range(4):
        green = "rrr" * arm + "GGG" + "rrr" * (3 - arm)
        for mask, seconds in (("r" * 12, 2), (green, 15), (green.replace("G", "y"), 3)):
            ET.SubElement(signals, "phase", state=mask, duration=str(seconds))
    ET.ElementTree(additional).write(path)


class LiveDemand(unittest.TestCase):
    def test_all_scheduled_vehicles_can_enter_and_reach_their_exits(self):
        with TemporaryDirectory() as tmp:
            probe = Path(tmp) / "signals.add.xml"
            write_test_signals(probe)
            for name, seed in CASES:
                with self.subTest(scenario=name, seed=seed):
                    directory = ROOT / name / str(seed)
                    output = Path(tmp) / f"{name}_{seed}.xml"
                    summary = Path(tmp) / f"{name}_{seed}_summary.xml"
                    # Drain pending insertions after 180 s. This is a route check, not a benchmark.
                    result = subprocess.run([
                        "sumo", "-c", str(directory / "run.sumocfg"), "--no-step-log",
                        "--additional-files", f"{directory / 'detectors.add.xml'},{probe}",
                        "--end", "1200", "--tripinfo-output", str(output),
                        "--summary-output", str(summary),
                        "--collision.action", "warn", "--collision.check-junctions", "true",
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    steps = ET.parse(summary).findall("step")
                    self.assertTrue(steps)
                    for key in ("collisions", "teleports"):
                        self.assertEqual({step.get(key) for step in steps}, {"0"}, key)
                    trips = ET.parse(output).findall("tripinfo")
                    by_id = {trip.get("id"): trip for trip in trips}
                    expected = expected_departures(name, seed)
                    self.assertEqual(len(trips), len(expected))
                    self.assertEqual(set(by_id), {row[1] for row in expected})
                    for second, car, kind, movement, _ in expected:
                        trip = by_id[car]
                        self.assertEqual(trip.get("vType"), kind)
                        scheduled = float(trip.get("depart")) - float(trip.get("departDelay"))
                        self.assertEqual(scheduled, second)
                        link = LINKS[movement]
                        self.assertEqual(trip.get("departLane"), config.sumo_lane(link["from_lane"]))
                        self.assertEqual(trip.get("arrivalLane"), config.sumo_lane(link["to_lane"]))
                        self.assertFalse(trip.get("vaporized"))
