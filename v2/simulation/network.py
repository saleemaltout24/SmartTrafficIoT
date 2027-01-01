"""Read and verify the single-junction SUMO network against the V2 lane contract."""
from itertools import combinations
from pathlib import Path

import sumolib

from v2.shared import config
from v2.shared.types import Junction, Lane, Link, Map
from v2.shared.validation import valid_junction

JUNCTION = "J01"
MOVEMENTS = tuple(config.links(JUNCTION))
ALL_RED = "r" * len(MOVEMENTS)
NETWORK_DIR = Path(__file__).resolve().parents[2] / "scenarios" / "v2" / "single"


def _request_index(net, internal: list[str], via: str) -> int:
    # A left turn can be split at a waiting point. SUMO indexes the final
    # segment in the junction's request table, not the first TLS via lane.
    seen = set()
    while via not in internal:
        if not via or via in seen:
            raise ValueError("Unresolved internal turn at J01")
        seen.add(via)
        continuation, = net.getLane(via).getOutgoing()
        via = continuation.getViaLaneID()
    return internal.index(via)


def read_map(path: Path) -> Map:
    """Derive the public map from the actual network, rejecting unmapped turns."""
    net = sumolib.net.readNet(str(path), withInternal=True, withPrograms=True)
    signal, = net.getTrafficLights()
    program, = signal.getPrograms().values()
    if (signal.getID() != JUNCTION or program.getType() != "static"
            or [phase.state for phase in program.getPhases()] != [ALL_RED]):
        raise ValueError("J01 must hold all red until an external signal is applied")
    expected = sorted(lane for _, a, b in MOVEMENTS for lane in (a, b))
    external = {lane.getID() for edge in net.getEdges(withInternal=False)
                for lane in edge.getLanes()}
    if external != {config.sumo_lane(name) for name in expected}:
        raise ValueError("Expected the 24 external J01 lanes")

    lanes: list[Lane] = []
    for name in expected:
        lane = net.getLane(config.sumo_lane(name))
        lanes.append(Lane(id=name, shape=[list(p) for p in lane.getShape()],
                          width_m=lane.getWidth(), length_m=lane.getLength()))

    node = net.getNode(JUNCTION)
    internal = node.getInternal()
    requests = []
    links: list[Link] = []
    for i, (turn, source, target) in enumerate(MOVEMENTS):
        connection, = net.getLane(config.sumo_lane(source)).getOutgoing()
        if (connection.getTLSID() != JUNCTION or connection.getTLLinkIndex() != i
                or connection.getToLane().getID() != config.sumo_lane(target)
                or connection.getDirection() != ("r", "s", "l")[i % 3]):
            raise ValueError(f"Unexpected signal or destination for {turn}")
        requests.append(_request_index(net, internal, connection.getViaLaneID()))
        links.append(Link(index=i, id=turn, from_lane=source, to_lane=target))

    if len(internal) != len(links) or sorted(requests) != list(range(len(links))):
        raise ValueError("Incomplete SUMO request mapping")
    try:
        foes = {(i, k) for i, k in combinations(range(len(links)), 2)
                if node.areFoes(requests[i], requests[k]) or node.areFoes(requests[k], requests[i])}
    except (KeyError, IndexError) as error:
        raise ValueError("Missing SUMO conflict evidence") from error
    origins = [road for road in config.ROADS for _ in config.TURNS]
    conflicts = [[a != b for b in origins] for a in origins]
    junction = Junction(id=JUNCTION, tls_id=JUNCTION, lanes=lanes, links=links,
                        conflicts=conflicts)
    if not valid_junction(junction, foes):
        raise ValueError("Unsafe or missing J01 conflict mapping")
    return Map(network_id="single", bounds=list(net.getBoundary()), junctions=[junction])
