"""Checks for the delivered J01 inputs, independent of the controller and MQTT."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

import traci

from tests.v2.foundation import fakes, sumo_smoke
from v2.shared import config
from v2.simulation.build_network import build
from v2.simulation.network import ALL_RED, JUNCTION, NETWORK_DIR, read_map

NETWORK = NETWORK_DIR / "network.net.xml"
DETECTORS = NETWORK_DIR / "detectors.add.xml"
REFERENCE = fakes.fixture("map")
LINKS = REFERENCE["junctions"][0]["links"]


class NetworkFiles(unittest.TestCase):
    def test_geometry_signal_order_and_physical_conflicts(self):
        self.assertEqual(read_map(NETWORK), REFERENCE)
        self.assertEqual(sumo_smoke.manifest(NETWORK), REFERENCE)

    def test_rebuild_matches_delivered_inputs(self):
        with TemporaryDirectory() as tmp:
            build(Path(tmp))
            for path in (NETWORK, DETECTORS):
                with self.subTest(path=path.name):
                    self.assertEqual((Path(tmp) / path.name).read_text(), path.read_text())

    def _check_rejected(self, element, attribute, value, reason):
        network = ET.parse(NETWORK)
        network.find(element).set(attribute, value)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "wrong.net.xml"
            network.write(path)
            with self.assertRaisesRegex(ValueError, reason):
                read_map(path)

    def test_reject_autonomous_green(self):
        self._check_rejected("tlLogic/phase", "state", "GGGrrrrrrrrr", "hold all red")

    def test_reject_wrong_signal_index(self):
        self._check_rejected("connection[@linkIndex='0']", "linkIndex", "1",
                             "signal or destination")

    def test_reject_conflict_within_protected_approach(self):
        self._check_rejected("junction[@id='J01']/request[@index='0']", "foes",
                             "000000000010", "conflict mapping")


class LiveIntersection(unittest.TestCase):
    def test_all_turns_and_detectors(self):
        traci.start(["sumo", "-n", str(NETWORK), "-a", str(DETECTORS), "--seed", "42",
                     "--step-length", str(config.STEP_S), "--time-to-teleport", "-1",
                     "--no-step-log", "--xml-validation", "never"])
        self.addCleanup(traci.close)
        self.assertIn(config.SUMO_VERSION, traci.getVersion()[1])
        self.assertEqual(traci.trafficlight.getIDList(), (JUNCTION,))
        self.assertEqual(traci.trafficlight.getRedYellowGreenState(JUNCTION), ALL_RED)
        external = {name for name in traci.lane.getIDList() if not name.startswith(":")}
        expected = {config.sumo_lane(lane["id"]) for lane in REFERENCE["junctions"][0]["lanes"]}
        self.assertEqual(external, expected)
        self._check_links_and_insert_probes()
        self.crossed = set()
        self.exited = set()
        self.arrived = set()
        self._advance(ALL_RED, config.ALL_RED_S)
        for link in LINKS:
            self.assertEqual(traci.lanearea.getLastStepVehicleIDs(link["from_lane"]),
                             (link["id"],))

        # Test masks exercise each origin independently. No policy runs here.
        for arm in range(4):
            green = "rrr" * arm + "GGG" + "rrr" * (3 - arm)
            for mask, seconds in ((green, 15), (green.replace("G", "y"), config.YELLOW_S),
                                  (ALL_RED, config.ALL_RED_S)):
                traci.trafficlight.setRedYellowGreenState(JUNCTION, mask)
                self._advance(mask, seconds)
        self._advance(ALL_RED, 3)
        expected = {link["id"] for link in LINKS}
        self.assertEqual(self.crossed, expected)
        self.assertEqual(self.exited, expected)
        self.assertEqual(self.arrived, expected)

    def _check_links_and_insert_probes(self):
        controlled = traci.trafficlight.getControlledLinks(JUNCTION)
        self.assertEqual(len(controlled), 12)
        self.assertEqual(set(traci.lanearea.getIDList()), {link["from_lane"] for link in LINKS})
        for link in LINKS:
            origin, target = link["from_lane"], link["to_lane"]
            entry, exit_lane = config.sumo_lane(origin), config.sumo_lane(target)
            group = controlled[link["index"]]
            self.assertEqual(len(group), 1)
            self.assertEqual(tuple(group[0][:2]), (entry, exit_lane))
            self.assertEqual(traci.lanearea.getLaneID(origin), entry)
            self.assertEqual(traci.lanearea.getPosition(origin), 0)
            self.assertAlmostEqual(traci.lanearea.getLength(origin), traci.lane.getLength(entry))
            route = link["id"]
            traci.route.add(route, [origin.rsplit(".", 1)[0], target.rsplit(".", 1)[0]])
            traci.vehicle.add(route, route, departLane=origin[-1], departPos="72")

    def _advance(self, mask, seconds):
        for _ in range(seconds):
            self.assertEqual(traci.trafficlight.getRedYellowGreenState(JUNCTION), mask)
            traci.simulationStep()
            self.assertEqual(traci.trafficlight.getRedYellowGreenState(JUNCTION), mask)
            self.assertFalse(traci.simulation.getCollidingVehiclesIDList())
            self.assertFalse(traci.simulation.getStartingTeleportIDList())
            active = set(traci.vehicle.getIDList())
            for link in LINKS:
                car = link["id"]
                if car not in active:
                    continue
                lane = traci.vehicle.getLaneID(car)
                if lane.startswith(":"):
                    if car not in self.crossed:
                        self.assertEqual(mask[link["index"]], "G", car)
                        self.crossed.add(car)
                elif car in self.crossed:
                    self.assertEqual(lane, config.sumo_lane(link["to_lane"]))
                    self.exited.add(car)
                else:
                    self.assertEqual(lane, config.sumo_lane(link["from_lane"]))
            self.arrived.update(traci.simulation.getArrivedIDList())
