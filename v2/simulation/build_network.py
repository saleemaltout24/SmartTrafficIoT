"""Rebuild the reusable J01 inputs with python -m v2.simulation.build_network."""
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from v2.shared import config
from v2.simulation.network import ALL_RED, JUNCTION, MOVEMENTS, NETWORK_DIR, read_map


def _write(root: ET.Element, path: Path) -> None:
    ET.indent(root, space="    ")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _compile(directory: Path) -> ET.Element:
    nodes = ET.Element("nodes")
    edges = ET.Element("edges")
    connections = ET.Element("connections")
    ET.SubElement(nodes, "node", id=JUNCTION, x="0", y="0", type="traffic_light")
    arms = {"N": (0, 100), "E": (100, 0), "S": (0, -100), "W": (-100, 0)}
    for road, (x, y) in arms.items():
        ET.SubElement(nodes, "node", id=road, x=str(x), y=str(y))
        for direction, start, end in (("in", road, JUNCTION), ("out", JUNCTION, road)):
            ET.SubElement(edges, "edge", {"from": start, "to": end},
                          id=f"{JUNCTION}.{road}.{direction}", numLanes="3", speed="13.89")
    for _, source, target in MOVEMENTS:
        start, entry = source.rsplit(".", 1)
        end, exit_lane = target.rsplit(".", 1)
        ET.SubElement(connections, "connection", {"from": start, "to": end},
                      fromLane=entry, toLane=exit_lane)
    for root in (nodes, edges, connections):
        _write(root, directory / f"{root.tag}.xml")
    subprocess.run(["netconvert", "-n", "nodes.xml", "-e", "edges.xml", "-x", "connections.xml",
                    "--no-turnarounds", "--offset.disable-normalization", "-o", "network.net.xml"],
                   cwd=directory, check=True)
    # Discard the dated generator header and replace SUMO's automatic cycle.
    network = ET.parse(directory / "network.net.xml").getroot()
    logic, = network.findall("tlLogic")
    logic[:] = [ET.Element("phase", duration="1", state=ALL_RED)]
    return network


def build(destination: Path) -> None:
    version = subprocess.check_output(["netconvert", "--version"], text=True).splitlines()[0]
    if version.split()[-1] != config.SUMO_VERSION:
        raise ValueError(f"Expected netconvert {config.SUMO_VERSION}, got {version}")
    with TemporaryDirectory() as temp:
        network = _compile(Path(temp))
        path = Path(temp) / "network.net.xml"
        _write(network, path)
        junction = read_map(path)["junctions"][0]

    # Full-length E2 detectors. TraCI reads them directly, without per-run files.
    lengths = {lane["id"]: lane["length_m"] for lane in junction["lanes"]}
    detectors = ET.Element("additional")
    for link in junction["links"]:
        source = link["from_lane"]
        ET.SubElement(detectors, "laneAreaDetector", id=source, lane=config.sumo_lane(source),
                      pos="0", length=str(lengths[source]), file="NUL",
                      speedThreshold=str(config.STOP_SPEED_MPS), period=str(config.STEP_S))
    destination.mkdir(parents=True, exist_ok=True)
    _write(network, destination / "network.net.xml")
    _write(detectors, destination / "detectors.add.xml")


if __name__ == "__main__":
    build(NETWORK_DIR)
