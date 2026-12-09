"""Virtual traffic lights for the simulated four-way intersection (WP-03).

The actuator owns every applied light colour. Main drives it with explicit,
consecutive ticks:

1. ``advance(tick=..., enabled=...)`` moves the signal plan to the new tick.
2. ``apply(command, tick=...)`` may start the next green when the
   intersection is ready and the command is valid for the open ready window.
3. ``snapshot(tick=..., timestamp=...)`` returns a detached ``LightStatus``.

Timing follows CONTRACT.md section 5. A green applied at tick ``g`` with
duration ``d`` is active for ticks ``g`` to ``g + d - 1``. Yellow covers the
next ``YELLOW_S`` ticks, then all-red lasts at least ``ALL_RED_S`` enabled
ticks before the ready token opens. Startup and every re-enable also require
``ALL_RED_S`` enabled all-red ticks. Disabling latches all-red immediately.
"""

from uuid import UUID

import config
from contracts import (
    Group,
    LightCommand,
    LightStatus,
    Lights,
    Phase,
    validate_light_command,
    validate_light_status,
)

_GROUP_ORDER: tuple[Group, ...] = ("ns", "ew")


def _is_tick(value: object) -> bool:
    return type(value) is int and 0 <= value <= config.MAX_WIRE_INTEGER


def _is_canonical_run_id(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _other_group(group: Group) -> Group:
    return _GROUP_ORDER[1 - _GROUP_ORDER.index(group)]


class TrafficLights:
    """Tick-driven signal state machine for one intersection and one run."""

    def __init__(self, run_id: str) -> None:
        if not _is_canonical_run_id(run_id):
            raise ValueError("run_id must be a canonical lowercase UUID string")
        self._run_id = run_id
        self._phase: Phase = "all_red"
        self._phase_started_tick: int | None = None
        self._active_group: Group | None = None
        self._green_s: int | None = None
        self._next_group: Group = "ns"
        self._ready_since_tick: int | None = None
        self._last_tick: int | None = None
        # True only while the current all-red counts toward clearance.
        # Startup behaves like a re-enable after a disabled period.
        self._enabled = False

    # ------------------------------------------------------------------
    # Public interface (CONTRACT.md section 3)
    # ------------------------------------------------------------------

    def advance(self, *, tick: int, enabled: bool) -> None:
        """Move the plan to ``tick``. Ticks must be consecutive."""
        if not _is_tick(tick):
            raise ValueError("tick must be a nonnegative integer")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a bool")
        if self._last_tick is not None and tick != self._last_tick + 1:
            raise ValueError(
                f"ticks must be consecutive: expected {self._last_tick + 1}, got {tick}"
            )
        self._last_tick = tick

        if not enabled:
            self._force_all_red(tick)
        elif not self._enabled:
            self._start_clearance(tick)
        else:
            self._progress(tick)
        self._enabled = enabled

    def apply(self, command: LightCommand, *, tick: int) -> bool:
        """Start the next green if ``command`` is valid for the open ready window.

        Returns True only when this call changes all-red to green. Invalid,
        expired, duplicate, wrong-run, wrong-group and wrong-token commands
        return False and leave the lights unchanged.
        """
        self._require_advanced(tick)
        if not validate_light_command(command):
            return False

        ready = self._ready_since_tick
        if (
            not self._enabled
            or self._phase != "all_red"
            or ready is None
            or command["run_id"] != self._run_id
            or command["ready_since_tick"] != ready
            or command["tick"] < ready
            or not 0 <= tick - command["tick"] <= config.COMMAND_MAX_AGE_TICKS
            or command["group"] != self._next_group
        ):
            return False

        # Replace the whole plan at once and consume the ready token.
        group: Group = command["group"]
        self._phase = "green"
        self._phase_started_tick = tick
        self._active_group = group
        self._green_s = command["green_s"]
        self._next_group = _other_group(group)
        self._ready_since_tick = None
        return True

    def snapshot(self, *, tick: int, timestamp: str) -> LightStatus:
        """Return a detached copy of the applied state for the advanced ``tick``."""
        self._require_advanced(tick)
        assert self._phase_started_tick is not None
        status: LightStatus = {
            "version": config.SCHEMA_VERSION,
            "run_id": self._run_id,
            "tick": tick,
            "timestamp": timestamp,
            "phase": self._phase,
            "phase_started_tick": self._phase_started_tick,
            "active_group": self._active_group,
            "next_group": self._next_group,
            "ready_since_tick": self._ready_since_tick,
            "green_s": self._green_s,
            "lights": self._lights(),
        }
        if not validate_light_status(status):
            # The state machine keeps every invariant, so this signals a bad timestamp.
            raise ValueError("timestamp must use the wire format YYYY-MM-DDTHH:MM:SS.sssZ")
        return status

    # ------------------------------------------------------------------
    # Internal transitions
    # ------------------------------------------------------------------

    def _require_advanced(self, tick: int) -> None:
        if self._last_tick is None or type(tick) is not int or tick != self._last_tick:
            raise ValueError(f"tick {tick!r} has not been advanced (last advanced: {self._last_tick})")

    def _set_all_red(self, tick: int) -> None:
        self._phase = "all_red"
        self._phase_started_tick = tick
        self._active_group = None
        self._green_s = None
        self._ready_since_tick = None

    def _force_all_red(self, tick: int) -> None:
        """Fail safe: latch all-red now and close any ready window.

        The next expected group is preserved. An all-red that was already in
        progress keeps its start tick; clearance restarts on re-enable.
        """
        if self._phase != "all_red" or self._phase_started_tick is None:
            self._set_all_red(tick)
        else:
            self._ready_since_tick = None

    def _start_clearance(self, tick: int) -> None:
        """Begin a fresh all-red clearance window, even if already red."""
        self._set_all_red(tick)
        self._open_ready_window_if_due(tick)

    def _progress(self, tick: int) -> None:
        assert self._phase_started_tick is not None
        age = tick - self._phase_started_tick
        if self._phase == "green":
            assert self._green_s is not None
            if age >= self._green_s:
                self._phase = "yellow"
                self._phase_started_tick = tick
        elif self._phase == "yellow":
            if age >= config.YELLOW_S:
                self._set_all_red(tick)
        self._open_ready_window_if_due(tick)

    def _open_ready_window_if_due(self, tick: int) -> None:
        assert self._phase_started_tick is not None
        if (
            self._phase == "all_red"
            and self._ready_since_tick is None
            and tick - self._phase_started_tick >= config.ALL_RED_S
        ):
            self._ready_since_tick = tick

    def _lights(self) -> Lights:
        lights: Lights = {"north": "red", "south": "red", "east": "red", "west": "red"}
        if self._phase != "all_red":
            assert self._active_group is not None
            for road in config.GROUPS[self._active_group]:
                lights[road] = self._phase
        return lights
