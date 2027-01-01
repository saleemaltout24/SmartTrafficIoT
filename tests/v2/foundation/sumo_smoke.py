"""Real headless contract test, independent of the WP-02 adapter."""
import itertools
import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path
from xml.etree import ElementTree as ET

import sumolib
import traci

from v2.shared import config as c
from v2.shared.validation import valid_junction

J = "J01"
NETWORK = Path(__file__).resolve().parents[1] / "fixtures/map.json"


def build(directory: Path):
    nodes = ET.Element("nodes")
    edges = ET.Element("edges")
    connections = ET.Element("connections")
    ET.SubElement(nodes, "node", id=J, x="0", y="0", type="traffic_light")
    for road, (x, y) in zip(c.ROADS, [(0, 100), (100, 0), (0, -100), (-100, 0)]):
        ET.SubElement(nodes, "node", id=road, x=str(x), y=str(y))
        for direction, src, dst in (("in", road, J), ("out", J, road)):
            ET.SubElement(edges, "edge", id=f"{J}.{road}.{direction}",
                          numLanes="3", speed="13.89", **{"from": src, "to": dst})
    for _, a, b in c.links(J):
        ET.SubElement(connections, "connection", fromLane=a[-1], toLane=b[-1],
                      **{"from": a[:-2], "to": b[:-2]})
    for root in (nodes, edges, connections):
        ET.ElementTree(root).write(directory / f"{root.tag}.xml")
    subprocess.run(["netconvert", "-n", "nodes.xml", "-e", "edges.xml",
                    "-x", "connections.xml", "--no-turnarounds", "--no-internal-links", "false",
                    "--offset.disable-normalization", "-o", "network.net.xml"],
                   cwd=directory, check=True)
    return directory / "network.net.xml"


def manifest(path: Path):
    net = sumolib.net.readNet(str(path), withInternal=True)
    node = net.getNode(J)
    root = ET.parse(path)
    controlled = root.findall("connection[@tl='J01']")
    assert len(controlled) == 12
    via = root.find("junction[@id='J01']").get("intLanes").split()
    assert len(via) == 12
    links, lanes, request = [], {}, []
    for i, (movement, a, b) in enumerate(c.links(J)):
        con = next(row for row in controlled if int(row.get("linkIndex")) == i)
        assert con.get("dir") == ("r", "s", "l")[i % 3]
        assert (con.get("from"), con.get("fromLane")) == (a[:-2], a[-1])
        assert (con.get("to"), con.get("toLane")) == (b[:-2], b[-1])
        # SUMO request indices refer to internal lanes, not necessarily TLS order.
        internal = con.get("via")
        while internal not in via:
            follow = root.find(f"connection[@from='{internal.rsplit('_', 1)[0]}'][@via]")
            assert follow is not None, internal
            internal = follow.get("via")
        request.append(via.index(internal))
        links.append(dict(index=i, id=movement, from_lane=a, to_lane=b))
        for lane_id in (a, b):
            lane = net.getLane(c.sumo_lane(lane_id))
            lanes[lane_id] = dict(id=lane_id, shape=[list(p) for p in lane.getShape()],
                                  width_m=lane.getWidth(), length_m=lane.getLength())
    assert len(lanes) == 24 and sorted(request) == list(range(12))
    conflicts = [[i // 3 != k // 3 for k in range(12)] for i in range(12)]
    foes = set()
    for i, k in itertools.combinations(range(12), 2):
        if node.areFoes(request[i], request[k]) or node.areFoes(request[k], request[i]):
            foes.add((i, k))
            assert conflicts[i][k] and conflicts[k][i], (i, k)
    assert foes, "missing physical conflicts"
    print(f"Checked {len(foes)} SUMO foe pairs and 66 total movement pairs")
    junction = dict(id=J, tls_id=J, links=links, conflicts=conflicts,
                    lanes=[lanes[key] for key in sorted(lanes)])
    assert valid_junction(junction, foes)
    return dict(network_id="single", bounds=list(net.getBoundary()), junctions=[junction])


def drive(path: Path):
    traci.start(["sumo", "-n", str(path), "--seed", "42", "--step-length", "1",
                 "--time-to-teleport", "-1", "--no-step-log", "--xml-validation", "never"])
    try:
        assert c.SUMO_VERSION in traci.getVersion()[1]
        tls = traci.trafficlight
        controlled = tls.getControlledLinks(J)
        assert len(controlled) == 12
        assert len([l for l in traci.lane.getIDList() if not l.startswith(":")]) == 24
        for i, (_, a, b) in enumerate(c.links(J)):
            assert len(controlled[i]) == 1
            assert tuple(controlled[i][0][:2]) == (c.sumo_lane(a), c.sumo_lane(b))
            route = f"r{i}"
            traci.route.add(route, [a[:-2], b[:-2]])
            traci.vehicle.add(f"car{i}", route, departLane=a[-1], departPos="72")
        # Check the lane access API separately from the route test.
        lane = c.sumo_lane("J01.N.in.1")
        permissions = traci.lane.getDisallowed(lane)
        traci.lane.setDisallowed(lane, ["passenger", "emergency"])
        assert {"passenger", "emergency"}.issubset(traci.lane.getDisallowed(lane))
        traci.lane.setDisallowed(lane, permissions)
        assert traci.lane.getDisallowed(lane) == permissions
        arrived = set()
        crossed = set()
        tick = 0
        red = "r" * 12
        for road in range(4):
            green = red[:3*road] + "GGG" + red[3*road+3:]
            for mask, duration in [(red, 2), (green, 15), (green.replace("G", "y"), 3)]:
                tls.setRedYellowGreenState(J, mask)
                for _ in range(duration):
                    assert tls.getRedYellowGreenState(J) == mask
                    traci.simulationStep()
                    tick += 1
                    assert traci.simulation.getTime() == tick
                    assert tls.getRedYellowGreenState(J) == mask
                    assert not traci.simulation.getCollidingVehiclesIDList()
                    for car in traci.vehicle.getIDList():
                        index = int(car[3:])
                        lane = traci.vehicle.getLaneID(car)
                        if car not in crossed and lane.startswith(":"):
                            assert mask[index] == "G", (tick, car, lane, mask)
                            crossed.add(car)
                    arrived.update(traci.simulation.getArrivedIDList())
        tls.setRedYellowGreenState(J, red)
        for _ in range(5):
            traci.simulationStep()
            assert tls.getRedYellowGreenState(J) == red
            assert not traci.simulation.getCollidingVehiclesIDList()
            arrived.update(traci.simulation.getArrivedIDList())
        assert arrived == {f"car{i}" for i in range(12)}, arrived
        assert crossed == arrived, crossed
        print("TraCI confirmed 24 lanes, 12 routes completed, four protected phases, 85 steps")
    finally:
        traci.close()


def main():
    import json
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-map", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("smoke assertions require normal Python mode")
    for package in ("traci", "sumolib"):
        assert version(package) == c.SUMO_VERSION
    for binary in ("sumo", "netconvert"):
        assert c.SUMO_VERSION in subprocess.check_output([binary, "--version"], text=True)
    with tempfile.TemporaryDirectory() as tmp:
        path = build(Path(tmp))
        network = manifest(path)
        drive(path)
        if args.write_map:
            NETWORK.write_text(json.dumps(network, indent=2) + "\n")
        else:
            assert network == json.loads(NETWORK.read_text())


if __name__ == "__main__":
    main()
