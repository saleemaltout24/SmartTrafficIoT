"""Reproducible WP-05 benchmark preparation, execution and evidence (§9).

This module verifies WP-02 inputs; it never generates or edits its scenario
files. Execution delegates to the approved WP-01 composition only after
integration. Preview output is intended demand, not measured performance.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import RUN, matches

from .evaluation import compare, metrics_for_run
from .store import read_frame, read_run, read_transaction

SCENARIOS = ("low", "balanced", "uneven", "ambulance", "blockage")
INPUTS = (
    "network.net.xml",
    "demand.rou.xml",
    "detectors.add.xml",
    "run.sumocfg",
    "timing.json",
)
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INPUTS = ROOT / "scenarios" / "v2"
METRIC_DELTAS = (
    "inserted",
    "passed",
    "arrived",
    "unfinished",
    "pending",
    "throughput_per_min",
    "mean_travel_s",
    "mean_wait_s",
    "unfinished_wait_s",
    "mean_queue",
    "max_queue",
    "fairness_gap_s",
    "wasted_green_s",
    "ambulance_delay_s",
    "normal_wait_s",
    "recovery_s",
)
HIGHER = {"passed", "arrived", "throughput_per_min"}
LOWER = {
    "unfinished",
    "pending",
    "mean_travel_s",
    "mean_wait_s",
    "unfinished_wait_s",
    "mean_queue",
    "max_queue",
    "fairness_gap_s",
    "wasted_green_s",
    "ambulance_delay_s",
    "normal_wait_s",
    "recovery_s",
}


def cases(pilot: bool = False) -> list[tuple[str, int]]:
    return (
        [("balanced", 42)]
        if pilot
        else [(scenario, seed) for scenario in SCENARIOS for seed in c.SEEDS]
    )


def expected_demand(scenario: str, seed: int) -> list[dict]:
    """Independent oracle for the contract; two draws per arm even without arrivals."""
    if scenario not in SCENARIOS or type(seed) is not int or seed < 0:
        raise ValueError("Unknown benchmark case")
    rng = random.Random(seed)
    probabilities = (
        (0.10,) * 4
        if scenario == "low"
        else (0.80, 0.20, 0.80, 0.20)
        if scenario == "uneven"
        else (0.30,) * 4
    )
    demand = []
    for second in range(c.HORIZON):
        for i, origin in enumerate(c.ROADS):
            arrival, turn = rng.random(), rng.random()
            if arrival >= probabilities[i]:
                continue
            k = 0 if turn < 0.2 else 1 if turn < 0.8 else 2
            demand.append(
                dict(
                    id=f"car_{second}_{origin}",
                    kind="normal",
                    scheduled=second,
                    origin=origin,
                    turn=c.TURNS[k],
                    destination=c.ROADS[(i + c.DESTINATION_OFFSETS[k]) % 4],
                    lane=k,
                )
            )
    if scenario == "ambulance":
        demand.append(
            dict(
                id="em1",
                kind="ambulance",
                scheduled=45,
                origin="E",
                turn="T",
                destination="W",
                lane=1,
            )
        )
    return sorted(demand, key=lambda d: (d["scheduled"], d["id"]))


def event_schedule(scenario: str) -> list[t.Request]:
    if scenario == "ambulance":
        return [
            dict(
                event_id="amb1",
                junction_id="J01",
                kind="ambulance",
                at=45,
                end=180,
                lane_id="J01.E.in.1",
                vehicle_id="em1",
            )
        ]
    if scenario == "blockage":
        return [
            dict(
                event_id="block1",
                junction_id="J01",
                kind="blockage",
                at=45,
                end=105,
                lane_id="J01.N.in.1",
                vehicle_id=None,
            )
        ]
    return []


def input_manifest(directory: Path) -> dict:
    """Exact shared length-prefixed SHA-256 over five relative names and bytes."""
    combined = sha256()
    files = []
    for name in sorted(INPUTS):
        path = directory / name
        if not path.is_file():
            raise ValueError(f"Missing WP-02 input: {path}")
        data = path.read_bytes()
        for value in (name.encode("utf-8"), data):
            combined.update(len(value).to_bytes(8, "big"))
            combined.update(value)
        files.append(dict(name=name, bytes=len(data), sha256=sha256(data).hexdigest()))
    return {"input_hash": combined.hexdigest(), "files": files}


def verify_routes(directory: Path, scenario: str, seed: int) -> None:
    """Verify the explicit, ordered SUMO demand against the independent oracle."""
    root = ET.parse(directory / "demand.rou.xml").getroot()
    if root.tag != "routes":
        raise ValueError("Expected SUMO route file")
    if any(root.findall(tag) for tag in ("flow", "trip", "routeDistribution")):
        raise ValueError("Benchmark demand must be explicit ordered vehicles")
    routes = {r.get("id"): r.get("edges", "").split() for r in root.findall("route")}
    vehicles = root.findall("vehicle")
    expected = expected_demand(scenario, seed)
    if len(vehicles) != len(expected):
        raise ValueError(
            f"{scenario}/{seed}: expected {len(expected)} vehicles, got {len(vehicles)}"
        )
    for actual, want in zip(vehicles, expected):
        if (
            actual.get("id") != want["id"]
            or float(actual.get("depart", "nan")) != want["scheduled"]
        ):
            raise ValueError(
                f"{scenario}/{seed}: ordered departure mismatch for {want['id']}"
            )
        inline = actual.find("route")
        edges = (
            inline.get("edges", "").split()
            if inline is not None
            else routes.get(actual.get("route"))
        )
        if edges != [f"J01.{want['origin']}.in", f"J01.{want['destination']}.out"]:
            raise ValueError(f"{scenario}/{seed}: wrong route for {want['id']}")
        lane = actual.get("departLane")
        if lane is not None and lane.isdigit() and int(lane) != want["lane"]:
            raise ValueError(
                f"{scenario}/{seed}: wrong departure lane for {want['id']}"
            )
    # Prevent the emergency device from bypassing the signal-priority experiment.
    config = ET.parse(directory / "run.sumocfg").getroot()
    for element in list(root.iter()) + list(config.iter()):
        key = element.get("key", element.tag)
        if key == "has.bluelight.device" and element.get("value", "").lower() in (
            "true",
            "1",
            "yes",
        ):
            raise ValueError(
                "Blue-light red-signal bypass is not allowed in this benchmark"
            )
        if (
            key == "device.bluelight.probability"
            and float(element.get("value", "0")) > 0
        ):
            raise ValueError(
                "Blue-light red-signal bypass is not allowed in this benchmark"
            )


def preview(pilot: bool = False) -> dict:
    rows = [
        dict(
            scenario=s,
            seed=seed,
            scheduled=len(expected_demand(s, seed)),
            policies=list(c.POLICIES),
            schedule=event_schedule(s),
        )
        for s, seed in cases(pilot)
    ]
    return {
        "kind": "intended_demand_preview_not_results",
        "horizon": c.HORIZON,
        "cases": rows,
        "runs": len(rows) * len(c.POLICIES),
        "logical_seconds": len(rows) * len(c.POLICIES) * c.HORIZON,
    }


def build_plan(inputs: Path, revision: str, *, pilot: bool = False) -> dict:
    if not revision or not isinstance(revision, str):
        raise ValueError("Specify the integrated Git revision")
    entries = []
    for scenario, seed in cases(pilot):
        folder = inputs / scenario / str(seed)
        manifest = input_manifest(folder)
        verify_routes(folder, scenario, seed)
        for policy in c.POLICIES:
            spec = dict(
                run_id=str(uuid4()),
                scenario=scenario,
                policy=policy,
                seed=seed,
                horizon=c.HORIZON,
                network_id="single",
                demand_id=f"{scenario}_{seed}",
                schedule=event_schedule(scenario),
            )
            entries.append(
                dict(
                    spec=spec,
                    scheduled=len(expected_demand(scenario, seed)),
                    **manifest,
                )
            )
    return {
        "kind": "wp05_benchmark_plan",
        "mode": "pilot" if pilot else "full",
        "revision": revision,
        "sumo_version": c.SUMO_VERSION,
        "entries": entries,
    }


def validate_plan(plan: dict) -> None:
    if (
        type(plan) is not dict
        or plan.get("kind") != "wp05_benchmark_plan"
        or plan.get("mode") not in ("pilot", "full")
        or plan.get("sumo_version") != c.SUMO_VERSION
        or not plan.get("revision")
    ):
        raise ValueError("Not an approved benchmark plan")
    entries = plan.get("entries")
    if type(entries) is not list:
        raise ValueError("Invalid plan entries")
    expected = {
        (s, n, p) for s, n in cases(plan["mode"] == "pilot") for p in c.POLICIES
    }
    seen = set()
    ids = set()
    hashes = {}
    for entry in entries:
        spec = entry.get("spec") if isinstance(entry, dict) else None
        if not matches(spec, t.Spec) or not RUN.fullmatch(spec["run_id"]):
            raise ValueError("Invalid plan Spec")
        scenario, seed, policy = spec["scenario"], spec["seed"], spec["policy"]
        key = (scenario, seed, policy)
        if (
            key not in expected
            or key in seen
            or spec["run_id"] in ids
            or spec["horizon"] != c.HORIZON
            or spec["network_id"] != "single"
            or spec["demand_id"] != f"{scenario}_{seed}"
            or spec["schedule"] != event_schedule(scenario)
        ):
            raise ValueError("Unexpected benchmark case, duplicate ID, or schedule")
        digest = entry.get("input_hash", "")
        if (
            not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or entry.get("scheduled") != len(expected_demand(scenario, seed))
        ):
            raise ValueError("Invalid benchmark hash or intended demand count")
        files = entry.get("files")
        if (
            not isinstance(files, list)
            or not all(
                isinstance(f, dict)
                and set(f) == {"name", "bytes", "sha256"}
                and type(f["bytes"]) is int
                and f["bytes"] >= 0
                and isinstance(f["sha256"], str)
                and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
                for f in files
            )
            or [f["name"] for f in files] != sorted(INPUTS)
        ):
            raise ValueError("Invalid input file manifest")
        pair = (scenario, seed)
        if pair in hashes and hashes[pair] != (digest, files):
            raise ValueError("Different input hashes within a paired trio")
        hashes[pair] = (digest, files)
        seen.add(key)
        ids.add(spec["run_id"])
    if seen != expected:
        raise ValueError("Incomplete planned policy trios")


def _write_new(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Repeated execution should use the original plan, not silently change UUIDs.
    with path.open("x", encoding="utf-8", newline="\n") as out:
        out.write(value)


def _revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()


def _verify_execution_inputs(plan: dict, inputs: Path) -> None:
    validate_plan(plan)
    if inputs.resolve() != DEFAULT_INPUTS.resolve():
        raise ValueError(
            "WP-01 composition reads repository scenarios/v2; use the approved inputs in that directory"
        )
    if _revision() != plan["revision"]:
        raise ValueError(
            "Current revision differs from the planned integrated revision"
        )
    if subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=ROOT, text=True
    ).strip():
        raise ValueError("Real benchmarks require one clean, integrated commit")
    seen = set()
    for entry in plan["entries"]:
        spec = entry["spec"]
        key = (spec["scenario"], spec["seed"])
        if key in seen:
            continue
        directory = inputs / key[0] / str(key[1])
        manifest = input_manifest(directory)
        verify_routes(directory, *key)
        if (
            manifest["input_hash"] != entry["input_hash"]
            or manifest["files"] != entry["files"]
        ):
            raise ValueError(f"Changed benchmark input: {key}")
        seen.add(key)


def execute(plan: dict, inputs: Path, logs: Path) -> None:
    """Only run after team integration; use the coordinator's production composition."""
    _verify_execution_inputs(plan, inputs)
    try:
        # Check that peers are installed without instantiating them here.
        import importlib.util

        from v2.control.composition import run_scenario

        if any(
            importlib.util.find_spec(f"v2.{p}") is None for p in ("simulation", "iot")
        ):
            raise ImportError("Missing peer package")
    except ImportError as exc:
        raise RuntimeError("Waiting for approved WP-01/02/03 integration") from exc
    binary = shutil.which("sumo")
    if not binary or not re.search(
        r"\bVersion\s+" + re.escape(c.SUMO_VERSION) + r"\b",
        subprocess.check_output([binary, "--version"], text=True),
    ):
        raise RuntimeError("Approved native SUMO executable 1.20.0 is required")
    with socket.create_connection((c.HOST, c.MQTT_PORT), timeout=2):
        pass
    if Path.cwd().resolve() != ROOT:
        raise ValueError(
            "Run the benchmark from the repository root (shared default DB path)"
        )
    logs.mkdir(parents=True, exist_ok=True)
    for i, entry in enumerate(plan["entries"], 1):
        spec = entry["spec"]
        run_id = spec["run_id"]
        if Path(c.DB_PATH).is_file():
            with read_transaction(c.DB_PATH) as db:
                if read_run(db, run_id) is not None:
                    print(
                        f"[{i}] Retaining previously recorded run {run_id}; not overwriting.",
                        flush=True,
                    )
                    continue
        print(
            f"[{i}/{len(plan['entries'])}] {spec['scenario']} / {spec['seed']} / {spec['policy']}",
            flush=True,
        )
        with (logs / f"{run_id}.log").open("x", encoding="utf-8") as log:
            with redirect_stdout(log), redirect_stderr(log):
                try:
                    info = run_scenario(spec)
                    print(json.dumps(info, sort_keys=True), flush=True)
                except BaseException as exc:
                    print(f"Execution stopped: {type(exc).__name__}: {exc}", flush=True)
                    raise
        print(f"  {info['state']}; log saved", flush=True)


