"""Contextual checks for the persisted V2 read model (CONTRACT §§2,6,7).

The shared validators check wire shape and status/sensor safety. The engine
owns physical SUMO foe verification; storage never invents that evidence.
"""

import re
from datetime import datetime

from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import ID, JUNCTION, RUN, matches, valid_event, validate

_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", re.ASCII)
_HASH = re.compile(r"[0-9a-f]{64}")


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise ValueError(detail)


def utc(value: str) -> bool:
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return False
    return True


def ordered_unique(records: list, key: str) -> bool:
    keys = [record[key] for record in records]
    return keys == sorted(set(keys))


def validate_map(network: t.Map) -> None:
    require(matches(network, t.Map), "Invalid map shape")
    require(bool(ID.fullmatch(network["network_id"])), "Invalid network ID")
    bounds = network["bounds"]
    require(
        len(bounds) == 4 and bounds[0] < bounds[2] and bounds[1] < bounds[3],
        "Invalid map bounds",
    )
    junctions = network["junctions"]
    require(
        ordered_unique(junctions, "id")
        and bool(junctions)
        and junctions[0]["id"] == "J01",
        "Missing or unordered junctions",
    )
    require(len({j["tls_id"] for j in junctions}) == len(junctions), "Duplicate TLS ID")
    for junction in junctions:
        j = junction["id"]
        require(bool(JUNCTION.fullmatch(j)), "Invalid junction ID")
        expected = list(c.links(j))
        require(
            junction["links"]
            == [
                dict(index=i, id=m, from_lane=a, to_lane=b)
                for i, (m, a, b) in enumerate(expected)
            ],
            "Unexpected controlled links",
        )
        require(
            [lane["id"] for lane in junction["lanes"]]
            == sorted(l for _, a, b in expected for l in (a, b)),
            "Missing or duplicate manifest lane",
        )
        require(
            junction["conflicts"]
            == [[i // 3 != k // 3 for k in range(12)] for i in range(12)],
            "Unsafe conflict matrix",
        )
        for lane in junction["lanes"]:
            require(
                lane["width_m"] > 0
                and lane["length_m"] > 0
                and len(lane["shape"]) >= 2,
                "Invalid lane geometry",
            )
            require(
                all(
                    len(p) == 2
                    and bounds[0] <= p[0] <= bounds[2]
                    and bounds[1] <= p[1] <= bounds[3]
                    for p in lane["shape"]
                ),
                "Lane outside map bounds",
            )


def request_fields(event: t.Event) -> t.Request:
    return {key: event[key] for key in t.Request.__annotations__}


def validate_request(request: t.Request, network: t.Map, horizon: int) -> None:
    require(matches(request, t.Request), "Invalid event request shape")
    require(
        bool(ID.fullmatch(request["event_id"]))
        and 0 <= request["at"] < request["end"] <= horizon,
        "Invalid event ID or window",
    )
    junction = next(
        (j for j in network["junctions"] if j["id"] == request["junction_id"]), None
    )
    require(
        junction is not None
        and request["lane_id"] in {l["id"] for l in junction["lanes"]},
        "Unknown event junction or lane",
    )
    if request["kind"] == "ambulance":
        require(
            ".in." in request["lane_id"]
            and bool(ID.fullmatch(request["vehicle_id"] or "")),
            "Ambulance requires an inbound lane and vehicle ID",
        )
    else:
        require(request["vehicle_id"] is None, "Blockage cannot name a vehicle")


def validate_info(info: t.RunInfo, network: t.Map) -> None:
    require(matches(info, t.RunInfo), "Invalid run metadata shape")
    spec = info["spec"]
    require(
        bool(RUN.fullmatch(spec["run_id"]))
        and bool(ID.fullmatch(spec["demand_id"]))
        and spec["network_id"] == network["network_id"]
        and spec["horizon"] > 0,
        "Invalid run identity, network or horizon",
    )
    require(
        bool(_HASH.fullmatch(info["input_hash"])) and utc(info["started_at"]),
        "Invalid input hash or start timestamp",
    )
    if info["state"] == "running":
        require(
            info["ended_at"] is None and info["reason"] is None,
            "Running metadata cannot be terminal",
        )
    else:
        require(
            utc(info["ended_at"]) and info["ended_at"] >= info["started_at"],
            "Invalid terminal timestamp",
        )
        require(
            info["state"] != "failed" or info["reason"] is not None,
            "Failed run requires a reason",
        )
    schedule = spec["schedule"]
    require(
        schedule == sorted(schedule, key=lambda e: (e["at"], e["event_id"]))
        and len({e["event_id"] for e in schedule}) == len(schedule),
        "Unordered or duplicate scheduled events",
    )
    for request in schedule:
        validate_request(request, network, spec["horizon"])


def validate_frame(
    frame: t.Frame, info: t.RunInfo, network: t.Map, previous: t.Frame | None
) -> None:
    require(matches(frame, t.Frame), "Invalid frame shape")
    spec = info["spec"]
    run, tick, time = frame["run_id"], frame["tick"], frame["time_s"]
    require(
        run == spec["run_id"] and tick < spec["horizon"] and time == tick + 1,
        "Frame run, tick or time mismatch",
    )
    require(
        utc(frame["committed_at"]) and frame["committed_at"] >= info["started_at"],
        "Invalid committed timestamp",
    )
    require(
        tick == (0 if previous is None else previous["tick"] + 1),
        "Tick is not contiguous",
    )
    if previous is not None:
        require(
            frame["committed_at"] >= previous["committed_at"],
            "Commit timestamp moved backwards",
        )
    junctions = {j["id"]: j for j in network["junctions"]}
    lanes = {l["id"]: l for j in junctions.values() for l in j["lanes"]}
    require(
        [s["junction_id"] for s in frame["statuses"]] == list(junctions)
        and [s["junction_id"] for s in frame["observations"]] == list(junctions),
        "Incomplete or unordered junction snapshots",
    )
    for status, observation in zip(frame["statuses"], frame["observations"]):
        j = status["junction_id"]
        for suffix, payload in (("status", status), ("sensors", observation)):
            require(
                payload["tick"] == tick and validate(c.topic(run, j, suffix), payload),
                f"Invalid {suffix} snapshot for {j}",
            )
        require(
            status["health"] != "offline" or status["plan"]["state"] == "red",
            "Offline status requires red",
        )
        require(
            status["health"] != "warming" or tick == 0,
            "Warming is valid only at tick zero",
        )
        signals = status["plan"]["signals"]
        green = [i for i, s in enumerate(signals) if s == "G"]
        require(
            not any(junctions[j]["conflicts"][i][k] for i in green for k in green),
            "Conflicting green links",
        )
        exits = {
            link["from_lane"]: lanes[link["to_lane"]]["length_m"]
            for link in junctions[j]["links"]
        }
        require(
            all(
                s["exit_free_m"] <= exits[s["lane_id"]] + 1e-9
                for s in observation["samples"]
            ),
            "Exit capacity exceeds mapped lane length",
        )
    require(
        ordered_unique(frame["outcomes"], "id")
        and ordered_unique(frame["vehicles"], "id")
        and ordered_unique(frame["events"], "event_id"),
        "Duplicate or unordered snapshot IDs",
    )
    outcomes = {o["id"]: o for o in frame["outcomes"]}
    for o in outcomes.values():
        require(
            bool(ID.fullmatch(o["id"]))
            and o["junction_id"] in junctions
            and o["scheduled"] <= tick
            and o["wait_s"] >= 0,
            "Invalid scheduled outcome",
        )
        entry, passed, arrival = o["entered"], o["passed"], o["arrived"]
        require(
            entry is None or o["scheduled"] <= entry <= time,
            "Invalid insertion boundary",
        )
        require(
            passed is None or entry is not None and entry <= passed <= time,
            "Invalid passage boundary",
        )
        require(
            arrival is None or passed is not None and passed <= arrival <= time,
            "Invalid arrival boundary",
        )
        require(
            entry is not None or o["wait_s"] == 0,
            "Pending vehicle cannot have stopped wait",
        )
    live = {
        o["id"]
        for o in outcomes.values()
        if o["entered"] is not None and o["arrived"] is None
    }
    require(
        {v["id"] for v in frame["vehicles"]} == live,
        "Vehicle and outcome IDs do not reconcile",
    )
    for v in frame["vehicles"]:
        o = outcomes[v["id"]]
        require(
            v["kind"] == o["kind"]
            and v["wait_s"] == o["wait_s"]
            and 0 <= v["heading_deg"] < 360
            and v["speed_mps"] >= 0
            and (v["lane_id"] is None or v["lane_id"] in lanes),
            "Invalid vehicle snapshot",
        )
    events = {e["event_id"]: e for e in frame["events"]}
    for e in events.values():
        validate_request(request_fields(e), network, spec["horizon"])
        require(
            valid_event(e)
            and (e["activated"] is None or e["activated"] <= tick)
            and (e["resolved"] is None or e["resolved"] <= time),
            "Invalid event lifecycle or boundary",
        )
    for r in spec["schedule"]:
        require(
            r["event_id"] in events and request_fields(events[r["event_id"]]) == r,
            "Missing or changed initial event schedule",
        )
    if previous is not None:
        for old in previous["outcomes"]:
            require(old["id"] in outcomes, "Cumulative outcome disappeared")
            new = outcomes[old["id"]]
            require(
                all(
                    new[k] == old[k]
                    for k in ("kind", "origin", "junction_id", "scheduled")
                )
                and new["wait_s"] >= old["wait_s"],
                "Outcome identity or wait changed backwards",
            )
            require(
                all(
                    old[k] is None or old[k] == new[k]
                    for k in ("entered", "passed", "arrived")
                ),
                "Established outcome times changed",
            )
            require(old["arrived"] is None or new == old, "Completed outcome changed")
        for old in previous["events"]:
            require(old["event_id"] in events, "Event disappeared")
            new = events[old["event_id"]]
            require(
                request_fields(new) == request_fields(old)
                and (old["activated"] is None or old["activated"] == new["activated"]),
                "Event request or activation changed",
            )
            require(
                old["state"] in ("scheduled", "active") or new == old,
                "Terminal event changed",
            )
            require(
                old["state"] != "active" or new["state"] != "scheduled",
                "Active event reverted to scheduled",
            )
