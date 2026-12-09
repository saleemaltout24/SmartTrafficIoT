"""Compare completed fixed and adaptive simulation runs."""

import argparse
import json
import sqlite3
import sys

from config import ROADS
from contracts import Metrics, Mode
from database import Database, _read_metrics


def _check_ticks(connection: sqlite3.Connection, run_id: str, tick_count: int) -> None:
    previous_ready = False
    ticks = connection.execute(
        """
        SELECT tick, system_state, mqtt_ready, reason, phase, phase_started_tick, ready_since_tick
        FROM ticks WHERE run_id = ? ORDER BY tick
        """,
        (run_id,),
    )
    for expected_tick, row in enumerate(ticks):
        tick, state, mqtt_ready, reason, phase, phase_started, ready_since = row
        expected_health = ("degraded", 1, "sensor_stale") if tick == 0 else ("running", 1, None)
        if tick != expected_tick or (state, mqtt_ready, reason) != expected_health:
            raise ValueError(f"Run {run_id} has a missing tick or unexpected health at tick {tick}")
        if previous_ready and (phase != "green" or phase_started != tick):
            raise ValueError(f"Run {run_id} did not start green after readiness at tick {tick - 1}")
        previous_ready = phase == "all_red" and ready_since is not None

    samples = connection.execute(
        "SELECT COUNT(*) FROM sensor_readings WHERE run_id = ? AND road IN (?, ?, ?, ?)",
        (run_id, *ROADS),
    ).fetchone()[0]
    if samples != tick_count * len(ROADS):
        raise ValueError(f"Run {run_id} has missing road readings")


def compare_runs(db: Database, fixed_run_id: str, adaptive_run_id: str) -> dict[Mode, Metrics]:
    """Return whole-run metrics for a contract-compatible pair."""
    connection = db._connect()
    with connection:
        connection.execute("BEGIN")
        settings = []
        counts = []
        pairs: tuple[tuple[Mode, str], ...] = (("fixed", fixed_run_id), ("adaptive", adaptive_run_id))
        for mode, run_id in pairs:
            row = connection.execute(
                """
                SELECT mode, seed, arrival_probabilities_json, ended_at
                FROM runs WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            stored_mode, seed, probabilities, ended_at = row
            if stored_mode != mode or ended_at is None:
                raise ValueError(f"Run {run_id} must be a finished {mode} run")
            settings.append((seed, json.loads(probabilities)))
            counts.append(connection.execute(
                "SELECT COUNT(*) FROM ticks WHERE run_id = ?", (run_id,),
            ).fetchone()[0])

        if settings[0] != settings[1]:
            raise ValueError("Runs must use the same seed and arrival probabilities")
        if counts[0] != counts[1] or counts[0] < 2:
            raise ValueError("Runs must have the same tick count and at least two ticks")
        for _, run_id in pairs:
            _check_ticks(connection, run_id, counts[0])
        mismatch = connection.execute(
            """
            SELECT fixed.tick, fixed.road
            FROM sensor_readings AS fixed
            LEFT JOIN sensor_readings AS adaptive
              ON adaptive.run_id = ? AND adaptive.tick = fixed.tick AND adaptive.road = fixed.road
            WHERE fixed.run_id = ? AND (adaptive.arrivals IS NULL OR fixed.arrivals != adaptive.arrivals)
            ORDER BY fixed.tick, fixed.road LIMIT 1
            """,
            (adaptive_run_id, fixed_run_id),
        ).fetchone()
        if mismatch is not None:
            tick, road = mismatch
            raise ValueError(f"Arrivals differ at tick {tick} on {road}")
        return {mode: _read_metrics(connection, run_id) for mode, run_id in pairs}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, metavar="PATH", help="SQLite database path")
    parser.add_argument("--fixed", required=True, metavar="ID", help="Fixed run ID")
    parser.add_argument("--adaptive", required=True, metavar="ID", help="Adaptive run ID")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code

    try:
        db = Database(args.db, read_only=True)
        try:
            metrics = compare_runs(db, args.fixed, args.adaptive)
        finally:
            db.close()
    except KeyError as exc:
        print(f"Run not found: {exc.args[0]}", file=sys.stderr)
        return 1
    except (sqlite3.Error, ValueError, OSError) as exc:
        print(f"Comparison failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(metrics))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