def _intended_outcomes(spec: t.Spec) -> list[tuple]:
    return sorted(
        (d["id"], d["kind"], d["origin"], "J01", d["scheduled"])
        for d in expected_demand(spec["scenario"], spec["seed"])
    )


def paired_deltas(comparison: t.Comparison) -> list[dict]:
    result = []
    for seed in comparison["seeds"]:
        rows = {r["policy"]: r for r in comparison["rows"] if r["seed"] == seed}
        for baseline in ("fixed", "adaptive_v1"):
            values = {
                key: None
                if rows["adaptive_v2"][key] is None or rows[baseline][key] is None
                else rows["adaptive_v2"][key] - rows[baseline][key]
                for key in METRIC_DELTAS
            }
            worse = [
                key
                for key, value in values.items()
                if value is not None
                and ((key in HIGHER and value < 0) or (key in LOWER and value > 0))
            ]
            result.append(
                dict(
                    seed=seed,
                    baseline=baseline,
                    v2_minus_baseline=values,
                    unfavorable_metrics=worse,
                )
            )
    return result


def collect_report(path: str, plan: dict) -> dict:
    """Never manufacture results; include only complete comparable trios."""
    validate_plan(plan)
    valid = defaultdict(list)
    excluded = []
    expired = []
    geometry = None
    with read_transaction(path) as db:
        for entry in plan["entries"]:
            spec = entry["spec"]
            run_id = spec["run_id"]
            expired_in_run = []
            try:
                record = read_run(db, run_id)
                if record is None:
                    raise ValueError("Run not recorded")
                info, network = record
                if (
                    info["spec"] != spec
                    or info["input_hash"] != entry["input_hash"]
                    or info["revision"] != plan["revision"]
                    or info["sumo_version"] != plan["sumo_version"]
                ):
                    raise ValueError(
                        "Run metadata differs from planned inputs/revision"
                    )
                latest = read_frame(db, run_id)
                if latest is not None:
                    for event in latest["events"]:
                        if event["kind"] == "ambulance" and event["state"] == "expired":
                            item = dict(
                                run_id=run_id,
                                event_id=event["event_id"],
                                scenario=spec["scenario"],
                                seed=spec["seed"],
                                policy=spec["policy"],
                                individually_eligible=False,
                            )
                            expired.append(item)
                            expired_in_run.append(item)
                if info["state"] != "finished":
                    raise ValueError(
                        f"Run state {info['state']}: {info['reason'] or 'not completed'}"
                    )
                ticks = [
                    r[0]
                    for r in db.execute(
                        "SELECT tick FROM ticks WHERE run_id=? ORDER BY tick", (run_id,)
                    )
                ]
                if ticks != list(range(c.HORIZON)):
                    raise ValueError("Missing committed ticks")
                frames = [read_frame(db, run_id, tick) for tick in ticks]
                if any(f is None for f in frames):
                    raise ValueError("Missing committed frame")
                actual = sorted(
                    (o["id"], o["kind"], o["origin"], o["junction_id"], o["scheduled"])
                    for o in frames[-1]["outcomes"]
                )
                if actual != _intended_outcomes(spec):
                    raise ValueError(
                        "Recorded intended demand differs from the contract oracle"
                    )
                metrics_for_run(info, network, frames)
                if geometry is None:
                    geometry = network
                if geometry != network:
                    raise ValueError(
                        "Network geometry differs from other benchmark runs"
                    )
                for item in expired_in_run:
                    item["individually_eligible"] = True
                valid[(spec["scenario"], spec["seed"])].append(run_id)
            except (ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
                excluded.append(
                    dict(
                        run_id=run_id,
                        scenario=spec["scenario"],
                        seed=spec["seed"],
                        policy=spec["policy"],
                        reason=str(exc),
                    )
                )
    comparisons = []
    incomplete = []
    paired = 0
    for scenario, seed in cases(plan["mode"] == "pilot"):
        ids = valid[(scenario, seed)]
        if len(ids) != 3:
            incomplete.append(
                dict(
                    scenario=scenario,
                    seed=seed,
                    valid_runs=len(ids),
                    reason="Incomplete eligible policy trio",
                )
            )
            continue
        try:
            comparison = compare(path, ids)
        except (ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
            incomplete.append(
                dict(scenario=scenario, seed=seed, valid_runs=len(ids), reason=str(exc))
            )
            continue
        comparisons.append(
            dict(
                scenario=scenario,
                seed=seed,
                comparison=comparison,
                deltas=paired_deltas(comparison),
            )
        )
        paired += 3
    return {
        "kind": "wp05_benchmark_evidence",
        "mode": plan["mode"],
        "revision": plan["revision"],
        "sumo_version": plan["sumo_version"],
        "expected_runs": len(plan["entries"]),
        "individually_eligible_runs": sum(map(len, valid.values())),
        "paired_runs": paired,
        "expected_trios": len(plan["entries"]) // 3,
        "complete_trios": len(comparisons),
        "excluded_runs": excluded,
        "incomplete_trios": incomplete,
        "expired_emergencies": expired,
        "comparisons": comparisons,
    }


def markdown_report(report: dict) -> str:
    lines = [
        "# V2 benchmark evidence",
        f"Revision `{report['revision']}` · SUMO {report['sumo_version']} · {report['mode']}",
        f"Paired coverage: **{report['paired_runs']}/{report['expected_runs']} runs**, {report['complete_trios']}/{report['expected_trios']} complete trios.",
        "",
        "Only measured eligible runs are shown. Missing runs are not zero and no winner is assumed.",
        "",
        "| Scenario / seed | Policy | Scheduled | Inserted | Pending | Passed | Arrived | Unfinished | Throughput | Mean wait | Mean queue | Ambulance delay | Recovery |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def number(value):
        return (
            "—"
            if value is None
            else f"{value:.2f}"
            if isinstance(value, float)
            else str(value)
        )

    for group in report["comparisons"]:
        for row in group["comparison"]["rows"]:
            vals = [
                row[k]
                for k in (
                    "scheduled",
                    "inserted",
                    "pending",
                    "passed",
                    "arrived",
                    "unfinished",
                    "throughput_per_min",
                    "mean_wait_s",
                    "mean_queue",
                    "ambulance_delay_s",
                    "recovery_s",
                )
            ]
            lines.append(
                f"| {group['scenario']} / {group['seed']} | {row['policy']} | "
                + " | ".join(map(number, vals))
                + " |"
            )
    lines.extend(
        [
            "",
            "## Paired V2 deltas and unfavorable results",
            "The complete machine-readable metric deltas are in the JSON report.",
        ]
    )
    for group in report["comparisons"]:
        for delta in group["deltas"]:
            unfavorable = (
                ", ".join(delta["unfavorable_metrics"])
                or "none among applicable directional metrics"
            )
            values = delta["v2_minus_baseline"]
            lines.append(
                f"- {group['scenario']} / seed {group['seed']} versus {delta['baseline']}: throughput {number(values['throughput_per_min'])}; mean wait {number(values['mean_wait_s'])}; unfinished {number(values['unfinished'])}. Worse: {unfavorable}."
            )
    lines.extend(["", "## Exclusions and non-service"])
    for row in report["excluded_runs"]:
        lines.append(
            f"- Excluded {row['scenario']}/{row['seed']}/{row['policy']} ({row['run_id']}): {row['reason']}"
        )
    for row in report["incomplete_trios"]:
        lines.append(f"- Unpaired {row['scenario']}/{row['seed']}: {row['reason']}")
    for row in report["expired_emergencies"]:
        lines.append(
            f"- Ambulance expired without priority passage: {row['scenario']}/{row['seed']}/{row['policy']}"
        )
    if (
        not report["excluded_runs"]
        and not report["incomplete_trios"]
        and not report["expired_emergencies"]
    ):
        lines.append("None recorded.")
    lines.extend(
        [
            "",
            "## Limitations",
            "- SUMO timing baselines share this one-junction layout; these are not the legacy native V1 experiment.",
            "- At 180 seconds incomplete trips and insertion differences remain in the report. Mean waiting/travel use completed trips only.",
            "- Real browser, traffic-signal and fault acceptance evidence must come from the integrated team revision.",
            "- Preview/fixture results are not real SUMO performance measurements.",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="task", required=True)
    p = subs.add_parser("preview")
    p.add_argument("--pilot", action="store_true")
    p = subs.add_parser("plan")
    p.add_argument("--inputs", type=Path, default=DEFAULT_INPUTS)
    p.add_argument("--revision")
    p.add_argument("--pilot", action="store_true")
    p.add_argument("--output", type=Path, required=True)
    p = subs.add_parser("execute")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--logs", type=Path, required=True)
    p = subs.add_parser("report")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--db", default=c.DB_PATH)
    p.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.task == "preview":
            print(json.dumps(preview(args.pilot), indent=2))
            return 0
        if args.task == "plan":
            result = build_plan(
                args.inputs, args.revision or _revision(), pilot=args.pilot
            )
            _write_new(args.output, json.dumps(result, indent=2) + "\n")
            print(f"Verified {len(result['entries'])} planned runs: {args.output}")
            return 0
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        if args.task == "execute":
            execute(plan, DEFAULT_INPUTS, args.logs)
            return 0
        report = collect_report(args.db, plan)
        _write_new(
            args.output_dir / "benchmark-results.json",
            json.dumps(report, indent=2) + "\n",
        )
        _write_new(args.output_dir / "benchmark-results.md", markdown_report(report))
        print(
            f"Paired coverage {report['paired_runs']}/{report['expected_runs']} runs; report written"
        )
        return 0 if report["paired_runs"] == report["expected_runs"] else 1
    except (
        ValueError,
        OSError,
        RuntimeError,
        sqlite3.Error,
        subprocess.CalledProcessError,
        ET.ParseError,
    ) as exc:
        print(f"Benchmark: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Benchmark interrupted; retained recorded runs and logs", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
