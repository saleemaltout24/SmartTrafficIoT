"""Junction-local timing requests for the protected SUMO phases."""

from copy import deepcopy

from v2.shared import config as c
from v2.shared.types import Command, Event, Junction, Observation, Plan, Policy, Status
from v2.shared.validation import (
    JUNCTION, eligible, fresh_observation, live_command, matches, valid_event, validate,
)


def _baseline_duration(policy: Policy, queue: int) -> int:
    """Reuse V1 timing on one protected approach, without V1's opposing pairs."""
    if policy == "fixed":
        return c.FIXED_GREEN_S
    if policy == "adaptive_v1":
        return min(c.MAX_GREEN_S, c.MIN_GREEN_S + 2 * queue)
    raise ValueError("Expected a baseline policy")


class Controller:
    """Select a phase from committed service history, never from pending requests."""

    def __init__(self, policy: Policy, junction: Junction) -> None:
        if policy not in ("fixed", "adaptive_v1"):
            raise ValueError(f"Unsupported baseline policy: {policy!r}")
        if not matches(junction, Junction) or not JUNCTION.fullmatch(junction["id"]):
            raise ValueError("Invalid junction")
        self._id = junction["id"]
        expected = [
            dict(index=i, id=movement, from_lane=entry, to_lane=exit_lane)
            for i, (movement, entry, exit_lane) in enumerate(c.links(self._id))
        ]
        if junction["links"] != expected:
            raise ValueError("Unexpected controlled movements")
        self._junction = deepcopy(junction)
        self._policy = policy
        self._phases = tuple(f"{self._id}.P{road}" for road in c.ROADS)
        self._run_id: str | None = None
        self._last_tick = -1
        self._last_plan: Plan | None = None
        self._next_index = 0

    def _observe(self, status: Status) -> bool:
        plan = status["plan"]
        previous = self._last_plan
        if status["run_id"] != self._run_id:
            self._run_id = status["run_id"]
            self._next_index = 0
        elif previous is not None:
            if status["tick"] <= self._last_tick or plan["epoch"] < previous["epoch"]:
                return False
            if plan["epoch"] == previous["epoch"] and any(
                plan[key] != previous[key] for key in ("state", "phase", "since")
            ):
                return False

        self._last_tick = status["tick"]
        self._last_plan = plan.copy()
        # A confirmed yellow also identifies the served phase after a sensor gap.
        if plan["phase"] is not None:
            self._next_index = (self._phases.index(plan["phase"]) + 1) % len(self._phases)
        return True

    def _baseline_start(self, observation: Observation, events: list[Event]) -> tuple[str, int] | None:
        available = set(eligible(self._junction, observation, events))
        queues = {sample["lane_id"]: sample["queue"] for sample in observation["samples"]}
        # Membership represents availability. A zero queue still receives baseline service.
        by_road: dict[str, int] = {}
        for link in self._junction["links"]:
            if link["id"] in available:
                road = link["id"].split(".")[1]
                by_road[road] = by_road.get(road, 0) + queues[link["from_lane"]]

        for offset in range(len(self._phases)):
            index = (self._next_index + offset) % len(self._phases)
            road = c.ROADS[index]
            if road in by_road:
                return self._phases[index], _baseline_duration(self._policy, by_road[road])
        return None

    def decide(self, tick: int, observation: Observation, status: Status,
               events: list[Event]) -> Command | None:
        if type(tick) is not int or not 1 <= tick <= c.MAX_INT or not isinstance(status, dict):
            return None
        run_id = status.get("run_id")
        if not isinstance(run_id, str) or not validate(c.topic(run_id, self._id, "status"), status):
            return None
        if status["tick"] != tick - 1 or not fresh_observation(observation, run_id, self._id, tick):
            return None
        if not isinstance(events, list) or not all(valid_event(event) for event in events):
            return None
        if not self._observe(status):
            return None

        plan = status["plan"]
        if plan["state"] != "red" or tick < plan["until"]:
            return None
        selection = self._baseline_start(observation, events)
        if selection is None:
            return None
        phase, duration = selection
        command: Command = {
            "v": c.SCHEMA_VERSION, "run_id": run_id, "junction_id": self._id,
            "tick": tick, "command_id": f"{self._id}_{tick}", "epoch": plan["epoch"],
            "action": "start", "phase": phase, "duration_s": duration,
        }
        return command if live_command(command, run_id, tick, plan) else None
