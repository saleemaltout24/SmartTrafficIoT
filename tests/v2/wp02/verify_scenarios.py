"""Headless WP-02 acceptance checks. Run with python -m tests.v2.wp02.verify_scenarios."""
import hashlib
import json
import unittest
from uuid import uuid4
from xml.etree import ElementTree as ET

from tests.v2.foundation.fakes import fixture
from tests.v2.wp02.test_incidents import _probe_plan
from v2.shared import config, types
from v2.shared.validation import decode, fresh_observation, matches
from v2.simulation import Engine
from v2.simulation.network import JUNCTION, NETWORK_DIR


class ScenarioChecks(unittest.TestCase):
    """Use a test signal trace, independent of MQTT and policy benchmarking."""

    def run_case(self, engine, demand_id, entry):
        spec = types.Spec(run_id=str(uuid4()), scenario=entry["scenario"], seed=entry["seed"],
                          policy="fixed", horizon=config.HORIZON, network_id="single",
                          demand_id=demand_id, schedule=entry["schedule"])
        due = [types.Event(**request, state="scheduled", activated=None, resolved=None, reason=None)
               for request in spec["schedule"]]
        routes = ET.parse(NETWORK_DIR.parent / entry["directory"] / "demand.rou.xml")
        expected = {v.get("id"): int(v.get("depart")) for v in routes.findall("vehicle")}
        digest = hashlib.sha256()
        self.assertEqual(engine.reset(spec), fixture("map"))
        for tick in range(config.HORIZON):
            events = engine.events(tick, due if tick == 0 else [])
            closed = spec["scenario"] == "blockage" and 45 <= tick < 105
            self.assertEqual(any(e["kind"] == "blockage" and e["state"] == "active"
                                 for e in events), closed)
            plan = _probe_plan(tick, closed)
            result = engine.step(tick, [plan.copy()])
            self.assertEqual(result["confirmed"], [plan])
            self.assertTrue(matches(result, types.Result))
            obs, = result["observations"]
            self.assertTrue(fresh_observation(obs, spec["run_id"], JUNCTION, tick + 1))
            header = dict(v=config.SCHEMA_VERSION, run_id=spec["run_id"], junction_id=JUNCTION, tick=tick)
            for topic, data in (("sensors", obs), ("events", dict(**header, events=result["events"]))):
                wire = json.dumps(data, allow_nan=False).encode()
                self.assertEqual(decode(config.topic(spec["run_id"], JUNCTION, topic), wire), data)
            self.assertFalse(engine._connection.simulation.getStartingTeleportIDList())
            self.assertFalse(engine._connection.simulation.getCollidingVehiclesIDList())
            rows = result["outcomes"]
            self.assertEqual([o["id"] for o in rows], sorted(k for k, t in expected.items() if t <= tick))
            self.assertEqual([v["id"] for v in result["vehicles"]],
                             [o["id"] for o in rows if o["entered"] is not None and o["arrived"] is None])
            for row in rows:
                self.assertEqual(row["scheduled"], expected[row["id"]])
                times = [row[key] for key in ("scheduled", "entered", "passed", "arrived")]
                self.assertEqual(times, sorted(times, key=lambda t: config.HORIZON + 1 if t is None else t))
            # The run UUID changes on replay. Compare the remaining data for every tick.
            normalized = result | {"observations": [obs | {"run_id": ""}]}
            digest.update(json.dumps(normalized, sort_keys=True).encode())

        self.assertEqual([e["event_id"] for e in result["events"]], [e["event_id"] for e in due])
        for event in result["events"]:
            if event["kind"] == "blockage":
                self.assertEqual((event["state"], event["resolved"]), ("cleared", 105))
            else:
                emergency, = [row for row in rows if row["id"] == event["vehicle_id"]]
                if emergency["passed"] is None:
                    self.assertEqual(event["state"], "expired")
                else:
                    self.assertEqual((event["state"], event["resolved"]), ("passed", emergency["passed"]))
        counts = [sum(row[key] is not None for row in rows) for key in ("entered", "passed", "arrived")]
        print(demand_id, len(rows), *counts, [e["state"] for e in result["events"]], flush=True)
        return digest.digest()

    def test_all_inputs_and_repeatability(self):
        demands = json.loads((NETWORK_DIR.parent / "manifest.json").read_bytes())["demands"]
        self.assertEqual(len(demands), 15)
        engine = Engine()
        self.addCleanup(engine.close)
        hashes = {}
        print("Demand ID | scheduled | entered | passed | arrived | events", flush=True)
        for name, entry in demands.items():
            with self.subTest(demand=name):
                hashes[name] = self.run_case(engine, name, entry)
        name = "ambulance_42"
        if name in hashes:
            self.assertEqual(self.run_case(engine, name, demands[name]), hashes[name])


if __name__ == "__main__":
    unittest.main()
