"""WP-04 Streamlit dashboard for the SmartTrafficIoT intersection.

The dashboard only reads SQLite through WP-05's read-only ``Database`` reader.
It never writes to the database and never connects to MQTT.

Run from the repository root with ``python -m streamlit run dashboard.py``.
Set ``SMARTTRAFFIC_DB_PATH`` to read a database other than the default.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import plotly.graph_objects as go
import streamlit as st

import config
from contracts import DashboardSnapshot, Metrics, SensorReading

# View states shown by the dashboard.
STATE_NO_DATABASE = "no_database"
STATE_READER_UNAVAILABLE = "reader_unavailable"
STATE_READ_ERROR = "read_error"
STATE_NO_RUN = "no_run"
STATE_WAITING_FOR_TICKS = "waiting_for_ticks"
STATE_ACTIVE = "active"
STATE_STALE = "stale"
STATE_FINISHED = "finished"

# A factory that opens a read-only database, matching WP-05's constructor.
DatabaseFactory = Callable[..., Any]


class ReaderUnavailableError(RuntimeError):
    """Raised when WP-05's database reader cannot be imported yet."""


@dataclass(frozen=True)
class DashboardView:
    """Everything the page needs to decide what to show, without Streamlit."""

    state: str
    message: str
    snapshot: DashboardSnapshot | None = None
    age_s: float | None = None


def resolve_db_path(environ: Mapping[str, str] | None = None) -> str:
    """Return the database path from SMARTTRAFFIC_DB_PATH, or the default."""
    environ = os.environ if environ is None else environ
    return environ.get(config.DASHBOARD_DB_ENV_VAR) or config.DEFAULT_DB_PATH


def _default_database_factory() -> DatabaseFactory:
    """Import WP-05's Database only when the dashboard needs it."""
    try:
        from database import Database
    except ImportError as error:
        raise ReaderUnavailableError(
            "database.py (WP-05) is not available yet"
        ) from error
    return Database


def load_snapshot(
    db_path: str, database_factory: DatabaseFactory | None = None
) -> DashboardSnapshot | None:
    """Read the newest run's dashboard snapshot through a read-only reader.

    Returns None when the reader finds no run. The caller checks that the
    database file exists first, so a missing file is never created.
    """
    factory = database_factory or _default_database_factory()
    database = factory(db_path, read_only=True)
    try:
        return database.read_dashboard(history_ticks=config.DASHBOARD_HISTORY_TICKS)
    finally:
        database.close()


def has_ticks(snapshot: DashboardSnapshot) -> bool:
    """Return True once the run has at least one committed tick."""
    return snapshot["system"] is not None


def utc_now() -> datetime:
    """Current wall-clock time in UTC. Tests pass their own time instead."""
    return datetime.now(timezone.utc)


def parse_wire_timestamp(timestamp: str) -> datetime:
    """Parse a contract timestamp such as 2026-12-03T12:00:03.000Z as UTC."""
    return datetime.strptime(timestamp, config.WIRE_TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)


def last_update_timestamp(snapshot: DashboardSnapshot) -> str:
    """Newest committed tick time, or the run start when there are no ticks."""
    system = snapshot["system"]
    return system["timestamp"] if system is not None else snapshot["run"]["started_at"]


def snapshot_age_s(snapshot: DashboardSnapshot, now: datetime) -> float:
    """Wall-clock seconds since the last update. Clock skew never goes below zero."""
    age = (now - parse_wire_timestamp(last_update_timestamp(snapshot))).total_seconds()
    return max(age, 0.0)


def classify_snapshot(snapshot: DashboardSnapshot | None, now: datetime | None = None) -> str:
    """Name the dashboard state for a snapshot returned by the reader.

    A finished run is always historical. An open run is stale when its last
    update is more than DASHBOARD_STALE_S seconds old; exactly that age is
    still live.
    """
    if snapshot is None:
        return STATE_NO_RUN
    if snapshot["run"]["ended_at"] is not None:
        return STATE_FINISHED
    if snapshot_age_s(snapshot, now or utc_now()) > config.DASHBOARD_STALE_S:
        return STATE_STALE
    if not has_ticks(snapshot):
        return STATE_WAITING_FOR_TICKS
    return STATE_ACTIVE


def state_message(state: str, snapshot: DashboardSnapshot | None, age_s: float | None) -> str:
    """Banner text for a classified snapshot."""
    if state == STATE_NO_RUN:
        return "Waiting for a run. Start the simulator with `python main.py`."
    if state == STATE_WAITING_FOR_TICKS:
        return "Run started. Waiting for the first tick to be saved."
    if state == STATE_ACTIVE:
        return "Live run. Updating every second."
    if state == STATE_STALE:
        what = "last saved tick" if snapshot and has_ticks(snapshot) else "run start"
        return (
            f"Stale: no new data for {age_s:.0f} s since the {what}. "
            "The simulator may have stopped or crashed. Showing the last committed snapshot."
        )
    ended_at = snapshot["run"]["ended_at"] if snapshot else None
    return f"Finished run (ended {ended_at} UTC). Showing its last committed snapshot as history."


