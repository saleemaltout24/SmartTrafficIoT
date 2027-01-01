"""Coordinator-facing tests with fault injection and a separate native replay."""
import unittest
from unittest.mock import Mock, patch

import traci.constants as tc

from tests.v2.foundation.fakes import fixture
from v2.shared import config, ports, types
from v2.shared.validation import matches, validate
from v2.simulation import Engine
from v2.simulation.network import ALL_RED, JUNCTION

FRAMES = fixture("frames")


def plan(tick):
    return FRAMES[tick]["statuses"][0]["plan"].copy()


def fake_connection():
    client = Mock()
    client.getVersion.return_value = (21, f"SUMO {config.SUMO_VERSION}")
    client.simulation.getDeltaT.return_value = 1
    client.simulation.getTime.return_value = 0
    client.simulation.getDepartedIDList.return_value = ()
    client.simulation.getArrivedIDList.return_value = ()
    client.vehicle.getAllSubscriptionResults.return_value = {}
    client.lanearea.getLaneID.side_effect = config.sumo_lane
    client.lanearea.getAllSubscriptionResults.return_value = {
        source: {tc.LAST_STEP_VEHICLE_ID_LIST: ()} for _, source, _ in config.links(JUNCTION)}
    tls = client.trafficlight
    tls.getIDList.return_value = (JUNCTION,)
    tls.getControlledLinks.return_value = [
        [(config.sumo_lane(link["from_lane"]), config.sumo_lane(link["to_lane"]), ":via")]
        for link in fixture("map")["junctions"][0]["links"]]

    def apply(junction, signals):
        tls.getRedYellowGreenState.return_value = signals

    def advance():
        client.simulation.getTime.return_value += 1

    tls.setRedYellowGreenState.side_effect = apply
    client.simulationStep.side_effect = advance
    return client


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.spec = fixture("spec")
        self.client = fake_connection()
        self.tls = self.client.trafficlight
        self.traci = self.enterContext(patch("v2.simulation.engine.traci"))
        self.traci.getConnection.return_value = self.client
        self.engine = Engine()
        self.addCleanup(self.engine.close)

    def test_initial_state_and_restart(self):
        self.assertIsInstance(self.engine, ports.Engine)
        self.assertEqual(self.engine.reset(self.spec), fixture("map"))
        cmd = self.traci.start.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--seed") + 1], "42")
        self.assertEqual(cmd[cmd.index("--time-to-teleport") + 1], "-1")
        self.assertEqual(cmd[cmd.index("--step-length") + 1], "1")
        self.tls.setRedYellowGreenState.assert_called_with(JUNCTION, ALL_RED)
        self.client.simulationStep.assert_not_called()
        self.engine.step(0, [plan(0)])
        second = fake_connection()
        self.traci.getConnection.return_value = second
        self.engine.reset(self.spec)
        self.client.close.assert_called_once()
        self.engine.step(0, [plan(0)])
        second.simulationStep.assert_called_once_with()
        self.engine.close()
        self.engine.close()
        second.close.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.engine.step(1, [plan(1)])

    def test_bad_inputs_never_launch_sumo(self):
        for change in (dict(seed=99), dict(network_id="foreign"), dict(horizon=0),
                       dict(run_id="bad"), dict(demand_id="../low"), dict(seed=4, demand_id="balanced_4")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.engine.reset(self.spec | change)
        with patch("v2.simulation.demand.input_hash", return_value="wrong"):
            with self.assertRaisesRegex(ValueError, "manifest"):
                self.engine.reset(self.spec)
        self.traci.start.assert_not_called()

    def test_reject_wrong_link_order_before_stepping(self):
        self.tls.getControlledLinks.return_value.reverse()
        with self.assertRaisesRegex(RuntimeError, "controlled link"):
            self.engine.reset(self.spec)
        self.client.simulationStep.assert_not_called()
        self.client.close.assert_called_once()

    def test_only_consecutive_ticks_within_horizon(self):
        self.engine.reset(self.spec | dict(horizon=2))
        for invalid in (-1, False, 1, 2):
            with self.assertRaises(ValueError):
                self.engine.step(invalid, [plan(0)])
        self.engine.step(0, [plan(0)])
        with self.assertRaises(ValueError):
            self.engine.step(0, [plan(0)])
        self.engine.step(1, [plan(1)])
        with self.assertRaises(ValueError):
            self.engine.step(2, [plan(2)])
        self.assertEqual(self.client.simulationStep.call_count, 2)

    def test_invalid_plans_never_reach_sumo(self):
        self.engine.reset(self.spec)
        self.tls.setRedYellowGreenState.reset_mock()
        for batch in ([], [plan(0), plan(0)], [plan(0) | dict(junction_id="J02")],
                      [plan(2)], [plan(2) | dict(since=0, signals="GGGGrrrrrrrr")]):
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                self.engine.step(0, batch)
        self.client.simulationStep.assert_not_called()
        self.tls.setRedYellowGreenState.assert_not_called()

    def test_register_events_without_advancing_and_reset(self):
        self.engine.reset(self.spec | dict(horizon=180))
        event = fixture("events")[0]
        rejected = next(e for e in fixture("events")
                        if e["kind"] == "blockage" and e["state"] == "rejected")
        rejected = rejected | dict(resolved=0)
        snapshot = self.engine.events(0, [rejected, event, event])
        self.assertEqual(snapshot, [event, rejected])
        snapshot[0]["at"] = 1
        with self.assertRaises(ValueError):
            self.engine.events(0, [event | dict(at=10)])
        self.client.simulationStep.assert_not_called()
        self.assertEqual(self.engine.step(0, [plan(0)])["events"], [event, rejected])
        self.traci.getConnection.return_value = fake_connection()
        self.engine.reset(self.spec)
        self.assertEqual(self.engine.events(0, []), [])

    def test_unimplemented_incident_cannot_silently_pass(self):
        self.engine.reset(self.spec)
        self.engine.events(0, [fixture("events")[0] | dict(at=0, end=10)])
        with self.assertRaisesRegex(RuntimeError, "Incident"):
            self.engine.step(0, [plan(0)])
        self.client.simulationStep.assert_not_called()
        self.client.close.assert_called_once()

    def test_bad_readback_before_step_prevents_advance(self):
        self.engine.reset(self.spec)
        self.tls.getRedYellowGreenState.side_effect = [ALL_RED, "wrong", ALL_RED]
        with self.assertRaisesRegex(RuntimeError, "readback"):
            self.engine.step(0, [plan(0)])
        self.client.simulationStep.assert_not_called()
        self.client.close.assert_called_once()

    def test_bad_readback_after_step_never_confirms_or_retries(self):
        self.engine.reset(self.spec)
        self.tls.getRedYellowGreenState.side_effect = [ALL_RED, ALL_RED, "wrong", ALL_RED]
        with self.assertRaisesRegex(RuntimeError, "readback"):
            self.engine.step(0, [plan(0)])
        with self.assertRaisesRegex(RuntimeError, "not running"):
            self.engine.step(0, [plan(0)])
        self.client.simulationStep.assert_called_once_with()
        self.tls.setRedYellowGreenState.assert_called_with(JUNCTION, ALL_RED)
        self.client.close.assert_called_once()

    def test_clock_drift_stops_run(self):
        self.engine.reset(self.spec)
        self.client.simulationStep.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "clock mismatch"):
            self.engine.step(0, [plan(0)])
        self.client.close.assert_called_once()

    def test_failed_sensor_read_aborts_instead_of_confirming(self):
        self.engine.reset(self.spec)
        self.client.lanearea.getAllSubscriptionResults.side_effect = OSError("sensor failure")
        with self.assertRaisesRegex(RuntimeError, "sensor failure"):
            self.engine.step(0, [plan(0)])
        self.tls.setRedYellowGreenState.assert_called_with(JUNCTION, ALL_RED)
        self.client.close.assert_called_once()

    def test_failed_all_red_disables_further_steps(self):
        self.engine.reset(self.spec)
        self.tls.getRedYellowGreenState.side_effect = RuntimeError("lost")
        with self.assertRaisesRegex(RuntimeError, "all-red"):
            self.engine.red()
        self.client.close.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "not running"):
            self.engine.step(0, [plan(0)])

    def test_connection_failure_still_attempts_red_and_close(self):
        self.engine.reset(self.spec)
        self.client.simulationStep.side_effect = OSError("disconnected")
        self.tls.getRedYellowGreenState.side_effect = [ALL_RED, ALL_RED, OSError("lost")]
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            self.engine.step(0, [plan(0)])
        self.tls.setRedYellowGreenState.assert_called_with(JUNCTION, ALL_RED)
        self.client.close.assert_called_once()


