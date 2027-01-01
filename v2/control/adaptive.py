"""Demand ranking and requests for the protected SUMO phases."""
from typing import Literal

from v2.shared import config as c
from v2.shared.types import Event, Junction, Observation, Plan, Sample
from v2.shared.validation import eligible


def _rank(lanes: list[Sample]) -> tuple[float, float]:
    queue = sum(lane["queue"] for lane in lanes)
    count = sum(lane["count"] for lane in lanes)
    wait = max(lane["wait_s"] for lane in lanes)
    space = min(lane["exit_free_m"] for lane in lanes)
    score = 2 * queue + count + wait / 10 + min(space, 40) / 40
    # Only overdue approaches outrank ordinary demand by age alone.
    return (wait if wait >= c.WAIT_PRIORITY_S else 0, score)


def adaptive_request(
    junction: Junction, observation: Observation, events: list[Event], plan: Plan,
    tick: int, order: tuple[str, ...], exhausted: str | None,
) -> tuple[Literal["start", "end", "extend"], str, int] | None:
    """Return an action, target phase and requested duration. WP-03 owns the lamps."""
    available = set(eligible(junction, observation, events))
    samples = {sample["lane_id"]: sample for sample in observation["samples"]}
    groups: dict[str, list[Sample]] = {phase: [] for phase in order}
    routes: dict[str, tuple[str, bool]] = {}
    lit_demand = False
    lost_link = False
    for link in junction["links"]:
        lit = plan["signals"][link["index"]] == "G"
        if link["id"] not in available:
            lost_link = lost_link or lit
            continue
        lane = samples[link["from_lane"]]
        road = link["id"].split(".")[1]
        phase = f"{junction['id']}.P{road}"
        groups[phase].append(lane)
        routes[link["from_lane"]] = phase, lit
        if lit and lane["count"]:
            lit_demand = True

    # WP-02 verifies vehicle identity, route and presence at this boundary.
    # Each inbound lane maps to exactly one movement in the frozen manifest.
    priority = min(
        (event for event in events
         if event["kind"] == "ambulance" and event["state"] == "active"
         and event["junction_id"] == junction["id"] and event["lane_id"] in routes
         and event["activated"] is not None and event["activated"] <= tick < event["end"]),
        key=lambda event: (event["activated"], event["event_id"]),
        default=None,
    )
    if priority is not None:
        # Another lit movement on the same approach cannot serve this vehicle.
        winner, lit_demand = routes[priority["lane_id"]]
    else:
        # max preserves insertion order on ties. Include empty eligible lanes in D.
        candidates = {phase: _rank(lanes) for phase, lanes in groups.items()
                      if any(lane["count"] for lane in lanes)}
        if plan["state"] == "red" and len(candidates) > 1 and exhausted is not None:
            candidates.pop(exhausted, None)
        winner = max(candidates, key=candidates.__getitem__, default=None)

    if plan["state"] == "red":
        if tick >= plan["until"] and winner is not None:
            return "start", winner, c.MIN_GREEN_S
        return None

    current = plan["phase"]
    elapsed = tick - plan["since"]
    if (plan["state"] != "green" or current is None
            or not c.MIN_GREEN_S <= elapsed < c.MAX_GREEN_S):
        return None
    if winner != current or not lit_demand or lost_link:
        return "end", current, 0
    if tick == plan["until"]:
        return "extend", current, 0
    return None
