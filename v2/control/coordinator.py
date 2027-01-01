"""One network clock. Only validated MQTT echoes participate in decisions."""
from copy import deepcopy
import time

from v2.shared import config as c
from v2.shared.ports import Actuator, Api, Bus, Engine, Store
from v2.shared.types import Frame, Junction, Map, Observation, Plan, Result, RunInfo, Spec, Status
from v2.shared.validation import (
    ID, RUN, eligible, fresh_observation, live_command, matches, validate,
)

from .controller import Controller
from .inbox import Inbox, Offline
from .lifecycle import metadata, shutdown, timestamp
from .schedule import Schedule


def _make_actuator(junction: Junction, run_id: str) -> Actuator:
    # Keep the concrete WP-03 import out of policy and isolated test imports.
    from v2.iot import Actuator as TrafficActuator
    return TrafficActuator(junction, run_id)


def _header(run_id, j, tick):
    return dict(v=c.SCHEMA_VERSION, run_id=run_id, junction_id=j, tick=tick)


def _check_network(network: Map, spec: Spec) -> None:
    if not matches(network, Map) or network["network_id"] != spec["network_id"]:
        raise ValueError("Invalid simulation network")
    ids = [j["id"] for j in network["junctions"]]
    if "J01" not in ids or ids != sorted(set(ids)):
        raise ValueError("Expected ordered unique junctions including J01")
    # Only WP-02 has access to the actual SUMO foes during reset.
    expected = [[i // 3 != k // 3 for k in range(12)] for i in range(12)]
    for junction in network["junctions"]:
        lanes = sorted(lane for _, a, b in c.links(junction["id"]) for lane in (a, b))
        if junction["conflicts"] != expected or [l["id"] for l in junction["lanes"]] != lanes:
            raise ValueError("Invalid lane or conflict manifest")


class _Network:
    def __init__(self, spec, network, inbox, actuator_factory):
        self.run_id = spec["run_id"]
        self.inbox = inbox
        self.junctions = {j["id"]: j for j in network["junctions"]}
        self.controllers = {j: Controller(spec["policy"], junction)
                            for j, junction in self.junctions.items()}
        self.actuators = {j: actuator_factory(junction, self.run_id)
                          for j, junction in self.junctions.items()}
        self.schedule = Schedule(spec, network["junctions"])
        self.statuses: dict[str, Status] = {}
        self.observations: dict[str, Observation] = {}
        self.outcomes = {}
        self.masks = {j: [] for j in self.junctions}
        self.post_commit_fault = False

    def _commands(self, tick, events, health):
        self.inbox.discard_late(self.observations)
        if self.post_commit_fault:
            raise Offline
        requested = {}
        for j, junction in self.junctions.items():
            obs = self.observations.get(j)
            if obs is None or not fresh_observation(obs, self.run_id, j, tick):
                health[j] = "warming" if tick == 0 else ("timeout" if obs is None else "stale")
                self.observations.pop(j, None)
                # Missing echoes cannot release new movements, even after a reopening.
                blocked = {e["lane_id"] for e in events if e["junction_id"] == j
                           and e["kind"] == "blockage" and e["state"] == "active"}
                self.masks[j] = [link["id"] for link in junction["links"]
                                 if link["id"] in self.masks[j]
                                 and not blocked.intersection((link["from_lane"], link["to_lane"]))]
                continue
            self.masks[j] = eligible(junction, obs, events)
            command = self.controllers[j].decide(tick, obs, self.statuses[j], events)
            if command is not None:
                requested[j] = command
        echoes = self.inbox.exchange("command", requested)
        for j in requested:
            if j not in echoes or not live_command(echoes[j], self.run_id, tick, self.statuses[j]["plan"]):
                health[j] = "timeout"
                echoes.pop(j, None)
        self.inbox.check()
        return echoes

    def advance(self, tick, events):
        health = {j: "ok" for j in self.junctions}
        try:
            commands = self._commands(tick, events, health)
        except Offline:
            commands = {}
            self.observations.clear()
            for j in self.junctions:
                self.masks[j] = []
                health[j] = "offline"

        plans = []
        for j, actuator in self.actuators.items():
            enabled = health[j] != "offline"
            plan = actuator.advance(tick, enabled, j in self.observations,
                                    self.masks[j].copy(), commands.get(j))
            status = dict(**_header(self.run_id, j, tick), health=health[j], plan=plan)
            if not validate(c.topic(self.run_id, j, "status"), status):
                raise RuntimeError(f"Invalid actuator plan for {j}")
            if (not enabled or tick == 0) and plan["state"] != "red":
                raise RuntimeError(f"Expected verified red for {j}")
            if plan["state"] == "green" and any(
                plan["signals"][link["index"]] == "G" and link["id"] not in self.masks[j]
                for link in self.junctions[j]["links"]
            ):
                raise RuntimeError(f"Ineligible green confirmation for {j}")
            accepted = commands.get(j)
            if plan["state"] == "green" and plan["since"] == tick:
                if (accepted is None or accepted["action"] != "start"
                        or plan["ack_id"] != accepted["command_id"]
                        or plan["phase"] != accepted["phase"]
                        or plan["until"] != tick + accepted["duration_s"]):
                    raise RuntimeError(f"Unmatched green confirmation for {j}")
            elif plan["state"] == "green":
                previous = self.statuses[j]["plan"]
                if any(plan[k] != previous[k] for k in ("state", "phase", "since", "epoch", "signals")):
                    raise RuntimeError(f"Unmatched continuing green for {j}")
                if plan["until"] != previous["until"] or plan["ack_id"] is not None:
                    if (accepted is None or accepted["action"] != "extend"
                            or plan["ack_id"] != accepted["command_id"]
                            or plan["until"] != previous["until"] + 1):
                        raise RuntimeError(f"Unmatched extension for {j}")
            if tick:
                self._verify_transition(j, tick, plan, accepted)
            elif plan["epoch"] != 0:
                raise RuntimeError("Invalid startup epoch")
            plans.append(deepcopy(plan))
        return plans, health

    def _verify_transition(self, j, tick, plan, command):
        """Cross-check history beyond the shared single-message validator."""
        previous = self.statuses[j]["plan"]
        changed = previous["state"] != plan["state"]
        if (plan["epoch"] != previous["epoch"] + int(changed)
                or plan["since"] != (tick if changed else previous["since"])):
            raise RuntimeError("Invalid actuator transition history")
        if plan["state"] == "yellow":
            if changed and plan["cause"] == "end" and (
                    command is None or command["action"] != "end" or plan["ack_id"] != command["command_id"]):
                raise RuntimeError("Unmatched end confirmation")
            if changed and plan["cause"] == "deadline" and tick != previous["until"]:
                raise RuntimeError("Premature deadline")
            if (previous["state"] == "red"
                    or plan["signals"] != previous["signals"].replace("G", "y")
                    or (changed and tick - previous["since"] < c.MIN_GREEN_S
                        and plan["cause"] != "ineligible")):
                raise RuntimeError("Invalid yellow clearance")
        if plan["state"] == "red" and not changed and plan["until"] < previous["until"]:
            raise RuntimeError("Shortened red hold")
        if plan["state"] == "red" and changed and plan["cause"] != "fault":
            if previous["state"] != "yellow" or tick != previous["until"]:
                raise RuntimeError("Skipped clearance")
        if plan["state"] == "green":
            if j not in self.observations and tick - plan["since"] >= c.MIN_GREEN_S:
                raise RuntimeError("Stale green continued past minimum")
            if changed and any(
                link["id"] in self.masks[j] and link["id"].split(".")[1] == plan["phase"][-1]
                and plan["signals"][link["index"]] != "G"
                for link in self.junctions[j]["links"]
            ):
                raise RuntimeError("Incomplete start mask")

    def frame(self, tick: int, plans: list[Plan], health: dict, result: Result) -> Frame:
        if not matches(result, Result) or result["confirmed"] != plans:
            raise RuntimeError(f"Unconfirmed simulation state at tick {tick}")
        observations = result["observations"]
        if ([o["junction_id"] for o in observations] != list(self.junctions)
                or not all(fresh_observation(o, self.run_id, o["junction_id"], tick + 1)
                           for o in observations)):
            raise RuntimeError(f"Incomplete simulation observations at tick {tick}")
        self.schedule.verify(result["events"], tick + 1)
        outcomes = {o["id"]: o for o in result["outcomes"]}
        for records in (result["vehicles"], result["outcomes"]):
            ids = [record["id"] for record in records]
            if ids != sorted(set(ids)):
                raise RuntimeError("Duplicate or unordered vehicle records")
        for vehicle, old in self.outcomes.items():
            new = outcomes.get(vehicle)
            if new is None or any(old[k] is not None and old[k] != new[k]
                                  for k in old if k != "wait_s") or new["wait_s"] < old["wait_s"]:
                raise RuntimeError("Cumulative outcome lost or rewritten")
        self.outcomes = {key: value.copy() for key, value in outcomes.items()}
        statuses = [Status(**_header(self.run_id, j, tick), plan=plan, health=health[j])
                    for j, plan in zip(self.junctions, result["confirmed"])]
        return Frame(v=c.SCHEMA_VERSION, run_id=self.run_id, tick=tick, time_s=tick+1,
                     committed_at=timestamp(), statuses=statuses, observations=observations,
                     vehicles=result["vehicles"], outcomes=result["outcomes"], events=result["events"])

    def telemetry(self, frame: Frame) -> None:
        self.statuses = {s["junction_id"]: s for s in frame["statuses"]}
        self.observations = {}
        self.post_commit_fault = False
        try:
            for j, status in self.statuses.items():
                self.inbox.publish("status", status)
                events = [e for e in frame["events"] if e["junction_id"] == j]
                self.inbox.publish("events", dict(**_header(self.run_id, j, frame["tick"]), events=events))
            expected = {o["junction_id"]: o for o in frame["observations"]}
            self.observations = self.inbox.exchange("sensors", expected)
        except Offline:
            # The database already owns this frame. Fence the next tick instead.
            self.post_commit_fault = True


def run(spec: Spec, engine: Engine, bus: Bus, store: Store, api: Api) -> RunInfo:
    return _run(spec, engine, bus, store, api, actuator_factory=_make_actuator, clock=time)


def _run(spec, engine, bus, store, api, *, actuator_factory, clock):
    if (not matches(spec, Spec) or not RUN.fullmatch(spec["run_id"]) or not spec["horizon"]
            or not ID.fullmatch(spec["network_id"]) or not ID.fullmatch(spec["demand_id"])
            or spec["policy"] not in c.POLICIES):
        raise ValueError("Invalid run specification")
    info = None
    failure = None
    try:
        network = engine.reset(spec)
        engine.red()
        _check_network(network, spec)
        inbox = Inbox(bus, spec["run_id"], clock)
        control = _Network(spec, network, inbox, actuator_factory)
        bus.start(spec["run_id"], network)
        inbox.wait_ready()
        running = metadata(spec)
        store.start(running, network)
        info = running
        api.start(c.DB_PATH, spec["run_id"])

        for tick in range(spec["horizon"]):
            started = clock.monotonic()
            due = control.schedule.drain(tick, api.drain())
            events = engine.events(tick, due)
            control.schedule.verify(events, tick)
            plans, health = control.advance(tick, events)
            # Keep a separate expected copy so a mutating adapter cannot mask a mismatch.
            result = engine.step(tick, deepcopy(plans))
            frame = control.frame(tick, plans, health, result)
            store.write(frame)
            api.committed(frame)
            control.telemetry(frame)
            remaining = started + c.STEP_S - clock.monotonic()
            if remaining > 0:
                clock.sleep(remaining)
    except KeyboardInterrupt:
        failure = "interrupted"
    except Exception as error:
        failure = str(error) or type(error).__name__
        if info is None and isinstance(error, ValueError):
            raise
        raise RuntimeError(f"Simulation stopped: {failure}") from error
    finally:
        try:
            terminal = shutdown(engine, store, bus, api, info, failure)
        except RuntimeError as error:
            if failure:
                raise RuntimeError(f"{failure}. {error}") from error
            raise
    if terminal is None:
        raise RuntimeError("Interrupted during startup")
    return terminal
