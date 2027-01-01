"""Paired policy evaluation over complete, committed V2 runs (CONTRACT §9)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from statistics import fmean

from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import RUN, matches

from .checks import request_fields, require, validate_frame
from .store import read_frame, read_run, read_transaction


def mean_or_none(values: Iterable[float]) -> float | None:
    values = list(values)
    return fmean(values) if values else None


def _blockages_at(events: list[t.Event], tick: int) -> set[str]:
    """A clearance at end of the step still blocked its lane during that step."""
    return {
        e["lane_id"]
        for e in events
        if e["kind"] == "blockage"
        and e["activated"] is not None
        and e["activated"] <= tick
        and (e["resolved"] is None or tick < e["resolved"])
    }


def _check_plan(frame: t.Frame, previous: t.Frame | None, junction: t.Junction) -> None:
    """Validate common actuator safety, not the policy's ranking decisions."""
    tick = frame["tick"]
    status = frame["statuses"][0]
    plan = status["plan"]
    require(
        status["health"] == ("warming" if tick == 0 else "ok"),
        f"Degraded control at tick {tick}: {status['health']}",
    )
    require(
        plan["cause"] not in ("fault", "stale"), f"Fault or stale plan at tick {tick}"
    )
    if previous is None:
        require(
            plan["state"] == "red"
            and plan["since"] == 0
            and plan["until"] == c.ALL_RED_S
            and plan["epoch"] == 0
            and plan["cause"] == "startup",
            "Invalid startup all-red",
        )
        return
    old = previous["statuses"][0]["plan"]
    old_state, new_state = old["state"], plan["state"]
    # No new links during a hold and exactly one epoch increment per transition.
    if old_state == new_state:
        require(
            all(
                plan[k] == old[k]
                for k in ("epoch", "since", "phase", "signals", "cause")
            ),
            f"Changed plan identity during hold at tick {tick}",
        )
        if new_state == "green" and plan["until"] != old["until"]:
            require(
                tick == old["until"]
                and plan["until"] == old["until"] + 1
                and tick - old["since"] < c.MAX_GREEN_S
                and plan["ack_id"] == f"{junction['id']}_{tick}",
                f"Invalid green extension at tick {tick}",
            )
        else:
            require(
                plan["until"] == old["until"] and plan["ack_id"] is None,
                f"Invalid hold at tick {tick}",
            )
    else:
        require(
            plan["epoch"] == old["epoch"] + 1 and plan["since"] == tick,
            f"Invalid transition identity at tick {tick}",
        )
        if (old_state, new_state) == ("red", "green"):
            require(
                tick >= old["until"] and plan["ack_id"] == f"{junction['id']}_{tick}",
                f"Green before clearance or unacknowledged at tick {tick}",
            )
        elif (old_state, new_state) == ("green", "yellow"):
            require(
                plan["phase"] == old["phase"]
                and plan["signals"] == old["signals"].replace("G", "y")
                and plan["until"] == tick + c.YELLOW_S,
                f"Invalid yellow mask or duration at tick {tick}",
            )
            if plan["cause"] == "ineligible":
                require(
                    tick <= old["until"], f"Late ineligible clearance at tick {tick}"
                )
            else:
                require(
                    tick - old["since"] >= c.MIN_GREEN_S and tick <= old["until"],
                    f"Green ended outside bounds at tick {tick}",
                )
                if plan["cause"] == "deadline":
                    require(
                        tick == old["until"] and plan["ack_id"] is None,
                        f"Invalid deadline at tick {tick}",
                    )
                elif plan["cause"] == "end":
                    require(
                        plan["ack_id"] == f"{junction['id']}_{tick}",
                        f"Unacknowledged early end at tick {tick}",
                    )
                else:
                    raise ValueError(f"Unexpected yellow cause at tick {tick}")
        elif (old_state, new_state) == ("yellow", "red"):
            require(
                tick == old["until"]
                and plan["until"] >= tick + c.ALL_RED_S
                and plan["cause"] == "clearance",
                f"Incomplete yellow/all-red clearance at tick {tick}",
            )
        else:
            raise ValueError(f"Unsafe {old_state} → {new_state} at tick {tick}")
    if new_state == "green":
        blocked = _blockages_at(frame["events"], tick)
        free = {
            s["lane_id"]: s["exit_free_m"]
            for s in previous["observations"][0]["samples"]
        }
        for link, signal in zip(junction["links"], plan["signals"]):
            if signal == "G":
                require(
                    not blocked.intersection((link["from_lane"], link["to_lane"]))
                    and free[link["from_lane"]] >= c.MIN_EXIT_M,
                    f"Ineligible green at tick {tick}",
                )


