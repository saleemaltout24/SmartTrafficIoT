"""WP-04 Streamlit dashboard for the SmartTrafficIoT intersection.

The dashboard only reads SQLite through WP-05's read-only ``Database`` reader.
It never writes to the database and never connects to MQTT.

The module has three layers: reading and classifying a snapshot, pure helpers
that turn a snapshot into display data (text, SVG, Plotly figure), and the
``_render_*`` functions that place the results on the Streamlit page.

Run from the repository root with ``python -m streamlit run dashboard.py``.
Set ``SMARTTRAFFIC_DB_PATH`` to read a database other than the default.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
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


def is_degraded(snapshot: DashboardSnapshot) -> bool:
    """True when the newest committed tick reported anything but running."""
    system = snapshot["system"]
    return system is not None and system["state"] != "running"


REASON_LABELS = {
    "mqtt_unavailable": "MQTT unavailable",
    "sensor_stale": "sensor data stale",
}


def degraded_reason(snapshot: DashboardSnapshot) -> str:
    """Readable reason for a degraded tick."""
    reason = snapshot["system"]["reason"]
    return REASON_LABELS.get(reason, reason or "unknown reason")


def state_message(state: str, snapshot: DashboardSnapshot | None, age_s: float | None) -> str:
    """Banner text for a classified snapshot."""
    if state == STATE_NO_RUN:
        return "Waiting for a run. Start the simulator with `python main.py`."
    if state == STATE_WAITING_FOR_TICKS:
        return "Run started. Waiting for the first tick to be saved."
    if state == STATE_ACTIVE:
        if snapshot and is_degraded(snapshot):
            return f"Live run, degraded: {degraded_reason(snapshot)}. Updating every second."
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
    """Read the database and decide which dashboard state to show.

    The reader raises ValueError when stored vehicle counts do not reconcile.
    """
    if not Path(db_path).is_file():
        return DashboardView(
            STATE_NO_DATABASE,
            f"Waiting for data. No database found at `{db_path}` yet.",
        )
    try:
        snapshot = load_snapshot(db_path, database_factory)
    except ReaderUnavailableError as error:
        return DashboardView(STATE_READER_UNAVAILABLE, f"Database reader missing: {error}.")
    except (sqlite3.Error, ValueError) as error:
        return DashboardView(STATE_READ_ERROR, f"Could not read `{db_path}`: {error}")
    if snapshot is None:
        return DashboardView(STATE_NO_RUN, state_message(STATE_NO_RUN, None, None))
    now = now or utc_now()
    age_s = snapshot_age_s(snapshot, now)
    state = classify_snapshot(snapshot, now)
    return DashboardView(state, state_message(state, snapshot, age_s), snapshot, age_s)


COLOR_ICONS = {"red": "🔴", "yellow": "🟡", "green": "🟢"}
# Road colors avoid the signal colors and stay apart for color-blind viewers.
ROAD_COLORS = {"north": "#4c9df5", "south": "#e76624", "east": "#22d3ee", "west": "#f472b6"}
ROAD_DASHES = {"north": "solid", "south": "dash", "east": "dot", "west": "dashdot"}
SIGNAL_COLORS = {"red": "#ff4d4f", "yellow": "#ffd02e", "green": "#2ee06f"}
GROUP_LABELS = {"ns": "North–South", "ew": "East–West"}
PHASE_LABELS = {"green": "Green", "yellow": "Yellow clearance", "all_red": "All red"}
MAX_VISIBLE_VEHICLES = 8  # Cars drawn per road. The full count is always shown.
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
    longest = 0
    for road in config.ROADS:
        ticks, queues = series.get(road, ([], []))
        longest = max(longest, *queues) if queues else longest
        figure.add_trace(go.Scatter(
            x=ticks, y=queues, mode="lines", name=road.capitalize(),
            line={"color": ROAD_COLORS[road], "width": 2.5, "dash": ROAD_DASHES[road]},
            hovertemplate="%{y} waiting",
        ))
    axis = {"gridcolor": "#22334f", "zeroline": False, "linecolor": "#3a4f70", "tickformat": "d"}
    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor="#101b30",
        plot_bgcolor="#101b30",
        font={"color": "#c9d5e6", "size": 14},
        xaxis={**axis, "title": "Simulation tick (1 tick = 1 simulated second)"},
        # Queues are whole vehicles, so small charts keep a readable 0-5 axis.
        yaxis={**axis, "title": "Vehicles waiting", "range": [0, max(5, longest * 1.1)]},
        legend={"orientation": "h", "x": 0, "y": 1.02, "xanchor": "left", "yanchor": "bottom"},
        hovermode="x unified",
        hoverlabel={"bgcolor": "#14213a", "font": {"color": "#f5f8fd"}},
        margin={"l": 60, "r": 24, "t": 56, "b": 56},
        height=380,
        uirevision="queue-history",  # Keep the viewer's zoom across refreshes.
    )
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


@dataclass(frozen=True)
class PhaseTiming:
    """Time information for the current phase that the snapshot supports."""

    text: str
    remaining_s: int | None = None


def phase_timing(snapshot: DashboardSnapshot, state: str) -> PhaseTiming:
    """Remaining simulated time, only where the contract makes it certain.

    Green and yellow have fixed lengths. All-red has only a minimum length, as
    the next green also needs a command. Data that is not live has no countdown.
    """
    lights, system = snapshot["lights"], snapshot["system"]
    if state != STATE_ACTIVE or lights is None or system is None:
        return PhaseTiming("Not live")
    elapsed = lights["tick"] - lights["phase_started_tick"]
    if lights["phase"] == "all_red":
        if not system["mqtt_ready"]:
            return PhaseTiming("Held (no MQTT)")
        if lights["ready_since_tick"] is None and elapsed < config.ALL_RED_S:
            return PhaseTiming(f"At least {config.ALL_RED_S - elapsed} s")
        return PhaseTiming("Awaiting command")
    length = lights["green_s"] if lights["phase"] == "green" else config.YELLOW_S
    if length is None or elapsed >= length:
        return PhaseTiming(UNAVAILABLE)
    return PhaseTiming(f"{length - elapsed} s", length - elapsed)


# Intersection drawing. Each approach is drawn as the north arm, pointing down
# towards the center, then rotated. Traffic keeps to the right.
SVG_WIDTH, SVG_HEIGHT = 1000, 700
CENTER_X, CENTER_Y = SVG_WIDTH // 2, SVG_HEIGHT // 2
ROAD_HALF_WIDTH = 66
LANE_X = CENTER_X - ROAD_HALF_WIDTH // 2
BOX_TOP = CENTER_Y - ROAD_HALF_WIDTH
STOP_Y = BOX_TOP - 34
CAR_PITCH = 30
ARM_ROTATION = {"north": 0, "east": 90, "south": 180, "west": 270}
SIGNAL_POSITION = {"north": (400, 226), "south": (600, 474), "east": (622, 232), "west": (378, 468)}
PLATE_POSITION = {"north": (584, 18), "south": (236, 602), "east": (812, 432), "west": (8, 188)}


def visible_vehicles(queue_length: int | None) -> int:
    """Cars to draw for a queue. Larger queues are capped."""
    return min(max(queue_length or 0, 0), MAX_VISIBLE_VEHICLES)


def _car_svg(road: str, index: int) -> str:
    """One waiting car facing the stop line. Index 0 is the head of the queue."""
    x, y = LANE_X - 12, STOP_Y - CAR_PITCH * (index + 1)
    return (
        f'<g class="vehicle" data-road="{road}">'
        f'<rect x="{x}" y="{y}" width="24" height="26" rx="7" fill="{ROAD_COLORS[road]}"/>'
        f'<rect x="{x + 4}" y="{y + 15}" width="16" height="5" rx="2" fill="#0b1424"/>'
        f'<rect x="{x + 5}" y="{y + 3}" width="14" height="4" rx="2" fill="#0b1424"/>'
        f'<circle cx="{x + 5}" cy="{y + 24}" r="2" fill="#fff8d6"/>'
        f'<circle cx="{x + 19}" cy="{y + 24}" r="2" fill="#fff8d6"/></g>'
    )


def _arm_svg(row: RoadRow) -> str:
    """Road surface, markings and queued cars for one approach."""
    left = CENTER_X - ROAD_HALF_WIDTH
    top = CENTER_Y - SVG_WIDTH  # Long enough for every rotation. The view clips it.
    stripes = "".join(
        f'<rect x="{left + 6 + 13 * n}" y="{BOX_TOP - 24}" width="7" height="18" fill="#dfe6ee"/>'
        for n in range(10)
    )
    cars = "".join(_car_svg(row.road, n) for n in range(visible_vehicles(row.queue_length)))
    return (
        f'<g class="road" data-road="{row.road}" '
        f'transform="rotate({ARM_ROTATION[row.road]} {CENTER_X} {CENTER_Y})">'
        f'<rect x="{left - 5}" y="{top}" width="{2 * ROAD_HALF_WIDTH + 10}" '
        f'height="{BOX_TOP - top}" fill="#8794a6"/>'
        f'<rect x="{left}" y="{top}" width="{2 * ROAD_HALF_WIDTH}" '
        f'height="{CENTER_Y - top}" fill="#2c3440"/>'
        f'<line x1="{CENTER_X}" y1="{STOP_Y}" x2="{CENTER_X}" y2="{top}" '
        'stroke="#e3c35a" stroke-width="3" stroke-dasharray="18 14"/>'
        f'{stripes}'
        f'<line class="stop-line" x1="{left + 2}" y1="{STOP_Y}" x2="{CENTER_X - 2}" y2="{STOP_Y}" '
        'stroke="#ffffff" stroke-width="6"/>'
        f'{cars}</g>'
    )


def _signal_svg(row: RoadRow) -> str:
    """Three-lamp signal head. Lamp position and text repeat the color."""
    x, y = SIGNAL_POSITION[row.road]
    lamps = "".join(
        f'<circle class="lamp {"on" if color == row.color else "off"}" data-color="{color}" '
        f'cx="{x}" cy="{y - 24 + 24 * n}" r="9.5" '
        f'fill="{SIGNAL_COLORS[color] if color == row.color else "#2a3342"}"/>'
        for n, color in enumerate(("red", "yellow", "green"))
    )
    on_left = x < CENTER_X
    return (
        f'<g class="signal" data-road="{row.road}" data-color="{row.color}">'
        f'<rect x="{x - 16}" y="{y - 40}" width="32" height="80" rx="9" fill="#060b14" '
        'stroke="#5b6b83" stroke-width="2"/>'
        f'{lamps}<text x="{x - 24 if on_left else x + 24}" y="{y + 6}" font-size="17" font-weight="700" '
        f'fill="{SIGNAL_COLORS.get(row.color, "#e6edf7")}" '
        f'text-anchor="{"end" if on_left else "start"}">{row.color.upper()}</text></g>'
    )


def _plate_svg(row: RoadRow) -> str:
    """Road name with the exact queue count, plus the cars not drawn."""
    x, y = PLATE_POSITION[row.road]
    hidden = (row.queue_length or 0) - visible_vehicles(row.queue_length)
    more = f" (+{hidden} not drawn)" if hidden > 0 else ""
    return (
        f'<g class="plate" data-road="{row.road}" data-queue="{_format_number(row.queue_length)}">'
        f'<rect x="{x}" y="{y}" width="180" height="80" rx="12" fill="#0b1424" '
        f'stroke="{ROAD_COLORS[row.road]}" stroke-width="2.5"/>'
        f'<text x="{x + 14}" y="{y + 29}" font-size="18" font-weight="700" fill="#f5f8fd">'
        f'{row.road.upper()}</text>'
        f'<text x="{x + 166}" y="{y + 33}" font-size="28" font-weight="700" fill="#f5f8fd" '
        f'text-anchor="end">{_format_number(row.queue_length)}</text>'
        f'<text x="{x + 14}" y="{y + 60}" font-size="15" fill="#c9d5e6">waiting{more}</text></g>'
    )


def _center_svg(snapshot: DashboardSnapshot, timing: PhaseTiming) -> str:
    """Current phase inside the junction, with a countdown when it is known."""
    lights = snapshot["lights"]
    if lights is None:
        top, color = "NO SIGNAL", "#e6edf7"
    elif lights["active_group"] is None:
        top, color = "ALL RED", SIGNAL_COLORS["red"]
    else:
        top, color = GROUP_LABELS[lights["active_group"]], SIGNAL_COLORS[lights["phase"]]
    countdown = "" if timing.remaining_s is None else (
        f'<text class="countdown" x="{CENTER_X}" y="{CENTER_Y + 24}" font-size="30" font-weight="700" '
        f'fill="#f5f8fd" text-anchor="middle">{timing.remaining_s} s</text>'
    )
    return (
        f'<rect x="{CENTER_X - 60}" y="{CENTER_Y - 42}" width="120" height="84" rx="14" fill="#0b1424" '
        f'stroke="{color}" stroke-width="3"/>'
        f'<text x="{CENTER_X}" y="{CENTER_Y - 12 if countdown else CENTER_Y + 6}" font-size="17" '
        f'font-weight="700" fill="{color}" text-anchor="middle">{top}</text>{countdown}'
    )


BADGES = {
    STATE_ACTIVE: ("LIVE", "#2ee06f"),
    STATE_STALE: ("STALE, LAST KNOWN STATE", "#ffd02e"),
    STATE_FINISHED: ("FINISHED, LAST SAVED TICK", "#a5b4c9"),
}


def intersection_html(snapshot: DashboardSnapshot, state: str) -> str:
    """Top-down SVG of the intersection, drawn only from the snapshot."""
    rows = road_rows(snapshot)
    badge, badge_color = BADGES.get(state, ("NOT LIVE", "#a5b4c9"))
    if state == STATE_ACTIVE and is_degraded(snapshot):
        badge, badge_color = "LIVE, DEGRADED", "#ffd02e"
    summary = ", ".join(
        f"{row.road} {row.color} with {_format_number(row.queue_length)} waiting" for row in rows
    )
    scene = "".join((
        f'<rect width="{SVG_WIDTH}" height="{SVG_HEIGHT}" fill="#10241f"/>',
        *(_arm_svg(row) for row in rows),
        f'<rect x="{CENTER_X - ROAD_HALF_WIDTH}" y="{BOX_TOP}" width="{2 * ROAD_HALF_WIDTH}" '
        f'height="{2 * ROAD_HALF_WIDTH}" fill="#343d4a"/>',
        *(_signal_svg(row) for row in rows),
        *(_plate_svg(row) for row in rows),
        _center_svg(snapshot, phase_timing(snapshot, state)),
    ))
    return (
        f'<div class="st-intersection{"" if state == STATE_ACTIVE else " not-live"}">'
        f'<svg viewBox="0 0 {SVG_WIDTH} {SVG_HEIGHT}" role="img" '
        f'aria-label="{escape(f"{badge}: {summary}")}" font-family="Segoe UI, Arial, sans-serif">'
        f'<g class="scene">{scene}</g>'
        f'<circle cx="28" cy="32" r="8" fill="{badge_color}"/>'
        f'<text x="46" y="38" font-size="18" font-weight="700" fill="{badge_color}">{badge}</text>'
        '</svg></div>'
    )


def phase_items(snapshot: DashboardSnapshot, state: str) -> list[tuple[str, str]]:
    """Labels and values for the signal summary above the intersection."""
    lights = snapshot["lights"]
    if lights is None:
        return []
    return [
        ("Active group", GROUP_LABELS.get(lights["active_group"], "None")),
        ("Phase", PHASE_LABELS[lights["phase"]]),
        ("Time left", phase_timing(snapshot, state).text),
        ("Next group", GROUP_LABELS[lights["next_group"]]),
    ]


def phase_html(items: list[tuple[str, str]]) -> str:
    cells = "".join(f"<div><span>{escape(k)}</span><strong>{escape(v)}</strong></div>" for k, v in items)
    return f'<div class="st-phase">{cells}</div>'


def _render_road_card(row: RoadRow) -> None:
    with st.container(border=True):
        icon = COLOR_ICONS.get(row.color, "⚪")
        st.markdown(f"#### {icon} {row.road.capitalize()} · {row.color}")
        columns = st.columns(3)
        columns[0].metric("Waiting queue", _format_number(row.queue_length))
        columns[1].metric("Arrivals this tick", _format_number(row.arrivals))
        columns[2].metric("Departures this tick", _format_number(row.departures))


def _render_intersection(view: DashboardView) -> None:
    snapshot = view.snapshot
    st.subheader("Live intersection" if view.state == STATE_ACTIVE else "Intersection (not live)")
    columns = st.columns([11, 10], gap="medium")
    with columns[0]:
        # st.html removes SVG, so use Markdown. The HTML comes only from this module.
        st.markdown(
            phase_html(phase_items(snapshot, view.state)) + intersection_html(snapshot, view.state),
            unsafe_allow_html=True,
        )
    with columns[1]:
        _render_road_cards(snapshot)


def _render_road_cards(snapshot: DashboardSnapshot) -> None:
    for row in road_rows(snapshot):
        _render_road_card(row)


def _render_queue_chart(snapshot: DashboardSnapshot) -> None:
    st.subheader(f"Queue history (last {config.DASHBOARD_HISTORY_TICKS} ticks)")
    series = queue_history(snapshot["history"])
    if not any(ticks for ticks, _ in series.values()):
        st.info("No queue history yet.")
        return
    st.plotly_chart(queue_figure(series), use_container_width=True, theme=None, key="queue_history")


def _render_metrics(snapshot: DashboardSnapshot) -> None:
    st.subheader("Performance overview")
    metrics = snapshot["metrics"]
    items = dict(metric_items(metrics))
    items["Remaining queue (vehicles)"] = remaining_queue(metrics)
    # Two rows of four: vehicle flow first, then waiting and run length.
    for labels in KPI_ROWS:
        columns = st.columns(len(labels))
        for index, label in enumerate(labels):
            columns[index].metric(label, items[label])
    if metrics is None:
        st.caption("Metrics are not available for this run yet.")
    elif metrics["mean_wait_s"] is None:
        st.caption("Wait times appear once at least one vehicle has departed.")


KPI_ROWS = (
    ("Arrived", "Departed", "Remaining queue (vehicles)", "Throughput (veh/min)"),
    ("Mean wait", "Max wait", "Mean total queue (veh)", "Ticks"),
)


STATUS_LABELS = {
    STATE_WAITING_FOR_TICKS: "Waiting",
    STATE_ACTIVE: "Live",
    STATE_STALE: "Stale",
    STATE_FINISHED: "Finished",
}


def format_utc(moment: datetime) -> str:
    """Display a UTC time to the second, for example 2026-12-03 12:00:03 UTC."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def health_labels(view: DashboardView) -> tuple[str, str]:
    """System health and MQTT text. Only a live run may look healthy."""
    if view.state == STATE_FINISHED:
        return "Run ended", "Not live"
    if view.state == STATE_STALE:
        return "Unknown", "Unknown"
    system = view.snapshot["system"]
    if system is None:
        return "Waiting", "Waiting"
    mqtt = "Connected" if system["mqtt_ready"] else "Disconnected"
    if is_degraded(view.snapshot):
        return "Degraded", mqtt  # The banner names the reason.
    return "Running", mqtt


