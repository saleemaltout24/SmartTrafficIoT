"""SUMO incident windows and deferred departures for the single intersection."""
from pathlib import Path
from xml.etree import ElementTree as ET

from v2.shared import config
from v2.shared.types import Event
from .network import JUNCTION, MOVEMENTS

CLASSES = {"passenger", "emergency"}
LINKS = {source: (i, movement, target)
         for i, (movement, source, target) in enumerate(MOVEMENTS)}


class Departures:
    """Keep the original schedule while SUMO lanes can become unavailable."""

    def __init__(self, path: Path):
        self.templates = ET.parse(path)
        root = self.templates.getroot()
        self.cars = {}
        self.waiting = {}
        self.by_tick = {}
        for vehicle in root.findall("vehicle"):
            car = vehicle.attrib
            self.cars[car["id"]] = car
            self.by_tick.setdefault(int(car["depart"]), []).append(car["id"])
            root.remove(vehicle)

    def defer(self, connection, movement):
        # SUMO 1.20 aborts when it tries to insert into a disallowed departLane.
        # Withdraw only not-yet-inserted vehicles on the affected route.
        held = [car for car in connection.simulation.getPendingVehicles()
                if self.cars[car]["route"] == movement]
        if held:
            connection.simulation.clearPending(movement)
            for car in held:
                self.waiting[car] = self.cars[car]

    def insert(self, connection, tick, blocked):
        for car in self.by_tick.get(tick, ()):
            self.waiting[car] = self.cars[car]
        for key, car in sorted(self.waiting.items(), key=lambda item: (int(item[1]["depart"]), item[0])):
            if car["route"] not in blocked:
                connection.vehicle.add(key, car["route"], typeID=car["type"],
                                       departLane=car["departLane"], departSpeed=car["departSpeed"])
                del self.waiting[key]


def _reject(event: Event, tick: int, reason: str):
    event.update(state="rejected", resolved=tick, reason=reason)


def _permissions(connection, lane, denied):
    connection.lane.setDisallowed(lane, sorted(denied))
    if set(connection.lane.getDisallowed(lane)) != denied:
        raise RuntimeError(f"Lane permission mismatch on {lane}")


class Incidents:
    def __init__(self, routes: Path):
        self.departures = Departures(routes)
        self.original = {}
        self.occupants = {}
        self.crossing: set[str] = set()
        self.draining: dict[str, set[str]] = {}

    def _close(self, connection, event, tick):
        lane_id = event["lane_id"]
        lane = config.sumo_lane(lane_id)
        if lane_id in self.original:
            _reject(event, tick, "overlap")
            return
        movement, _, target = next(link for link in MOVEMENTS if lane_id in link[1:])
        self.departures.defer(connection, movement)
        self.original[lane_id] = set(connection.lane.getDisallowed(lane))
        self.occupants[lane_id] = set(connection.lane.getLastStepVehicleIDs(lane))
        # A vehicle past the stop line may still be on an internal turn.
        # Freeze this set at closure, scoped to the verified destination lane.
        self.draining[lane_id] = {
            car for car in self.crossing
            if lane_id == target and self.departures.cars[car]["route"] == movement
        }
        _permissions(connection, lane, self.original[lane_id] | CLASSES)
        event.update(state="active", activated=tick)

    def finish(self, connection, events, tick):
        for event in events:
            if event["end"] != tick or event["state"] not in ("scheduled", "active"):
                continue
            if event["kind"] == "ambulance":
                event.update(state="expired", resolved=tick)
            else:
                lane = event["lane_id"]
                _permissions(connection, config.sumo_lane(lane), self.original.pop(lane))
                del self.occupants[lane]
                del self.draining[lane]
                event.update(state="cleared", resolved=tick)

    def _ambulance(self, connection, event, tick):
        car = event["vehicle_id"]
        source = event["lane_id"]
        index, movement, target = LINKS[source]
        row = self.departures.cars.get(car)
        if not row or row["type"] != "ambulance":
            _reject(event, tick, "invalid_vehicle")
        elif row["route"] != movement or row["departLane"] != source[-1]:
            _reject(event, tick, "invalid_route")
        elif car not in connection.vehicle.getIDList():
            if event["state"] == "active":
                _reject(event, tick, "disappeared")
        else:
            vehicle = connection.vehicle
            route = (source.rsplit(".", 1)[0], target.rsplit(".", 1)[0])
            upcoming = vehicle.getNextTLS(car)
            if vehicle.getTypeID(car) != "ambulance" or vehicle.getVehicleClass(car) != "emergency":
                _reject(event, tick, "invalid_vehicle")
            elif (tuple(vehicle.getRoute(car)) != route or vehicle.getLaneID(car) != config.sumo_lane(source)
                  or not upcoming or tuple(upcoming[0][:2]) != (JUNCTION, index) or upcoming[0][2] < 0):
                _reject(event, tick, "invalid_route")
            elif event["state"] == "scheduled":
                event.update(state="active", activated=tick)

    def begin(self, connection, events, tick):
        self.finish(connection, events, tick)
        for event in events:
            if (event["kind"] == "blockage" and event["state"] == "scheduled"
                    and event["at"] == tick):
                self._close(connection, event, tick)
        for event in events:
            if (event["kind"] == "ambulance" and event["state"] in ("scheduled", "active")
                    and event["at"] <= tick):
                self._ambulance(connection, event, tick)

    def prepare(self, connection, signals, tick):
        blocked = set()
        for index, (movement, source, target) in enumerate(MOVEMENTS):
            if source in self.original or target in self.original:
                if signals[index] == "G":
                    raise RuntimeError(f"Green on a closed movement: {movement}")
                blocked.add(movement)
        self.departures.insert(connection, tick, blocked)

    def verify_closures(self, connection):
        for lane_id, denied in self.original.items():
            lane = config.sumo_lane(lane_id)
            remaining = set(connection.lane.getLastStepVehicleIDs(lane))
            if (not remaining.issubset(self.occupants[lane_id] | self.draining[lane_id])
                    or set(connection.lane.getDisallowed(lane)) != denied | CLASSES):
                raise RuntimeError(f"Closure violated on {lane_id}")
            # Retain clearance only while still crossing, never after leaving.
            self.draining[lane_id].intersection_update(self.crossing)
            self.occupants[lane_id] = remaining

    def after(self, connection, events, tick, telemetry, horizon, vehicles):
        self.crossing = {v["id"] for v in vehicles if v["lane_id"] is None}
        self.verify_closures(connection)
        for event in events:
            if event["kind"] != "ambulance" or event["state"] != "active":
                continue
            car = event["vehicle_id"]
            if telemetry.outcomes[car]["passed"] == tick + 1:
                event.update(state="passed", resolved=tick + 1)
            elif car not in telemetry.stopped:
                _reject(event, tick + 1, "disappeared")
        if tick + 1 == horizon:
            self.finish(connection, events, horizon)