class NativeReplay(unittest.TestCase):
    def test_shared_plan_trace_in_sumo(self):
        engine = Engine()
        self.addCleanup(engine.close)
        self.assertEqual(engine.reset(fixture("spec")), fixture("map"))
        for tick in range(len(FRAMES)):
            self.assertEqual(engine.events(tick, []), [])
            result = engine.step(tick, [plan(tick)])
            self.assertTrue(matches(result, types.Result))
            self.assertEqual(result["confirmed"], [plan(tick)])
            observation, = result["observations"]
            topic = config.topic(fixture("spec")["run_id"], JUNCTION, "sensors")
            self.assertTrue(validate(topic, observation))
            self.assertEqual(observation["tick"], tick)
            self.assertEqual(len(observation["samples"]), 12)
            # Independently compare E2-based samples with SUMO's lane and vehicle APIs.
            client = engine._connection
            for sample in observation["samples"]:
                lane = config.sumo_lane(sample["lane_id"])
                self.assertEqual(sample["count"], client.lane.getLastStepVehicleNumber(lane))
                self.assertEqual(sample["queue"], client.lane.getLastStepHaltingNumber(lane))
                speed = client.lane.getLastStepMeanSpeed(lane) if sample["count"] else 0
                self.assertAlmostEqual(sample["speed_mps"], speed)
            self.assertEqual([v["id"] for v in result["vehicles"]], sorted(client.vehicle.getIDList()))
            for v in result["vehicles"]:
                self.assertEqual((v["x"], v["y"]), client.vehicle.getPosition(v["id"]))
                self.assertEqual(v["heading_deg"], client.vehicle.getAngle(v["id"]))
                self.assertEqual(v["speed_mps"], client.vehicle.getSpeed(v["id"]))
        self.assertTrue(any(o["passed"] is not None and o["arrived"] is None
                            for o in result["outcomes"]))
        engine.red()
        engine.close()
