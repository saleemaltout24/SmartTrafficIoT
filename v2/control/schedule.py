"""Register requests once. The simulation engine owns all physical transitions."""
from v2.shared.types import Event, Junction, Request, Spec
from v2.shared.validation import matches, valid_event


class Schedule:
    def __init__(self, spec: Spec, junctions: list[Junction]):
        self.horizon = spec["horizon"]
        self.lanes = {j["id"]: {lane["id"] for lane in j["lanes"]} for j in junctions}
        self.requests: dict[str, Request] = {}
        self.previous: dict[str, Event] = {}
        self.initial = self.register(0, spec["schedule"])
        if len(self.initial) != len(spec["schedule"]):
            raise ValueError("Duplicate scenario event ID")

    def register(self, tick: int, requests: list[Request]) -> list[Event]:
        additions = []
        for request in requests:
            if not matches(request, Request):
                raise ValueError("Invalid event request")
            key = request["event_id"]
            if key in self.requests:
                # A conflicting resubmission cannot overwrite the existing event.
                continue
            event: Event = {**request, "state": "scheduled", "activated": None,
                            "resolved": None, "reason": None}
            if (not valid_event(event) or request["end"] > self.horizon
                    or request["lane_id"] not in self.lanes.get(request["junction_id"], set())):
                raise ValueError(f"Invalid event target or window: {key}")
            if request["at"] < tick:
                event.update(state="rejected", resolved=tick, reason="late_event")
            self.requests[key] = request.copy()
            additions.append(event)
        return additions

    def drain(self, tick: int, requests: list[Request]) -> list[Event]:
        batch = self.register(tick, requests)
        if tick == 0:
            batch.extend(self.initial)
        return sorted(batch, key=lambda e: (e["at"], e["event_id"]))

    def verify(self, events: list[Event], boundary: int) -> None:
        if ([e["event_id"] for e in events] != sorted(self.requests)
                or any(not valid_event(e) for e in events)):
            raise RuntimeError("Invalid or incomplete event snapshot")
        for event in events:
            request = self.requests[event["event_id"]]
            if any(event[key] != value for key, value in request.items()):
                raise RuntimeError("Engine changed registered event identity")

            prior = self.previous.get(event["event_id"])
            if prior and prior["resolved"] is not None and prior != event:
                raise RuntimeError("Engine changed a terminal event")
            if prior and prior["activated"] is not None and prior["activated"] != event["activated"]:
                raise RuntimeError("Engine changed event activation")
            if ((event["activated"] is not None and event["activated"] > boundary)
                    or (event["resolved"] is not None and event["resolved"] > boundary)):
                raise RuntimeError("Future event transition")
            self.previous[event["event_id"]] = event.copy()
