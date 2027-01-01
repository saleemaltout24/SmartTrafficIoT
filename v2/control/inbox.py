"""Bounded MQTT echo batches. Only a validated broker echo can reach control."""
from copy import deepcopy
import time

from v2.shared import config as c
from v2.shared.ports import Bus
from v2.shared.validation import validate


class Offline(Exception):
    """The entire batch must be discarded, even if only one topic failed."""


class Inbox:
    def __init__(self, bus: Bus, run_id: str, clock=time):
        self.bus = bus
        self.run_id = run_id
        self.clock = clock
        self.generation = None

    def wait_ready(self) -> None:
        deadline = self.clock.monotonic() + c.MQTT_STARTUP_TIMEOUT_S
        while True:
            ready, generation = self.bus.health()
            if ready:
                self.generation = generation
                return
            left = deadline - self.clock.monotonic()
            if left <= 0:
                raise RuntimeError("MQTT subscription startup timed out")
            self.clock.sleep(min(0.05, left))

    def check(self) -> None:
        ready, generation = self.bus.health()
        changed = generation != self.generation
        self.generation = generation
        if changed or not ready:
            raise Offline

    def _drain(self):
        self.check()
        messages = self.bus.drain()
        self.check()
        return messages

    def publish(self, suffix: str, payload: dict) -> None:
        topic = c.topic(self.run_id, payload["junction_id"], suffix)
        if not validate(topic, payload):
            raise RuntimeError(f"Invalid outbound {suffix}")
        self.check()
        try:
            self.bus.publish(topic, deepcopy(payload))
        except RuntimeError as error:
            raise Offline from error

    def discard_late(self, observations: dict) -> None:
        """Never revive an expired batch. Fence conflicts with already accepted data."""
        for topic, payload in self._drain():
            if not validate(topic, payload):
                continue
            j = payload["junction_id"]
            previous = observations.get(j)
            if (previous and topic == c.topic(self.run_id, j, "sensors")
                    and payload["tick"] == previous["tick"] and payload != previous):
                raise Offline

    def exchange(self, suffix: str, expected: dict) -> dict:
        """One shared deadline, including publish time, irrespective of junction count."""
        if not expected:
            return {}
        started = self.clock.monotonic()
        retry = started + c.RETRY_MS / 1000
        deadline = started + c.TIMEOUT_MS / 1000
        received = {}
        retried = False

        def publish_missing():
            for j, payload in expected.items():
                if j not in received and self.clock.monotonic() < deadline:
                    self.publish(suffix, payload)

        publish_missing()
        while self.clock.monotonic() < deadline:
            batch = self._drain()
            if self.clock.monotonic() >= deadline:
                break
            for topic, payload in batch:
                if not validate(topic, payload):
                    continue
                j = payload["junction_id"]
                if j not in expected or topic != c.topic(self.run_id, j, suffix):
                    continue
                original = expected[j]
                if payload["tick"] != original["tick"]:
                    continue
                if suffix == "command" and payload["epoch"] != original["epoch"]:
                    continue
                # Same identity but different contents is a fault, not a retry.
                if payload != original:
                    raise Offline
                if j not in received:
                    received[j] = deepcopy(payload)
            if len(received) == len(expected):
                break
            now = self.clock.monotonic()
            if not retried and now >= retry:
                retried = True
                publish_missing()
                continue
            wake = deadline if retried else retry
            if wake > now:
                self.clock.sleep(min(0.005, wake - now))
        self.check()
        return received
