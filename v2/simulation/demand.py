"""Generate the standard V2 inputs with python -m v2.simulation.demand."""
import hashlib
import json
import random
from pathlib import Path
from typing import get_args
from xml.etree import ElementTree as ET

from v2.shared import config
from v2.shared.types import Request, Scenario
from v2.simulation.network import JUNCTION, MOVEMENTS, NETWORK_DIR

SCENARIOS = get_args(Scenario)
INPUTS = ("demand.rou.xml", "detectors.add.xml", "network.net.xml", "run.sumocfg", "timing.json")


def _probability(scenario: Scenario, road: str) -> float:
    if scenario == "low":
        return 0.10
    if scenario == "uneven":
        return 0.80 if road in ("N", "S") else 0.20
    return 0.30


def _turn(draw: float) -> str:
    if draw < 0.2:
        return "R"
    return "T" if draw < 0.8 else "L"


def _schedule(scenario: Scenario) -> list[Request]:
    # Requests are separate from the hashed SUMO inputs (contract sections 6 and 9).
    if scenario == "ambulance":
        return [Request(event_id="amb1", junction_id=JUNCTION, kind="ambulance", at=45,
                        end=config.HORIZON, lane_id="J01.E.in.1", vehicle_id="em1")]
    if scenario == "blockage":
        return [Request(event_id="block1", junction_id=JUNCTION, kind="blockage", at=45,
                        end=105, lane_id="J01.N.in.1", vehicle_id=None)]
    return []


def routes(scenario: Scenario, seed: int) -> ET.Element:
    """Precompute intended departures. SUMO may delay insertion on a full lane."""
    if scenario not in SCENARIOS or type(seed) is not int or seed not in config.SEEDS:
        raise ValueError("Unknown benchmark scenario or seed")
    root = ET.Element("routes")
    for kind, category in (("normal", "passenger"), ("ambulance", "emergency")):
        ET.SubElement(root, "vType", id=kind, vClass=category, length="5", minGap="2.5",
                      accel="2.6", decel="4.5", maxSpeed="13.89", sigma="0",
                      speedFactor="1", speedDev="0", lcSpeedGain="0", lcKeepRight="0")
    lanes = {}
    for movement, source, target in MOVEMENTS:
        entry, lane = source.rsplit(".", 1)
        lanes[movement] = lane
        ET.SubElement(root, "route", id=movement, edges=f"{entry} {target.rsplit('.', 1)[0]}")

    emergency = next((request for request in _schedule(scenario)
                      if request["kind"] == "ambulance"), None)
    rng = random.Random(seed)
    for second in range(config.HORIZON):
        departures = []
        for road in config.ROADS:
            # Always consume both draws so changing demand preserves the turn stream.
            arrival, turn = rng.random(), rng.random()
            if arrival < _probability(scenario, road):
                movement = f"{JUNCTION}.{road}.{_turn(turn)}"
                departures.append((f"car_{second}_{road}", "normal", movement))
        if emergency and second == emergency["at"]:
            movement = next(m for m, lane, _ in MOVEMENTS if lane == emergency["lane_id"])
            departures.append((emergency["vehicle_id"], "ambulance", movement))
        for vehicle, kind, movement in sorted(departures):
            ET.SubElement(root, "vehicle", id=vehicle, type=kind, route=movement,
                          depart=str(second), departLane=lanes[movement], departSpeed="0")
    return root


def _configuration(seed: int) -> ET.Element:
    root = ET.Element("configuration")
    files = ET.SubElement(root, "input")
    ET.SubElement(files, "net-file", value="network.net.xml")
    ET.SubElement(files, "route-files", value="demand.rou.xml")
    ET.SubElement(files, "additional-files", value="detectors.add.xml")
    time = ET.SubElement(root, "time")
    ET.SubElement(time, "begin", value="0")
    ET.SubElement(time, "end", value=str(config.HORIZON))
    ET.SubElement(time, "step-length", value=str(config.STEP_S))
    processing = ET.SubElement(root, "processing")
    ET.SubElement(processing, "time-to-teleport", value="-1")
    ET.SubElement(ET.SubElement(root, "random_number"), "seed", value=str(seed))
    return root


def _xml(root: ET.Element) -> bytes:
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def _json(data: dict) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")


def input_hash(directory: Path) -> str:
    digest = hashlib.sha256()
    for name in sorted(INPUTS):
        for part in (name.encode("utf-8"), (directory / name).read_bytes()):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def build(destination: Path) -> None:
    """Materialize one policy-independent set of five files per demand ID."""
    timing = _json(dict(step_s=config.STEP_S, min_green_s=config.MIN_GREEN_S,
                        max_green_s=config.MAX_GREEN_S, fixed_green_s=config.FIXED_GREEN_S,
                        yellow_s=config.YELLOW_S, all_red_s=config.ALL_RED_S))
    common = {name: (NETWORK_DIR / name).read_text(encoding="utf-8").encode("utf-8")
              for name in ("network.net.xml", "detectors.add.xml")}
    demands = {}
    for scenario in SCENARIOS:
        for seed in config.SEEDS:
            directory = destination / scenario / str(seed)
            directory.mkdir(parents=True, exist_ok=True)
            for name, data in common.items():
                (directory / name).write_bytes(data)
            (directory / "timing.json").write_bytes(timing)
            (directory / "run.sumocfg").write_bytes(_xml(_configuration(seed)))
            (directory / "demand.rou.xml").write_bytes(_xml(routes(scenario, seed)))
            demands[f"{scenario}_{seed}"] = dict(
                scenario=scenario, seed=seed, directory=directory.relative_to(destination).as_posix(),
                schedule=_schedule(scenario), input_hash=input_hash(directory))
    (destination / "manifest.json").write_bytes(_json(dict(network_id="single", demands=demands)))


if __name__ == "__main__":
    build(NETWORK_DIR.parent)