def build_view(
    db_path: str,
    database_factory: DatabaseFactory | None = None,
    now: datetime | None = None,
) -> DashboardView:
    """Read the database and decide which dashboard state to show."""
    if not Path(db_path).is_file():
        return DashboardView(
            STATE_NO_DATABASE,
            f"Waiting for data. No database found at `{db_path}` yet.",
        )
    try:
        snapshot = load_snapshot(db_path, database_factory)
    except ReaderUnavailableError as error:
        return DashboardView(STATE_READER_UNAVAILABLE, f"Database reader missing: {error}.")
    except sqlite3.Error as error:
        return DashboardView(STATE_READ_ERROR, f"Could not read `{db_path}`: {error}")
    if snapshot is None:
        return DashboardView(STATE_NO_RUN, state_message(STATE_NO_RUN, None, None))
    now = now or utc_now()
    age_s = snapshot_age_s(snapshot, now)
    state = classify_snapshot(snapshot, now)
    return DashboardView(state, state_message(state, snapshot, age_s), snapshot, age_s)


COLOR_ICONS = {"red": "🔴", "yellow": "🟡", "green": "🟢"}
UNKNOWN_COLOR = "unknown"
UNAVAILABLE = "n/a"


@dataclass(frozen=True)
class RoadRow:
    """One road's applied light and latest counts for the intersection view."""

    road: str
    color: str
    arrivals: int | None
    departures: int | None
    queue_length: int | None


def road_rows(snapshot: DashboardSnapshot) -> list[RoadRow]:
    """Return one row per road in config.ROADS order.

    Colors come from the applied light status, never from a requested command.
    """
    lights = snapshot["lights"]
    readings = snapshot["readings"]
    rows = []
    for road in config.ROADS:
        color = lights["lights"][road] if lights is not None else UNKNOWN_COLOR
        reading = readings.get(road)
        rows.append(RoadRow(
            road=road,
            color=color,
            arrivals=reading["arrivals"] if reading else None,
            departures=reading["departures"] if reading else None,
            queue_length=reading["queue_length"] if reading else None,
        ))
    return rows


def queue_history(
    history: list[SensorReading], max_ticks: int = config.DASHBOARD_HISTORY_TICKS
) -> dict[str, tuple[list[int], list[int]]]:
    """Group readings into per-road (ticks, queue lengths) for the newest ticks.

    Keeps at most max_ticks distinct ticks, sorted oldest to newest, so the
    chart does not depend on the reader's row order.
    """
    newest_ticks = sorted({reading["tick"] for reading in history})[-max_ticks:]
    kept = set(newest_ticks)
    series: dict[str, tuple[list[int], list[int]]] = {road: ([], []) for road in config.ROADS}
    for reading in sorted(history, key=lambda item: item["tick"]):
        if reading["tick"] in kept and reading["road"] in series:
            ticks, queues = series[reading["road"]]
            ticks.append(reading["tick"])
            queues.append(reading["queue_length"])
    return series


def queue_figure(series: dict[str, tuple[list[int], list[int]]]) -> go.Figure:
    """Build the Plotly line chart of queue length by road."""
    figure = go.Figure()
    for road in config.ROADS:
        ticks, queues = series.get(road, ([], []))
        figure.add_trace(go.Scatter(x=ticks, y=queues, mode="lines", name=road.capitalize()))
    figure.update_layout(
        xaxis_title="Tick (s)",
        yaxis_title="Vehicles waiting",
        legend_title="Road",
        margin={"l": 10, "r": 10, "t": 30, "b": 10},
        height=360,
    )
    figure.update_yaxes(rangemode="tozero")
    return figure


def _format_number(value: float | int | None, unit: str = "", digits: int = 1) -> str:
    if value is None:
        return UNAVAILABLE
    text = str(value) if isinstance(value, int) else f"{value:.{digits}f}"
    return f"{text}{unit}"


def metric_items(metrics: Metrics | None) -> list[tuple[str, str]]:
    """Label and display text for each run metric. None shows as n/a."""
    metrics = metrics or {}
    return [
        ("Ticks", _format_number(metrics.get("ticks"))),
        ("Arrived", _format_number(metrics.get("arrived"))),
        ("Departed", _format_number(metrics.get("departed"))),
        ("Mean wait", _format_number(metrics.get("mean_wait_s"), " s")),
        ("Max wait", _format_number(metrics.get("max_wait_s"), " s")),
        ("Throughput (veh/min)", _format_number(metrics.get("throughput_vehicles_per_min"))),
        ("Mean total queue (veh)", _format_number(metrics.get("mean_total_queue"))),
    ]


