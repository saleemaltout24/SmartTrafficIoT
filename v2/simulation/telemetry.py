"""Collect a single, consistent post-step snapshot from TraCI subscriptions."""
from math import isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

import traci.constants as tc

from v2.shared import config
from v2.shared.types import Junction, Observation, Outcome, Sample, Vehicle
from v2.shared.validation import matches, validate
from .network import JUNCTION

VEHICLE_FIELDS = (tc.VAR_LANE_ID, tc.VAR_POSITION, tc.VAR_ANGLE, tc.VAR_SPEED,
                  tc.VAR_LANEPOSITION, tc.VAR_LENGTH, tc.VAR_TYPE)


class Telemetry:
    def __init__(self, routes: Path, junction: Junction, run_id: str):
        self.run_id = run_id
        self.lanes = {config.sumo_lane(lane["id"]): lane["id"] for lane in junction["lanes"]}
        self.exits = {link["from_lane"]: link["to_lane"] for link in junction["links"]}
        self.lengths = {lane["id"]: lane["length_m"] for lane in junction["lanes"]
                        if lane["id"] in self.exits.values()}
        origins = {link["id"]: link["from_lane"].split(".")[1] for link in junction["links"]}
        self.outcomes: dict[str, Outcome] = {}
        self.stopped: dict[str, int] = {}
        for vehicle in ET.parse(routes).findall("vehicle"):
            row = vehicle.attrib
            self.outcomes[row["id"]] = Outcome(
                id=row["id"], kind=row["type"], origin=origins[row["route"]],
                junction_id=JUNCTION, scheduled=int(row["depart"]), entered=None,
                passed=None, arrived=None, wait_s=0)

    def subscribe(self, connection) -> None:
        for lane in self.exits:
            if connection.lanearea.getLaneID(lane) != config.sumo_lane(lane):
                raise RuntimeError(f"Detector assigned to the wrong lane: {lane}")
            connection.lanearea.subscribe(lane, [tc.LAST_STEP_VEHICLE_ID_LIST])

    def _record(self, car: str, data: dict, tick: int, free: dict[str, float]) -> Vehicle:
        outcome = self.outcomes[car]
        raw_lane = data[tc.VAR_LANE_ID]
        lane = None if raw_lane.startswith(":") else self.lanes[raw_lane]
        speed = data[tc.VAR_SPEED]
        x, y = data[tc.VAR_POSITION]
        if (data[tc.VAR_TYPE] != outcome["kind"] or speed < 0 or not 0 <= data[tc.VAR_ANGLE] < 360
                or not isfinite(data[tc.VAR_LENGTH]) or data[tc.VAR_LENGTH] <= 0
                or not isfinite(data[tc.VAR_LANEPOSITION])):
            raise RuntimeError(f"Invalid vehicle measurement for {car}")

        if speed < config.STOP_SPEED_MPS:
            self.stopped[car] += config.STEP_S
            outcome["wait_s"] += config.STEP_S
        else:
            self.stopped[car] = 0

        # A short turn can reach the exit within one step, skipping the internal lane.
        if lane not in self.exits and outcome["passed"] is None:
            outcome["passed"] = tick + 1
        if lane in free:
            rear = data[tc.VAR_LANEPOSITION] - data[tc.VAR_LENGTH]
            free[lane] = min(free[lane], max(0.0, rear))
        return Vehicle(id=car, kind=outcome["kind"], x=x, y=y, heading_deg=data[tc.VAR_ANGLE],
                       speed_mps=speed, lane_id=lane, wait_s=outcome["wait_s"])

    def _samples(self, detectors: dict, active: dict[str, Vehicle],
                 free: dict[str, float]) -> list[Sample]:
        samples = []
        inbound = {car for car, vehicle in active.items() if vehicle["lane_id"] in self.exits}
        for lane, target in sorted(self.exits.items()):
            # E2 still sees a rear bumper after the vehicle's front has crossed.
            detected = detectors[lane][tc.LAST_STEP_VEHICLE_ID_LIST]
            cars = [active[car] for car in detected if active[car]["lane_id"] == lane]
            for car in cars:
                inbound.remove(car["id"])
            count = len(cars)
            samples.append(Sample(
                lane_id=lane, count=count, queue=sum(self.stopped[v["id"]] > 0 for v in cars),
                speed_mps=sum(v["speed_mps"] for v in cars) / count if count else 0.0,
                wait_s=max((self.stopped[v["id"]] for v in cars), default=0),
                exit_free_m=free[target]))
        if inbound:
            raise RuntimeError("Missing inbound detector readings")
        return samples

    def collect(self, connection, tick: int) -> tuple[Observation, list[Vehicle], list[Outcome]]:
        for car in connection.simulation.getDepartedIDList():
            outcome = self.outcomes[car]
            if outcome["entered"] is not None or outcome["scheduled"] > tick:
                raise RuntimeError(f"Unexpected insertion of {car}")
            outcome["entered"] = tick
            self.stopped[car] = 0
            connection.vehicle.subscribe(car, VEHICLE_FIELDS)
        for car in connection.simulation.getArrivedIDList():
            if self.outcomes[car]["passed"] is None:
                raise RuntimeError(f"Arrival without passage for {car}")
            self.outcomes[car]["arrived"] = tick + 1
            del self.stopped[car]

        readings = connection.vehicle.getAllSubscriptionResults()
        # A vanished ambulance must lose priority. Keep its unfinished outcome
        # and distinguish a real disappearance from a missing subscription.
        for car in self.stopped.keys() - readings.keys():
            if self.outcomes[car]["kind"] == "ambulance" and car not in connection.vehicle.getIDList():
                del self.stopped[car]
        if readings.keys() != self.stopped.keys():
            raise RuntimeError("Incomplete vehicle subscription data")
        free = self.lengths.copy()
        active = {car: self._record(car, readings[car], tick, free) for car in sorted(readings)}
        samples = self._samples(connection.lanearea.getAllSubscriptionResults(), active, free)
        observation = Observation(v=config.SCHEMA_VERSION, run_id=self.run_id,
                                  junction_id=JUNCTION, tick=tick, samples=samples)
        vehicles = list(active.values())
        if (not validate(config.topic(self.run_id, JUNCTION, "sensors"), observation)
                or not matches(vehicles, list[Vehicle])):
            raise RuntimeError("Invalid SUMO telemetry")
        # Expose copies so later ticks cannot overwrite an earlier frame.
        outcomes = [row.copy() for _, row in sorted(self.outcomes.items()) if row["scheduled"] <= tick]
        return observation, vehicles, outcomes
