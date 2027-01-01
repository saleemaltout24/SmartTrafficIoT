"""Pure checks only. Consumers own caches, connection generations and fault handling."""
import json
import math
import re
from functools import cache
from types import UnionType
from typing import Literal, get_args, get_origin, is_typeddict

from . import config as c
from .types import Command, Event, EventMessage, Junction, Observation, Plan, Status

SCHEMAS = {"sensors": Observation, "command": Command, "status": Status, "events": EventMessage}
RUN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
JUNCTION = re.compile(r"J(?:0[1-9]|[1-9][0-9])")


@cache
def _fields(schema):
    return schema.__annotations__


def matches(value: object, schema: object) -> bool:
    """Closed JSON structure only, with integer, string and finite-number constraints."""
    if is_typeddict(schema):
        fields = _fields(schema)
        return (type(value) is dict and value.keys() == fields.keys()
                and all(matches(value[k], t) for k, t in fields.items()))
    origin = get_origin(schema)
    args = get_args(schema)
    if origin is list:
        return type(value) is list and all(matches(item, args[0]) for item in value)
    if origin is UnionType:
        return any(matches(value, option) for option in args)
    if origin is Literal:
        return any(type(value) is type(item) and value == item for item in args)
    if schema is int:
        return type(value) is int and 0 <= value <= c.MAX_INT
    if schema is float:
        return ((type(value) is int and abs(value) <= c.MAX_INT)
                or (type(value) is float and math.isfinite(value)))
    if schema is str:
        return type(value) is str and bool(value)
    return type(value) is schema


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate JSON key")
    return data


def decode(topic: str, raw: bytes, *, retained: bool = False) -> dict:
    if retained:
        raise ValueError("retained MQTT payload")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError as error:
        raise ValueError("excessive nesting") from error
    if not validate(topic, data):
        raise ValueError("invalid V2 MQTT payload")
    return data


