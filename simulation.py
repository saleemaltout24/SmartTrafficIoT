"""WP-02 traffic simulation: seeded vehicle arrivals and FIFO queues per road.

Each tick draws exactly one random number per road in ROADS order, so the
arrival stream depends only on the seed and probabilities, never on the lights.
"""

import random
from collections import deque

from config import DISCHARGE_PER_ROAD_PER_TICK, LIGHT_STATES, ROADS
from contracts import Departure, Lights, Road, RoadSample, TickResult


def _validate_seed(seed: object) -> int:
    # bool is a subclass of int, so it must be excluded explicitly.
    if type(seed) is not int:
        raise ValueError(f"seed must be an int, got {seed!r}")
    return seed


def _validate_probabilities(probabilities: object) -> dict[Road, float]:
    if not isinstance(probabilities, dict) or set(probabilities) != set(ROADS):
        raise ValueError(f"arrival_probabilities must have exactly the keys {ROADS}")
    validated: dict[Road, float] = {}
    for road in ROADS:
        value = probabilities[road]
        # NaN fails the range check because every comparison with NaN is false.
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError(f"probability for {road} must be a number in [0, 1], got {value!r}")
        validated[road] = float(value)
    return validated


class TrafficSimulation:
    """Simulates queues on the four approaches of one intersection."""

    def __init__(self, seed: int, arrival_probabilities: dict[Road, float]) -> None:
        self._random = random.Random(_validate_seed(seed))
        # A private copy, so later changes to the caller's dict have no effect.
        self._probabilities = _validate_probabilities(arrival_probabilities)
        # Each queue holds (vehicle_id, arrival_tick) pairs; the left end is the head.
        self._queues: dict[Road, deque[tuple[int, int]]] = {road: deque() for road in ROADS}
        self._next_vehicle_id = 1
        self._next_tick = 0

    def step(self, tick: int, lights: Lights) -> TickResult:
        """Advance the simulation by one tick under the applied light map."""
        # Both checks run before any random draw, so a rejected call changes nothing.
        self._check_tick(tick)
        self._check_lights(lights)
        # Arrivals come before service, so a vehicle arriving on an empty green
        # road leaves on the same tick (a wait of zero).
        arrivals = self._add_arrivals(tick)
        departures = self._discharge(tick, lights)
        self._next_tick = tick + 1
        # Queue length is measured after service.
        served = {road: sum(d["road"] == road for d in departures) for road in ROADS}
        return {
            "roads": {road: self._sample(road, arrivals[road], served[road]) for road in ROADS},
            "departures": departures,
        }

    def _check_tick(self, tick: object) -> None:
        if type(tick) is not int or tick != self._next_tick:
            raise ValueError(f"expected tick {self._next_tick}, got {tick!r}")

    @staticmethod
    def _check_lights(lights: object) -> None:
        # The actuator (WP-03) owns which colours are safe; here we only check
        # that the map has the Lights shape: four roads, each a known colour.
        if not isinstance(lights, dict) or set(lights) != set(ROADS):
            raise ValueError(f"lights must have exactly the keys {ROADS}, got {lights!r}")
        for road in ROADS:
            if lights[road] not in LIGHT_STATES:
                raise ValueError(f"light for {road} must be one of {LIGHT_STATES}, got {lights[road]!r}")

    def _add_arrivals(self, tick: int) -> dict[Road, int]:
        arrivals: dict[Road, int] = {}
        for road in ROADS:
            # Always draw, even for probability 0 or 1, to keep the stream aligned.
            draw = self._random.random()
            arrived = draw < self._probabilities[road]
            if arrived:
                self._queues[road].append((self._next_vehicle_id, tick))
                self._next_vehicle_id += 1
            arrivals[road] = int(arrived)
        return arrivals

    def _discharge(self, tick: int, lights: Lights) -> list[Departure]:
        # No random draws here, so the lights can never change future arrivals.
        departures: list[Departure] = []
        for road in ROADS:
            if lights[road] != "green":
                continue  # Yellow and red serve nobody.
            queue = self._queues[road]
            for _ in range(min(DISCHARGE_PER_ROAD_PER_TICK, len(queue))):
                # popleft takes the oldest vehicle: first in, first out.
                vehicle_id, arrival_tick = queue.popleft()
                departures.append({
                    "road": road,
                    "vehicle_id": vehicle_id,
                    "arrival_tick": arrival_tick,
                    "departure_tick": tick,
                })
        return departures

    def _sample(self, road: Road, arrivals: int, departures: int) -> RoadSample:
        return {
            "arrivals": arrivals,
            "departures": departures,
            "queue_length": len(self._queues[road]),
        }