def _expected_schedule(info: t.RunInfo) -> dict[str, t.Request]:
    spec = info["spec"]
    schedule = spec["schedule"]
    kind = {"ambulance": "ambulance", "blockage": "blockage"}.get(spec["scenario"])
    require(
        (not schedule)
        if kind is None
        else (len(schedule) == 1 and schedule[0]["kind"] == kind),
        "Benchmark event schedule does not match the scenario",
    )
    return {r["event_id"]: r for r in schedule}


def _check_trace(info: t.RunInfo, network: t.Map, frames: list[t.Frame]) -> None:
    spec = info["spec"]
    require(
        info["state"] == "finished" and len(frames) == spec["horizon"],
        "Run is not finished or has missing ticks",
    )
    require(
        [j["id"] for j in network["junctions"]] == ["J01"],
        "Benchmark requires the same single-junction layout",
    )
    schedule = _expected_schedule(info)
    previous = None
    for frame in frames:
        validate_frame(frame, info, network, previous)
        require(
            {e["event_id"]: request_fields(e) for e in frame["events"]} == schedule,
            "Interactive, missing or changed benchmark event",
        )
        require(
            not any(e["state"] == "rejected" for e in frame["events"]),
            "Rejected benchmark event",
        )
        _check_plan(frame, previous, network["junctions"][0])
        previous = frame
    for e in frames[-1]["events"]:
        require(
            e["state"] in ("passed", "cleared", "expired"),
            "Event not finalized at horizon",
        )
        if e["kind"] == "ambulance":
            vehicle = next(
                (o for o in frames[-1]["outcomes"] if o["id"] == e["vehicle_id"]), None
            )
            require(
                vehicle is not None and vehicle["kind"] == "ambulance",
                "Scheduled ambulance missing from outcomes",
            )
            if e["state"] == "passed":
                require(
                    vehicle["passed"] == e["resolved"],
                    "Ambulance passage does not reconcile with the outcome",
                )
            elif vehicle["passed"] is not None:
                require(
                    vehicle["passed"] >= e["end"],
                    "Expired ambulance actually passed within the event window",
                )


def _lit_counts(frame: t.Frame, junction: t.Junction) -> list[int]:
    counts = {
        sample["lane_id"]: sample["count"]
        for sample in frame["observations"][0]["samples"]
    }
    return [
        counts[link["from_lane"]]
        for link, signal in zip(
            junction["links"], frame["statuses"][0]["plan"]["signals"]
        )
        if signal == "G"
    ]


def _ordinary_service(frame: t.Frame, junction: t.Junction) -> bool:
    return any(_lit_counts(frame, junction)) and not any(
        e["kind"] == "ambulance"
        and e["state"] == "active"
        and e["junction_id"] == junction["id"]
        for e in frame["events"]
    )


def _recovery(
    frames: list[t.Frame], junction: t.Junction, boundary: int | None
) -> float | None:
    if boundary is None:
        return None
    # Tick t covers [t,t+1). At the boundary a still-green phase with
    # ordinary demand already being served counts as zero recovery time.
    for frame in frames:
        if (
            frame["time_s"] == boundary
            and frame["statuses"][0]["plan"]["until"] > boundary
            and _ordinary_service(frame, junction)
        ):
            return 0.0
        if frame["tick"] >= boundary and _ordinary_service(frame, junction):
            return float(frame["tick"] - boundary)
    return None


