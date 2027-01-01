"""Incident lifecycle tests with a fake TraCI client and native SUMO."""
import unittest
from unittest.mock import patch

from tests.v2.foundation.fakes import fixture
from tests.v2.wp02.test_engine import fake_connection, plan
from v2.shared import config
from v2.shared.validation import eligible, valid_event
from v2.simulation import Engine

AMB, BLOCK = [event for event in fixture("events") if event["state"] == "scheduled"]
LANE = config.sumo_lane(BLOCK["lane_id"])


def spec(name, horizon=180):
    return fixture("spec") | dict(scenario=name, demand_id=f"{name}_42", horizon=horizon)


class IncidentTests(unittest.TestCase):
    def setUp(self):
        self.client = fake_connection()
        traci = self.enterContext(patch("v2.simulation.engine.traci"))
        traci.getConnection.return_value = self.client
        self.client.simulation.getPendingVehicles.return_value = ()
        self.lane = self.client.lane
        self.denied = {LANE: {"bus"}}
        self.lane.getDisallowed.side_effect = lambda lane: self.denied.get(lane, set())
        self.lane.setDisallowed.side_effect = lambda lane, classes: self.denied.update({lane: set(classes)})
        self.lane.getLastStepVehicleIDs.return_value = ()
        self.vehicle = self.client.vehicle
        self.vehicle.getIDList.return_value = ()
        self.vehicle.getVehicleClass.return_value = "emergency"
        self.vehicle.getTypeID.return_value = "ambulance"
        self.vehicle.getRoute.return_value = ("J01.E.in", "J01.W.out")
        self.vehicle.getLaneID.return_value = "J01.E.in_1"
        self.vehicle.getNextTLS.return_value = (("J01", 4, 12, "r"),)
        self.engine = Engine()
        self.addCleanup(self.engine.close)
        self.junction = self.engine.reset(spec("ambulance"))["junctions"][0]

    def test_priority_requires_presence_and_disappearance_is_terminal(self):
        request = AMB | dict(at=0)
        self.assertEqual(self.engine.events(0, [request])[0]["state"], "scheduled")
        self.vehicle.getIDList.return_value = ("em1",)
        self.assertEqual(self.engine.events(0, [request])[0]["state"], "active")
        self.vehicle.getIDList.return_value = ()
        rejected, = self.engine.events(0, [])
        self.assertEqual(rejected["reason"], "disappeared")
        self.assertEqual(self.engine.events(0, [request]), [rejected])

    def test_wrong_type_route_lane_and_link_are_rejected(self):
        self.vehicle.getIDList.return_value = ("em1",)
        cases = [("getVehicleClass", "passenger"), ("getTypeID", "normal"),
                 ("getRoute", ("J01.E.in", "J01.S.out")), ("getLaneID", "J01.E.in_2"),
                 ("getNextTLS", ()), ("getNextTLS", (("J01", 3, 12, "r"),))]
        for i, (method, value) in enumerate(cases):
            with self.subTest(method=method), patch.object(self.vehicle, method, return_value=value):
                request = AMB | dict(at=0, event_id=f"test{i}")
                events = self.engine.events(0, [request])
                self.assertEqual(events[-1]["state"], "rejected")
                self.assertTrue(valid_event(events[-1]))
        request = AMB | dict(at=0, event_id="wrong", lane_id="J01.N.in.1")
        self.assertEqual(self.engine.events(0, [request])[-1]["reason"], "invalid_route")

    def test_overlap_and_adjacent_windows_restore_original_permissions(self):
        first = BLOCK | dict(at=0, end=1)
        second = BLOCK | dict(at=1, end=2, event_id="next")
        overlap = first | dict(event_id="duplicate")
        events = self.engine.events(0, [second, overlap, first])
        self.assertEqual(events[1]["reason"], "overlap")
        self.assertEqual(self.denied[LANE], {"bus", "passenger", "emergency"})
        self.engine.step(0, [plan(0)])
        events = self.engine.events(1, [first])
        self.assertEqual([e["state"] for e in events], ["cleared", "rejected", "active"])
        self.engine.step(1, [plan(1)])
        self.assertEqual(self.engine.events(2, [])[-1]["state"], "cleared")
        self.assertEqual(self.denied[LANE], {"bus"})
        self.assertEqual(self.lane.setDisallowed.call_count, 4)

    def test_lane_can_drain_but_new_entry_fails_run(self):
        self.lane.getLastStepVehicleIDs.return_value = ("existing",)
        self.engine.events(0, [BLOCK | dict(at=0)])
        self.lane.getLastStepVehicleIDs.return_value = ()
        self.engine.step(0, [plan(0)])
        self.lane.getLastStepVehicleIDs.return_value = ("unexpected",)
        with self.assertRaisesRegex(RuntimeError, "Closure violated"):
            self.engine.step(1, [plan(1)])
        self.client.close.assert_called_once()

    def test_failed_closure_stops_run(self):
        self.lane.setDisallowed.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "permission mismatch"):
            self.engine.events(0, [BLOCK | dict(at=0)])
        self.client.simulationStep.assert_not_called()
        self.client.close.assert_called_once()

    def test_failed_reopening_stops_run(self):
        self.engine.events(0, [BLOCK | dict(at=0, end=1)])
        self.engine.step(0, [plan(0)])
        self.lane.setDisallowed.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "permission mismatch"):
            self.engine.events(1, [])
        self.client.close.assert_called_once()

    def test_horizon_expiry_and_restoration(self):
        self.engine.reset(spec("ambulance", 1))
        self.engine.events(0, [e | dict(at=0, end=1) for e in (AMB, BLOCK)])
        events = self.engine.step(0, [plan(0)])["events"]
        self.assertEqual([e["state"] for e in events], ["expired", "cleared"])
        self.assertTrue(all(e["resolved"] == 1 and valid_event(e) for e in events))
        self.assertEqual(self.denied[LANE], {"bus"})

    def test_closed_exit_suppresses_ambulance_movement(self):
        self.vehicle.getIDList.return_value = ("em1",)
        events = self.engine.events(0, [AMB | dict(at=0), BLOCK | dict(at=0, lane_id="J01.W.out.1")])
        self.assertEqual(events[0]["state"], "active")
        observation, = self.engine.step(0, [plan(0)])["observations"]
        self.assertNotIn("J01.E.T", eligible(self.junction, observation, events))
        self.vehicle.add.assert_not_called()

    def test_closed_lane_cannot_be_released_by_a_green(self):
        self.engine.events(0, [BLOCK | dict(at=0)])
        self.engine.step(0, [plan(0)])
        self.engine.step(1, [plan(1)])
        with self.assertRaisesRegex(RuntimeError, "closed movement"):
            self.engine.step(2, [plan(2)])
        self.assertEqual(self.client.simulationStep.call_count, 2)

    def test_deferred_departures_keep_their_order(self):
        self.engine.step(0, [plan(0)])
        self.vehicle.add.reset_mock()
        self.client.simulation.getPendingVehicles.return_value = ("car_0_E",)
        self.engine.events(1, [BLOCK | dict(at=1, end=2, lane_id="J01.E.in.1")])
        self.client.simulation.clearPending.assert_called_once_with("J01.E.T")
        self.engine.step(1, [plan(1)])
        self.assertNotIn("car_0_E", [call.args[0] for call in self.vehicle.add.call_args_list])
        self.engine.step(2, [plan(2)])
        released = [call.args[0] for call in self.vehicle.add.call_args_list
                    if call.args[1] == "J01.E.T"]
        self.assertEqual(released, ["car_0_E", "car_1_E"])

    def test_late_and_duplicate_requests_do_not_reopen_a_lane(self):
        self.engine.step(0, [plan(0)])
        request = BLOCK | dict(at=0, end=5)
        events = self.engine.events(1, [request])
        self.assertEqual(events[0]["reason"], "late_event")
        self.assertEqual(self.engine.events(1, [request]), events)
        self.lane.setDisallowed.assert_not_called()


