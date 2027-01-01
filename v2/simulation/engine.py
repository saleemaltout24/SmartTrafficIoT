"""Synchronous, single-junction TraCI adapter. Only the coordinator advances time."""
import json
from contextlib import suppress
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import traci

from v2.shared import config
from v2.shared.types import Event, Map, Plan, Request, Result, Spec, Status
from v2.shared.validation import RUN, matches, valid_event, validate
from .incidents import Incidents
from .network import ALL_RED, JUNCTION, MOVEMENTS, NETWORK_DIR, read_map
from .telemetry import Telemetry


def _inputs(spec: Spec) -> Path:
    from .demand import input_hash

    if not matches(spec, Spec) or not RUN.fullmatch(spec["run_id"]) or not spec["horizon"]:
        raise ValueError("Invalid simulation specification")
    name, seed = spec["scenario"], spec["seed"]
    if spec["network_id"] != "single" or spec["demand_id"] != f"{name}_{seed}":
        raise ValueError("Network or demand ID does not match the scenario")
    root = NETWORK_DIR.parent
    try:
        manifest = json.loads((root / "manifest.json").read_bytes())
        entry = manifest["demands"][spec["demand_id"]]
        if (manifest["network_id"] != spec["network_id"] or entry["scenario"] != name
                or entry["seed"] != seed or entry["directory"] != f"{name}/{seed}"):
            raise ValueError("Inconsistent scenario manifest")
        directory = root / entry["directory"]
        if input_hash(directory) != entry["input_hash"]:
            raise ValueError("Scenario inputs differ from the manifest")
    except (KeyError, OSError, TypeError) as exc:
        raise ValueError("Missing or malformed scenario inputs") from exc

    keys = [(r["at"], r["event_id"]) for r in spec["schedule"]]
    if keys != sorted(keys) or len({key[1] for key in keys}) != len(keys):
        raise ValueError("Expected unique events ordered by time and ID")
    for request in spec["schedule"]:
        event = Event(**request, state="scheduled", activated=None, resolved=None, reason=None)
        if not valid_event(event) or request["junction_id"] != JUNCTION or request["end"] > spec["horizon"]:
            raise ValueError("Invalid scheduled request")
    return directory


def _verify_network(connection) -> None:
    if config.SUMO_VERSION not in connection.getVersion()[1].split():
        raise RuntimeError("Unexpected SUMO version")
    if connection.simulation.getTime() != 0 or connection.simulation.getDeltaT() != config.STEP_S:
        raise RuntimeError("Incorrect initial SUMO clock")
    tls = connection.trafficlight
    if tuple(tls.getIDList()) != (JUNCTION,):
        raise RuntimeError("Unexpected traffic light IDs")
    groups = tls.getControlledLinks(JUNCTION)
    if len(groups) != len(MOVEMENTS):
        raise RuntimeError("Incorrect controlled link count")
    for group, (movement, source, target) in zip(groups, MOVEMENTS):
        expected = (config.sumo_lane(source), config.sumo_lane(target))
        if len(group) != 1 or tuple(group[0][:2]) != expected:
            raise RuntimeError(f"Incorrect controlled link for {movement}")