def metrics_for_run(
    info: t.RunInfo, network: t.Map, frames: list[t.Frame]
) -> t.Metrics:
    """Hand-checkable contract formulas; no imputation or completed-trip bias."""
    _check_trace(info, network, frames)
    spec = info["spec"]
    horizon = spec["horizon"]
    outcomes = frames[-1]["outcomes"]
    inserted = [o for o in outcomes if o["entered"] is not None]
    completed = [o for o in outcomes if o["arrived"] is not None]
    pending = [o for o in outcomes if o["entered"] is None]
    unfinished = [o for o in outcomes if o["arrived"] is None]
    passed = sum(o["passed"] is not None for o in outcomes)
    road_wait = {
        road: mean_or_none(o["wait_s"] for o in inserted if o["origin"] == road)
        for road in c.ROADS
    }
    means = [value for value in road_wait.values() if value is not None]
    queues = [
        sum(s["queue"] for obs in f["observations"] for s in obs["samples"])
        for f in frames
    ]
    j = network["junctions"][0]
    wasted = 0
    for frame in frames:
        plan = frame["statuses"][0]["plan"]
        if plan["state"] != "green":
            continue
        counts = _lit_counts(frame, j)
        crossing = any(
            o["junction_id"] == j["id"]
            and o["origin"] == plan["phase"][-1]
            and o["passed"] == frame["time_s"]
            for o in frame["outcomes"]
        )
        if counts and not any(counts) and not crossing:
            wasted += 1
    delay = None
    boundary = None
    for e in frames[-1]["events"]:
        if e["kind"] == "ambulance" and e["state"] == "passed":
            boundary = e["resolved"]
            delay = float(boundary - e["at"])
        elif e["kind"] == "blockage" and e["state"] == "cleared":
            boundary = e["resolved"]
    return {
        "run_id": spec["run_id"],
        "seed": spec["seed"],
        "policy": spec["policy"],
        "scheduled": len(outcomes),
        "inserted": len(inserted),
        "passed": passed,
        "arrived": len(completed),
        "unfinished": len(unfinished),
        "pending": len(pending),
        "throughput_per_min": 60 * passed / horizon,
        "mean_travel_s": mean_or_none(o["arrived"] - o["entered"] for o in completed),
        "mean_wait_s": mean_or_none(o["wait_s"] for o in completed),
        "unfinished_wait_s": sum(o["wait_s"] for o in unfinished)
        + sum(horizon - o["scheduled"] for o in pending),
        "mean_queue": fmean(queues),
        "max_queue": max(queues),
        "road_wait_s": road_wait,
        "fairness_gap_s": max(means) - min(means) if len(means) >= 2 else None,
        "wasted_green_s": wasted,
        "ambulance_delay_s": delay,
        "normal_wait_s": mean_or_none(
            o["wait_s"] for o in inserted if o["kind"] == "normal"
        ),
        "recovery_s": _recovery(frames, j, boundary),
    }


def _demand_identity(frames: list[t.Frame]) -> list[tuple]:
    return [
        (o["id"], o["kind"], o["origin"], o["junction_id"], o["scheduled"])
        for o in frames[-1]["outcomes"]
    ]


def compare(path: str, run_ids: list[str]) -> t.Comparison:
    """Reject the entire incompatible selection instead of silently dropping runs."""
    require(
        type(run_ids) is list
        and bool(run_ids)
        and all(type(r) is str and RUN.fullmatch(r) for r in run_ids),
        "Invalid run IDs",
    )
    require(
        len(run_ids) % 3 == 0 and len(set(run_ids)) == len(run_ids),
        "Require complete, distinct policy trios",
    )
    grouped = defaultdict(dict)
    common = None
    with read_transaction(path) as db:
        for run_id in run_ids:
            record = read_run(db, run_id)
            if record is None:
                raise KeyError(run_id)
            info, network = record
            spec = info["spec"]
            common_key = (
                spec["scenario"],
                spec["horizon"],
                info["revision"],
                info["sumo_version"],
                network,
            )
            if common is None:
                common = common_key
            require(
                common_key == common,
                "Runs differ in scenario, horizon, revision, SUMO version, or geometry",
            )
            require(
                spec["network_id"] == "single"
                and spec["demand_id"] == f"{spec['scenario']}_{spec['seed']}",
                "Unexpected benchmark network or demand ID",
            )
            policy = spec["policy"]
            group = grouped[spec["seed"]]
            require(policy not in group, "Duplicate policy within a seed")
            require(info["state"] == "finished", f"Run {run_id} is not finished")
            ticks = [
                r[0]
                for r in db.execute(
                    "SELECT tick FROM ticks WHERE run_id=? ORDER BY tick", (run_id,)
                )
            ]
            require(
                len(ticks) == spec["horizon"]
                and all(tick == i for i, tick in enumerate(ticks)),
                f"Run {run_id} has missing ticks",
            )
            frames = [read_frame(db, run_id, tick) for tick in ticks]
            require(
                all(frame is not None for frame in frames),
                f"Run {run_id} has missing frames",
            )
            metrics = metrics_for_run(info, network, frames)
            pair_key = (
                info["input_hash"],
                spec["demand_id"],
                spec["schedule"],
                _demand_identity(frames),
            )
            require(
                not group or pair_key == next(iter(group.values()))[0],
                f"Seed {spec['seed']} has different inputs, events or scheduled demand",
            )
            group[policy] = (pair_key, metrics)
    seeds = sorted(grouped)
    for seed in seeds:
        require(
            set(grouped[seed]) == set(c.POLICIES),
            f"Seed {seed} lacks a complete policy trio",
        )
    result = {
        "scenario": common[0],
        "seeds": seeds,
        "rows": [grouped[seed][policy][1] for seed in seeds for policy in c.POLICIES],
    }
    require(
        matches(result, t.Comparison), "Calculated comparison does not match V2 schema"
    )
    return result