def remaining_queue(metrics: Metrics | None) -> str:
    """Vehicles still waiting at the end of the committed ticks."""
    return _format_number(metrics["remaining"] if metrics else None)


def _render_intersection(snapshot: DashboardSnapshot) -> None:
    st.subheader("Intersection")
    lights = snapshot["lights"]
    if lights is not None:
        group = lights["active_group"] or "none"
        st.caption(f"Applied phase: {lights['phase']} · active group: {group} · next group: {lights['next_group']}")
    for column, row in zip(st.columns(len(config.ROADS)), road_rows(snapshot)):
        with column:
            icon = COLOR_ICONS.get(row.color, "⚪")
            st.markdown(f"### {icon} {row.road.capitalize()}")
            st.markdown(f"**Light:** {row.color}")
            st.metric("Arrivals this tick", _format_number(row.arrivals))
            st.metric("Departures this tick", _format_number(row.departures))
            st.metric("Waiting queue", _format_number(row.queue_length))


def _render_queue_chart(snapshot: DashboardSnapshot) -> None:
    st.subheader(f"Queue history (last {config.DASHBOARD_HISTORY_TICKS} ticks)")
    series = queue_history(snapshot["history"])
    if not any(ticks for ticks, _ in series.values()):
        st.info("No queue history yet.")
        return
    st.plotly_chart(queue_figure(series), use_container_width=True)


def _render_metrics(snapshot: DashboardSnapshot) -> None:
    st.subheader("Run metrics")
    metrics = snapshot["metrics"]
    st.metric("Remaining queue (vehicles)", remaining_queue(metrics))
    items = metric_items(metrics)
    for column, (label, value) in zip(st.columns(len(items)), items):
        column.metric(label, value)
    if metrics is None:
        st.caption("Metrics are not available for this run yet.")
    elif metrics["mean_wait_s"] is None:
        st.caption("Wait times appear once at least one vehicle has departed.")


STATUS_LABELS = {
    STATE_WAITING_FOR_TICKS: "Waiting",
    STATE_ACTIVE: "Live",
    STATE_STALE: "Stale",
    STATE_FINISHED: "Finished",
}


def format_utc(moment: datetime) -> str:
    """Display a UTC time to the second, for example 2026-12-03 12:00:03 UTC."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _render_run_summary(view: DashboardView) -> None:
    snapshot = view.snapshot
    run = snapshot["run"]
    system = snapshot["system"]
    columns = st.columns(5)
    columns[0].metric("Status", STATUS_LABELS.get(view.state, view.state))
    columns[1].metric("Mode", run["mode"])
    if system is None:
        columns[2].metric("Health", "waiting")
        columns[3].metric("Tick", "-")
    else:
        health = system["state"] if system["reason"] is None else f"{system['state']} ({system['reason']})"
        columns[2].metric("Health", health)
        columns[3].metric("Tick", system["tick"])
    last_update = parse_wire_timestamp(last_update_timestamp(snapshot))
    columns[4].metric("Last update (UTC)", last_update.strftime("%H:%M:%S"))
    age = "" if view.age_s is None else f" · last update {format_utc(last_update)}, {view.age_s:.0f} s ago"
    st.caption(f"Run {run['run_id']} · seed {run['seed']} · started {run['started_at']}{age}")


def render_view(view: DashboardView) -> None:
    """Draw a dashboard view with Streamlit."""
    if view.state in (STATE_NO_DATABASE, STATE_NO_RUN, STATE_WAITING_FOR_TICKS, STATE_FINISHED):
        st.info(view.message)
    elif view.state in (STATE_READER_UNAVAILABLE, STATE_READ_ERROR):
        st.error(view.message)
    elif view.state == STATE_STALE:
        st.warning(view.message)
    else:
        st.success(view.message)

    if view.snapshot is None:
        return
    _render_run_summary(view)
    if has_ticks(view.snapshot):
        _render_intersection(view.snapshot)
        _render_queue_chart(view.snapshot)
        _render_metrics(view.snapshot)


def refresh_view(db_path: str) -> None:
    """Re-read the database once and redraw the current time and view."""
    st.caption(f"Now: {format_utc(utc_now())} · refreshes every {config.DASHBOARD_REFRESH_S} s")
    render_view(build_view(db_path))


# Streamlit reruns only this fragment every DASHBOARD_REFRESH_S seconds, so the
# page refreshes itself without reloading the whole app.
_live_view = st.fragment(run_every=config.DASHBOARD_REFRESH_S)(refresh_view)


def render_dashboard(db_path: str = config.DEFAULT_DB_PATH) -> None:
    """Render the SmartTrafficIoT dashboard for the database at db_path."""
    st.set_page_config(page_title="SmartTrafficIoT dashboard", layout="wide")
    st.title("SmartTrafficIoT intersection")
    _live_view(db_path)


if __name__ == "__main__":
    render_dashboard(resolve_db_path())
