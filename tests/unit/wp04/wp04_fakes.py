"""Test doubles and snapshot builders for WP-04 dashboard tests.

FakeDatabase mirrors the constructor, read_dashboard and close signatures of
WP-05's Database in CONTRACT.md section 3. Snapshots are built from the shared
JSON fixtures so they keep the contract's message shapes.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import config

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RUN_ID = "79fe0454-639e-4d57-9a37-bedf74cdfa87"
STARTED_AT = "2026-12-03T12:00:00.000Z"
# One second after the fixtures' tick 3, so fixture snapshots read as live.
FIXTURE_NOW = datetime(2026, 12, 3, 12, 0, 4, tzinfo=timezone.utc)


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def make_run(*, ended_at: str | None = None) -> dict:
    return {
        "run_id": RUN_ID,
        "mode": "adaptive",
        "seed": config.DEFAULT_SEED,
        "arrival_probabilities": dict(config.DEFAULT_ARRIVAL_PROBABILITIES),
        "started_at": STARTED_AT,
        "ended_at": ended_at,
    }


def make_reading(road: str, tick: int, timestamp: str, *, arrivals=0, departures=0, queue_length=0) -> dict:
    reading = load_fixture("sensor_reading")
    reading.update(
        tick=tick, timestamp=timestamp, road=road,
        arrivals=arrivals, departures=departures, queue_length=queue_length,
    )
    return reading


def make_open_run_without_ticks() -> dict:
    return {
        "run": make_run(),
        "system": None,
        "lights": None,
        "readings": {},
        "history": [],
        "metrics": None,
    }


def make_complete_snapshot(*, ended_at: str | None = None) -> dict:
    """A consistent snapshot at the fixtures' tick 3 with four road readings."""
    system = load_fixture("system_status")
    lights = load_fixture("light_status")
    tick, timestamp = system["tick"], system["timestamp"]
    readings = {
        road: make_reading(road, tick, timestamp, arrivals=1, queue_length=index + 1)
        for index, road in enumerate(config.ROADS)
    }
    return {
        "run": make_run(ended_at=ended_at),
        "system": system,
        "lights": lights,
        "readings": readings,
        "history": [readings[road] for road in config.ROADS],
        "metrics": {
            "ticks": 4, "arrived": 10, "departed": 0, "remaining": 10,
            "mean_wait_s": None, "max_wait_s": None,
            "throughput_vehicles_per_min": 0.0, "mean_total_queue": 5.5,
        },
    }


def tick_timestamp(tick: int) -> str:
    """Wire timestamp for a tick, one second after the run start per tick."""
    minutes, seconds = divmod(tick, 60)
    hours, minutes = divmod(minutes, 60)
    return f"2026-12-03T{12 + hours:02d}:{minutes:02d}:{seconds:02d}.000Z"


def make_history(first_tick: int, last_tick: int) -> list[dict]:
    """Readings for every tick and road, ordered by tick then road order.

    Each road's queue is tick + road index, so tests can check exact values.
    """
    return [
        make_reading(road, tick, tick_timestamp(tick), queue_length=tick + index)
        for tick in range(first_tick, last_tick + 1)
        for index, road in enumerate(config.ROADS)
    ]


class FakeDatabase:
    """Read-only stand-in for WP-05's Database that records its calls."""

    instances: list["FakeDatabase"] = []
    next_snapshot: dict | None = None
    next_error: Exception | None = None

    def __init__(self, path: str, *, read_only: bool = False) -> None:
        self.path = path
        self.read_only = read_only
        self.read_calls: list[dict] = []
        self.closed = False
        type(self).instances.append(self)

    def read_dashboard(self, run_id: str | None = None, *, history_ticks: int = 60):
        self.read_calls.append({"run_id": run_id, "history_ticks": history_ticks})
        if FakeDatabase.next_error is not None:
            raise FakeDatabase.next_error
        return copy.deepcopy(FakeDatabase.next_snapshot)

    def close(self) -> None:
        self.closed = True

    @classmethod
    def reset(cls, snapshot: dict | None = None, error: Exception | None = None) -> None:
        cls.instances = []
        cls.next_snapshot = snapshot
        cls.next_error = error