def _probe_plan(tick, closed):
    """Fixed test fixture only. Use an unlit north through link during closure."""
    arm, slot = (tick // 20) % 4, tick % 20
    start = tick - slot
    state = 0 if slot < 2 else 1 if slot < 17 else 2
    color = ("r", "G", "y")[state]
    group = color + ("r" if closed and arm == 0 else color) + color
    return dict(junction_id="J01", epoch=3*(tick//20)+state,
                state=("red", "green", "yellow")[state],
                phase="J01.P" + config.ROADS[arm] if state else None,
                since=start+(0, 2, 17)[state], until=start+(2, 17, 20)[state],
                signals="rrr"*arm + group + "rrr"*(3-arm), ack_id=None,
                cause=("startup" if not start else "clearance", "start", "deadline")[state])


class NativeIncidents(unittest.TestCase):
    def test_ambulance_and_occupied_lane_recovery(self):
        engine = Engine()
        self.addCleanup(engine.close)
        engine.reset(spec("ambulance"))
        client = engine._connection
        original = client.lane.getDisallowed(LANE)
        for t in range(180):
            if t == 45:
                occupants = set(client.lane.getLastStepVehicleIDs(LANE))
                self.assertTrue(occupants)
            ambulance, closure = engine.events(t, [BLOCK, AMB] if t == 0 else [])
            closed = 45 <= t < 105
            self.assertEqual(closure["state"] == "active", closed)
            if t == 45:
                self.assertEqual(ambulance["state"], "scheduled")
            if t == 46:
                self.assertEqual(ambulance["state"], "active")
            result = engine.step(t, [_probe_plan(t, closed)])
            self.assertTrue(all(valid_event(e) for e in result["events"]))
            self.assertFalse(client.simulation.getStartingTeleportIDList())
            self.assertFalse(client.simulation.getCollidingVehiclesIDList())
            if closed:
                self.assertTrue(set(client.lane.getLastStepVehicleIDs(LANE)) <= occupants)
            if t == 105:
                self.assertEqual(client.lane.getDisallowed(LANE), original)
                self.assertEqual(closure["resolved"], 105)
        outcomes = {o["id"]: o for o in result["outcomes"]}
        emergency = outcomes["em1"]
        self.assertEqual(ambulance["state"], "passed")
        self.assertEqual(ambulance["resolved"], emergency["passed"])
        self.assertLess(emergency["passed"], emergency["arrived"])
        self.assertEqual(outcomes["car_52_N"]["scheduled"], 52)
        self.assertEqual(outcomes["car_52_N"]["entered"], 105)
        self.assertIsNotNone(outcomes["car_52_N"]["passed"])
