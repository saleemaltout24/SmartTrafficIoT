"""WP-02 virtual IoT sensors: one reading per road from a simulation tick.

There is one virtual sensor per approach. Each tick, build_readings turns the
simulator's TickResult into four SensorReading messages in ROADS order. It is a
pure conversion: main (WP-01) publishes the readings through MQTT (WP-03).
"""

from config import ROADS, SCHEMA_VERSION
from contracts import SensorReading, TickResult, validate_sensor_reading


def build_readings(
    run_id: str, tick: int, timestamp: str, result: TickResult
) -> list[SensorReading]:
    """Return the four sensor readings for one tick, in ROADS order."""
    samples = result["roads"]
    if set(samples) != set(ROADS):
        raise ValueError(f"result must have exactly the roads {ROADS}, got {list(samples)!r}")

    readings: list[SensorReading] = []
    for road in ROADS:
        sample = samples[road]
        reading: SensorReading = {
            "version": SCHEMA_VERSION,
            "run_id": run_id,
            "tick": tick,
            "timestamp": timestamp,
            "road": road,
            "arrivals": sample["arrivals"],
            "departures": sample["departures"],
            # Measured after service, as the simulator reports it.
            "queue_length": sample["queue_length"],
        }
        # Check against the shared schema, so main never receives a message
        # that subscribers would reject.
        if not validate_sensor_reading(reading):
            raise ValueError(f"invalid sensor reading for {road}: {reading!r}")
        readings.append(reading)
    return readings
