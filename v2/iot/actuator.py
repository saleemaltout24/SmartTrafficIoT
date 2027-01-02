"""Signal state machine and safety guard for one junction (CONTRACT.md section 5).

The actuator is the only source of signal strings. Precedence for simultaneous
triggers: fault, ineligible, stale, accepted end, deadline.
"""
from copy import deepcopy

from v2.shared import config as c
from v2.shared.types import Command, Junction, Plan
from v2.shared.validation import JUNCTION, live_command, matches

ALL_RED = "r" * 12
FAULT_HOLD_S = 3  # the fault tick plus two healthy red ticks


def _validate_manifest(junction: Junction) -> None:
    """Check the frozen signal layout locally. WP-02 verifies physical SUMO foes."""
    if not matches(junction, Junction) or not JUNCTION.fullmatch(junction["id"]):
        raise ValueError("Invalid junction manifest")
    expected = [
        dict(index=i, id=movement, from_lane=entry, to_lane=exit_lane)
        for i, (movement, entry, exit_lane) in enumerate(c.links(junction["id"]))
    ]
    if junction["links"] != expected:
        raise ValueError("Invalid movement mapping or signal index")
    lanes = sorted(lane for link in expected for lane in (link["from_lane"], link["to_lane"]))
    if [lane["id"] for lane in junction["lanes"]] != lanes:
        raise ValueError("Invalid junction lane IDs")

    # One protected origin at a time, with independent turns on that origin.
    origins = [link["id"].split(".")[1] for link in expected]
    if junction["conflicts"] != [[a != b for b in origins] for a in origins]:
        raise ValueError("Invalid protected-phase conflict matrix")


class Actuator:
    def __init__(self, junction: Junction, run_id: str) -> None:
        self._junction = deepcopy(junction)
        _validate_manifest(self._junction)
        self._links = self._junction["links"]
        self._ids = {link["id"] for link in self._links}
        self._run_id = run_id
        self._tick = -1
        self._plan = Plan(junction_id=junction["id"], epoch=0, state="red",
                          phase=None, since=0, until=c.ALL_RED_S,
                          signals=ALL_RED, ack_id=None, cause="startup")

    def advance(self, tick: int, enabled: bool, fresh: bool, eligible: list[str],
                command: Command | None) -> Plan:
        if type(tick) is not int or tick != self._tick + 1:
            raise ValueError(f"expected tick {self._tick + 1}, got {tick!r}")
        self._tick = tick
        self._plan["ack_id"] = None

        # A mask naming unknown movements means the caller cannot be trusted.
        if not enabled or not self._ids.issuperset(eligible):
            self._fault(tick)
            return self._plan.copy()

        if not (fresh and command is not None
                and live_command(command, self._run_id, tick, self._plan)):
            command = None

        state = self._plan["state"]
        if state == "red":
            if command is not None:
                self._start(tick, eligible, command)
        elif state == "green":
            self._green(tick, fresh, eligible, command)
        elif tick >= self._plan["until"]:  # yellow
            self._enter(tick, "red", c.ALL_RED_S, None, ALL_RED, "clearance")
        return self._plan.copy()

    def _fault(self, tick: int) -> None:
        if self._plan["state"] != "red":
            self._enter(tick, "red", FAULT_HOLD_S, None, ALL_RED, "fault")
        else:
            self._plan["until"] = max(self._plan["until"], tick + FAULT_HOLD_S)

    def _start(self, tick: int, eligible: list[str], command: Command) -> None:
        road = command["phase"][-1]
        lit = [link["index"] for link in self._links
               if link["id"] in eligible and link["id"].split(".")[1] == road]
        conflicts = self._junction["conflicts"]
        if not lit or any(conflicts[i][k] for i in lit for k in lit):
            return
        signals = "".join("G" if i in lit else "r" for i in range(12))
        self._enter(tick, "green", command["duration_s"], command["phase"],
                    signals, "start", command["command_id"])

    def _green(self, tick, fresh, eligible, command) -> None:
        lit = {link["id"] for link in self._links
               if self._plan["signals"][link["index"]] == "G"}
        action = command["action"] if command else None
        if not lit.issubset(eligible):  # closure safety overrides minimum green
            self._yellow(tick, "ineligible")
        elif not fresh and tick - self._plan["since"] >= c.MIN_GREEN_S:
            self._yellow(tick, "stale")
        elif action == "end":
            self._yellow(tick, "end", command["command_id"])
        elif action == "extend":  # live_command limits this to the deadline, below 40 s
            self._plan["until"] += 1
            self._plan["ack_id"] = command["command_id"]
        elif tick >= self._plan["until"]:
            self._yellow(tick, "deadline")

    def _yellow(self, tick: int, cause: str, ack_id: str | None = None) -> None:
        self._enter(tick, "yellow", c.YELLOW_S, self._plan["phase"],
                    self._plan["signals"].replace("G", "y"), cause, ack_id)

    def _enter(self, tick, state, duration, phase, signals, cause, ack_id=None):
        self._plan.update(epoch=self._plan["epoch"] + 1, state=state, phase=phase,
                          since=tick, until=tick + duration, signals=signals,
                          ack_id=ack_id, cause=cause)
