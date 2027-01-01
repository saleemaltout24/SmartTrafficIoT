"""Required JSON fields. A nullable value is never an optional key."""
from typing import Literal, TypedDict

Road = Literal["N", "E", "S", "W"]
Policy = Literal["fixed", "adaptive_v1", "adaptive_v2"]
Scenario = Literal["low", "balanced", "uneven", "ambulance", "blockage"]
Kind = Literal["normal", "ambulance"]


class Lane(TypedDict):
    id: str
    shape: list[list[float]]
    width_m: float
    length_m: float


class Link(TypedDict):
    index: int
    id: str
    from_lane: str
    to_lane: str


class Junction(TypedDict):
    id: str
    tls_id: str
    lanes: list[Lane]
    links: list[Link]
    conflicts: list[list[bool]]


class Map(TypedDict):
    network_id: str
    bounds: list[float]
    junctions: list[Junction]


class Request(TypedDict):
    event_id: str
    junction_id: str
    kind: Literal["ambulance", "blockage"]
    at: int
    end: int
    lane_id: str
    vehicle_id: str | None


class Event(Request):
    state: Literal["scheduled", "active", "passed", "cleared", "rejected", "expired"]
    activated: int | None
    resolved: int | None
    reason: str | None


class Spec(TypedDict):
    run_id: str
    scenario: Scenario
    policy: Policy
    seed: int
    horizon: int
    network_id: str
    demand_id: str
    schedule: list[Request]


class RunInfo(TypedDict):
    spec: Spec
    state: Literal["running", "finished", "failed"]
    started_at: str
    ended_at: str | None
    reason: str | None
    revision: str
    sumo_version: str
    input_hash: str


class Sample(TypedDict):
    lane_id: str
    queue: int
    count: int
    speed_mps: float
    wait_s: float
    exit_free_m: float


class Vehicle(TypedDict):
    id: str
    kind: Kind
    x: float
    y: float
    heading_deg: float
    speed_mps: float
    lane_id: str | None
    wait_s: float


class Outcome(TypedDict):
    id: str
    kind: Kind
    origin: Road
    junction_id: str
    scheduled: int
    entered: int | None
    passed: int | None
    arrived: int | None
    wait_s: float


class Plan(TypedDict):
    junction_id: str
    epoch: int
    state: Literal["red", "green", "yellow"]
    phase: str | None
    since: int
    until: int
    signals: str
    ack_id: str | None
    cause: Literal["startup", "start", "deadline", "end", "ineligible",
                   "stale", "fault", "clearance"]


class Header(TypedDict):
    v: Literal[2]
    run_id: str
    junction_id: str
    tick: int


class Observation(Header):
    samples: list[Sample]


class Command(Header):
    command_id: str
    epoch: int
    action: Literal["start", "extend", "end"]
    phase: str
    duration_s: int


class Status(Header):
    plan: Plan
    health: Literal["ok", "warming", "stale", "offline", "timeout"]


class EventMessage(Header):
    events: list[Event]


class Result(TypedDict):
    confirmed: list[Plan]
    observations: list[Observation]
    vehicles: list[Vehicle]
    outcomes: list[Outcome]
    events: list[Event]


class Frame(TypedDict):
    v: Literal[2]
    run_id: str
    tick: int
    time_s: int
    committed_at: str
    statuses: list[Status]
    observations: list[Observation]
    vehicles: list[Vehicle]
    outcomes: list[Outcome]
    events: list[Event]


class RoadWait(TypedDict):
    N: float | None
    E: float | None
    S: float | None
    W: float | None


class Metrics(TypedDict):
    run_id: str
    seed: int
    policy: Policy
    scheduled: int
    inserted: int
    passed: int
    arrived: int
    unfinished: int
    pending: int
    throughput_per_min: float
    mean_travel_s: float | None
    mean_wait_s: float | None
    unfinished_wait_s: float
    mean_queue: float
    max_queue: int
    road_wait_s: RoadWait
    fairness_gap_s: float | None
    wasted_green_s: int
    ambulance_delay_s: float | None
    normal_wait_s: float | None
    recovery_s: float | None


class Comparison(TypedDict):
    scenario: Scenario
    seeds: list[int]
    rows: list[Metrics]


class ComparisonRequest(TypedDict):
    run_ids: list[str]


class Receipt(TypedDict):
    run_id: str
    event_id: str
    state: Literal["queued"]


class ApiError(TypedDict):
    code: Literal["unknown_run", "missing_tick", "inactive_run", "late_event",
                  "duplicate_id", "incompatible_runs", "invalid_request", "unavailable"]
    detail: str


class FrameMessage(TypedDict):
    v: Literal[2]
    type: Literal["frame"]
    data: Frame


class Heartbeat(TypedDict):
    v: Literal[2]
    type: Literal["heartbeat"]
    run_id: str
    last_tick: int | None


class Finished(TypedDict):
    v: Literal[2]
    type: Literal["finished"]
    data: RunInfo


StreamMessage = FrameMessage | Heartbeat | Finished