def _plan(plan: Plan, j: str, tick: int) -> bool:
    if plan["junction_id"] != j or plan["since"] > tick:
        return False
    if plan["ack_id"] not in (None, f"{j}_{tick}"):
        return False
    duration = plan["until"] - plan["since"]
    signals = plan["signals"]
    if plan["state"] == "red":
        return (plan["phase"] is None and signals == "r"*12 and duration >= c.ALL_RED_S
                and plan["ack_id"] is None and plan["cause"] in ("startup", "fault", "clearance"))
    if plan["phase"] not in [f"{j}.P{r}" for r in c.ROADS] or tick >= plan["until"]:
        return False
    green = plan["state"] == "green"
    if green:
        if not c.MIN_GREEN_S <= duration <= c.MAX_GREEN_S or plan["cause"] != "start":
            return False
    elif duration != c.YELLOW_S or plan["cause"] not in ("end", "deadline", "ineligible", "stale"):
        return False
    color = "G" if green else "y"
    road = c.ROADS.index(plan["phase"][-1])
    return (len(signals) == 12 and color in signals
            and all(s == "r" or (s == color and i // 3 == road) for i, s in enumerate(signals)))


def valid_event(e: Event) -> bool:
    if not matches(e, Event) or not ID.fullmatch(e["event_id"]) or e["at"] >= e["end"]:
        return False
    j = e["junction_id"]
    lanes = list(c.links(j))
    if not JUNCTION.fullmatch(j) or e["lane_id"] not in {l for _, a, b in lanes for l in (a, b)}:
        return False
    state = e["state"]
    if e["kind"] == "ambulance":
        if not ID.fullmatch(e["vehicle_id"] or "") or ".in." not in e["lane_id"] or state == "cleared":
            return False
    elif e["vehicle_id"] is not None or state in ("passed", "expired"):
        return False
    a, r = e["activated"], e["resolved"]
    if a is not None and not e["at"] <= a < e["end"]:
        return False
    if state == "scheduled":
        return a is None and r is None
    if state == "active":
        return a is not None and r is None
    if state == "rejected":
        return r is not None and e["reason"] is not None and (a is None or r >= a)
    if state == "expired":
        return r == e["end"]
    return (a is not None and r is not None and a < r <= e["end"]
            and (state != "cleared" or r == e["end"]))


def validate(topic: str, payload: object) -> bool:
    if type(topic) is not str:
        return False
    suffix = topic.rsplit("/", 1)[-1]
    if suffix not in SCHEMAS or not matches(payload, SCHEMAS[suffix]):
        return False
    j, run, t = payload["junction_id"], payload["run_id"], payload["tick"]
    if not JUNCTION.fullmatch(j) or not RUN.fullmatch(run) or topic != c.topic(run, j, suffix):
        return False
    if suffix == "command":
        d = payload["duration_s"]
        return (payload["command_id"] == f"{j}_{t}"
                and payload["phase"] in [f"{j}.P{r}" for r in c.ROADS]
                and (c.MIN_GREEN_S <= d <= c.MAX_GREEN_S if payload["action"] == "start" else d == 0))
    if suffix == "status":
        return _plan(payload["plan"], j, t)
    if suffix == "events":
        events = payload["events"]
        return ([e["event_id"] for e in events] == sorted({e["event_id"] for e in events})
                and all(e["junction_id"] == j and valid_event(e) for e in events))
    samples = payload["samples"]
    return ([s["lane_id"] for s in samples] == sorted(a for _, a, _ in c.links(j))
            and all(s["queue"] <= s["count"] and min(s["speed_mps"], s["wait_s"], s["exit_free_m"]) >= 0
                    and (s["count"] or s["speed_mps"] == 0) and (s["queue"] or s["wait_s"] == 0)
                    for s in samples))


def eligible(junction: Junction, observation: Observation, events: list[Event]) -> list[str]:
    j = junction["id"]
    if observation["junction_id"] != j or not validate(c.topic(observation["run_id"], j, "sensors"), observation):
        raise ValueError("wrong or incomplete observation")
    blocked = {e["lane_id"] for e in events if e["junction_id"] == j
               and e["kind"] == "blockage" and e["state"] == "active"}
    free = {s["lane_id"]: s["exit_free_m"] for s in observation["samples"]}
    return [link["id"] for link in junction["links"]
            if not blocked.intersection((link["from_lane"], link["to_lane"]))
            and free[link["from_lane"]] >= c.MIN_EXIT_M]


def live_command(command: Command, run_id: str, tick: int, plan: Plan) -> bool:
    """Temporal admission only. WP-03 must additionally check safety and readiness."""
    j = plan["junction_id"]
    if not validate(c.topic(run_id, j, "command"), command):
        return False
    if command["tick"] != tick or command["epoch"] != plan["epoch"]:
        return False
    if command["action"] == "start":
        return plan["state"] == "red" and tick >= plan["until"]
    if plan["state"] != "green" or command["phase"] != plan["phase"]:
        return False
    elapsed = tick - plan["since"]
    if command["action"] == "end":
        return c.MIN_GREEN_S <= elapsed <= c.MAX_GREEN_S and tick <= plan["until"]
    return tick == plan["until"] and c.MIN_GREEN_S <= elapsed < c.MAX_GREEN_S


def fresh_observation(observation: Observation, run_id: str, junction_id: str, tick: int) -> bool:
    return (validate(c.topic(run_id, junction_id, "sensors"), observation)
            and observation["tick"] == tick - 1)


def valid_junction(junction: Junction, foes: set[tuple[int, int]]) -> bool:
    """Check the manifest against independently observed physical foe pairs in TLS order."""
    if not matches(junction, Junction) or not JUNCTION.fullmatch(junction["id"]):
        return False
    expected = list(c.links(junction["id"]))
    if junction["links"] != [
        dict(index=i, id=m, from_lane=a, to_lane=b) for i, (m, a, b) in enumerate(expected)
    ]:
        return False
    lanes = junction["lanes"]
    if [l["id"] for l in lanes] != sorted(l for _, a, b in expected for l in (a, b)):
        return False
    if any(l["width_m"] <= 0 or l["length_m"] <= 0 or len(l["shape"]) < 2
           or any(len(point) != 2 for point in l["shape"]) for l in lanes):
        return False
    matrix = junction["conflicts"]
    return (matrix == [[i//3 != k//3 for k in range(12)] for i in range(12)]
            and bool(foes)
            and all(0 <= i < 12 and 0 <= k < 12 and matrix[i][k] for i, k in foes))