class Engine:
    def __init__(self):
        self._connection = None
        self._events: dict[str, Event] = {}

    def reset(self, spec: Spec) -> Map:
        self.close()
        directory = _inputs(spec)
        network = read_map(directory / "network.net.xml")
        self._telemetry = Telemetry(directory / "demand.rou.xml", network["junctions"][0], spec["run_id"])
        self._spec = deepcopy(spec)
        self._tick = 0
        self._events.clear()
        self._incidents = Incidents(directory / "demand.rou.xml")
        self._prepared = None
        label = spec["run_id"]
        try:
            # Load the verified types/routes once. TraCI submits the same vehicles
            # at departure time, so a closed lane can defer an insertion safely.
            with TemporaryDirectory() as tmp:
                templates = Path(tmp) / "templates.rou.xml"
                self._incidents.departures.templates.write(templates)
                traci.start(["sumo", "-c", str(directory / "run.sumocfg"),
                             "--route-files", str(templates), "--route-steps", "0",
                             "--seed", str(spec["seed"]), "--step-length", str(config.STEP_S),
                             "--time-to-teleport", "-1", "--no-step-log"],
                            label=label, doSwitch=False, numRetries=3)
                self._connection = traci.getConnection(label)
            _verify_network(self._connection)
            self.red()
            self._telemetry.subscribe(self._connection)
        except Exception as exc:
            self._abort()
            raise RuntimeError(f"SUMO startup failed: {exc}") from exc
        return network

    def _check_tick(self, tick: int) -> None:
        if self._connection is None:
            raise RuntimeError("SUMO is not running")
        if type(tick) is not int or tick != self._tick or tick >= self._spec["horizon"]:
            raise ValueError(f"Invalid tick {tick}, expected {self._tick} within the run")

    def _snapshot(self) -> list[Event]:
        return [self._events[key].copy() for key in sorted(self._events)]

    def events(self, tick: int, due: list[Event]) -> list[Event]:
        """Register the coordinator's scheduled or already rejected requests without stepping."""
        self._check_tick(tick)
        if not isinstance(due, list):
            raise ValueError("Expected a list of events")
        pending = self._events.copy()
        for event in due:
            if (not valid_event(event) or event["junction_id"] != JUNCTION
                    or event["state"] not in ("scheduled", "rejected")
                    or event["end"] > self._spec["horizon"]
                    or (event["state"] == "rejected" and event["resolved"] > tick)):
                raise ValueError("Invalid incoming event")
            previous = pending.get(event["event_id"])
            if previous is None:
                item = event.copy()
                if item["state"] == "scheduled" and item["at"] < tick:
                    item.update(state="rejected", reason="late_event", resolved=tick)
                pending[item["event_id"]] = item
            elif any(previous[k] != event[k] for k in Request.__annotations__):
                raise ValueError("Conflicting event ID")
        self._events = dict(sorted(pending.items()))
        try:
            self._incidents.begin(self._connection, self._events.values(), tick)
            self._prepared = tick
        except Exception as exc:
            self._abort()
            raise RuntimeError(f"SUMO event processing failed at {tick}: {exc}") from exc
        return self._snapshot()

    def _verify(self, tick: int, signals: str) -> None:
        if self._connection.simulation.getTime() != tick:
            raise RuntimeError(f"SUMO clock mismatch at tick {tick}")
        if self._connection.trafficlight.getRedYellowGreenState(JUNCTION) != signals:
            raise RuntimeError(f"Signal readback mismatch at tick {tick}")

    def step(self, tick: int, plans: list[Plan]) -> Result:
        self._check_tick(tick)
        if not isinstance(plans, list) or len(plans) != 1:
            raise ValueError("Expected exactly one J01 plan")
        run = self._spec["run_id"]
        status = Status(v=config.SCHEMA_VERSION, run_id=run, junction_id=JUNCTION,
                        tick=tick, plan=plans[0], health="ok")
        if not validate(config.topic(run, JUNCTION, "status"), status):
            raise ValueError("Invalid J01 plan")
        plan = plans[0].copy()
        signals = plan["signals"]
        if self._prepared != tick:
            self.events(tick, [])
        try:
            self._verify(tick, self._signals)
            self._incidents.prepare(self._connection, signals, tick)
            self._connection.trafficlight.setRedYellowGreenState(JUNCTION, signals)
            self._verify(tick, signals)
            self._connection.simulationStep()
            self._verify(tick + 1, signals)
            observation, vehicles, outcomes = self._telemetry.collect(self._connection, tick)
            self._incidents.after(self._connection, self._events.values(), tick,
                                  self._telemetry, self._spec["horizon"], vehicles)
        except Exception as exc:
            self._abort()
            raise RuntimeError(f"SUMO step {tick} failed: {exc}") from exc
        self._signals = signals
        self._tick += 1
        return Result(confirmed=[plan], observations=[observation], vehicles=vehicles, outcomes=outcomes,
                      events=self._snapshot())

    def red(self) -> None:
        if self._connection is None:
            return
        tls = self._connection.trafficlight
        try:
            tls.setRedYellowGreenState(JUNCTION, ALL_RED)
            if tls.getRedYellowGreenState(JUNCTION) != ALL_RED:
                raise RuntimeError("All-red readback mismatch")
        except Exception as exc:
            with suppress(RuntimeError):
                self._disconnect()
            raise RuntimeError(f"Unable to verify all-red: {exc}") from exc
        self._signals = ALL_RED

    def close(self) -> None:
        self.red()
        self._disconnect()

    def _disconnect(self) -> None:
        if self._connection is None:
            return
        connection, self._connection = self._connection, None
        try:
            connection.close()
        except Exception as exc:
            raise RuntimeError("Unable to close SUMO") from exc

    def _abort(self) -> None:
        # Preserve the original failure even if the TraCI socket is gone.
        with suppress(RuntimeError):
            self.close()