def _render_run_summary(view: DashboardView) -> None:
    snapshot = view.snapshot
    run = snapshot["run"]
    system = snapshot["system"]
    health, mqtt = health_labels(view)
    last_update = parse_wire_timestamp(last_update_timestamp(snapshot))
    columns = st.columns(6)
    columns[0].metric("Status", STATUS_LABELS.get(view.state, view.state))
    columns[1].metric("Mode", run["mode"].capitalize())
    columns[2].metric("System health", health)
    columns[3].metric("MQTT", mqtt)
    columns[4].metric("Simulation tick", "-" if system is None else system["tick"])
    columns[5].metric("Last update (UTC)", last_update.strftime("%H:%M:%S"))
    age = "" if view.age_s is None else f" · last update {format_utc(last_update)}, {view.age_s:.0f} s ago"
    st.caption(f"Run {run['run_id']} · seed {run['seed']} · started {run['started_at']}{age}")


def render_view(view: DashboardView) -> None:
    """Draw a dashboard view with Streamlit."""
    if view.state in (STATE_NO_DATABASE, STATE_NO_RUN, STATE_WAITING_FOR_TICKS, STATE_FINISHED):
        st.info(view.message)
    elif view.state in (STATE_READER_UNAVAILABLE, STATE_READ_ERROR):
        st.error(view.message)
    elif view.state == STATE_STALE or (view.snapshot is not None and is_degraded(view.snapshot)):
        st.warning(view.message)
    else:
        st.success(view.message)

    if view.snapshot is None:
        return
    _render_run_summary(view)
    if has_ticks(view.snapshot):
        _render_intersection(view)
        _render_metrics(view.snapshot)
        _render_queue_chart(view.snapshot)


def refresh_view(db_path: str) -> None:
    """Re-read the database once and redraw the current time and view."""
    st.caption(f"Now: {format_utc(utc_now())} · refreshes every {config.DASHBOARD_REFRESH_S} s")
    render_view(build_view(db_path))


# Streamlit reruns only this fragment every DASHBOARD_REFRESH_S seconds, so the
# page refreshes itself without reloading the whole app.
_live_view = st.fragment(run_every=config.DASHBOARD_REFRESH_S)(refresh_view)


STYLESHEET = Path(__file__).resolve().parent / "assets" / "dashboard.css"


def _apply_styles() -> None:
    """Add the dark theme once per page load, outside the refreshing fragment."""
    if STYLESHEET.is_file():
        st.markdown(f"<style>{STYLESHEET.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


def render_dashboard(db_path: str = config.DEFAULT_DB_PATH) -> None:
    """Render the SmartTrafficIoT dashboard for the database at db_path."""
    st.set_page_config(page_title="SmartTrafficIoT dashboard", layout="wide")
    _apply_styles()
    st.title("SmartTrafficIoT intersection")
    _live_view(db_path)


if __name__ == "__main__":
    render_dashboard(resolve_db_path())
