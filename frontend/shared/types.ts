// Generated from v2.shared.types by tests.v2.foundation.typescript.
export type Road = "N" | "E" | "S" | "W";
export type Policy = "fixed" | "adaptive_v1" | "adaptive_v2";
export type Scenario = "low" | "balanced" | "uneven" | "ambulance" | "blockage";
export type Kind = "normal" | "ambulance";
export interface Lane {
  id: string;
  shape: Array<Array<number>>;
  width_m: number;
  length_m: number;
}

export interface Link {
  index: number;
  id: string;
  from_lane: string;
  to_lane: string;
}

export interface Junction {
  id: string;
  tls_id: string;
  lanes: Array<Lane>;
  links: Array<Link>;
  conflicts: Array<Array<boolean>>;
}

export interface Map {
  network_id: string;
  bounds: Array<number>;
  junctions: Array<Junction>;
}

export interface Request {
  event_id: string;
  junction_id: string;
  kind: "ambulance" | "blockage";
  at: number;
  end: number;
  lane_id: string;
  vehicle_id: string | null;
}

export interface Event {
  event_id: string;
  junction_id: string;
  kind: "ambulance" | "blockage";
  at: number;
  end: number;
  lane_id: string;
  vehicle_id: string | null;
  state: "scheduled" | "active" | "passed" | "cleared" | "rejected" | "expired";
  activated: number | null;
  resolved: number | null;
  reason: string | null;
}

export interface Spec {
  run_id: string;
  scenario: "low" | "balanced" | "uneven" | "ambulance" | "blockage";
  policy: "fixed" | "adaptive_v1" | "adaptive_v2";
  seed: number;
  horizon: number;
  network_id: string;
  demand_id: string;
  schedule: Array<Request>;
}

export interface RunInfo {
  spec: Spec;
  state: "running" | "finished" | "failed";
  started_at: string;
  ended_at: string | null;
  reason: string | null;
  revision: string;
  sumo_version: string;
  input_hash: string;
}

export interface Sample {
  lane_id: string;
  queue: number;
  count: number;
  speed_mps: number;
  wait_s: number;
  exit_free_m: number;
}

export interface Vehicle {
  id: string;
  kind: "normal" | "ambulance";
  x: number;
  y: number;
  heading_deg: number;
  speed_mps: number;
  lane_id: string | null;
  wait_s: number;
}

export interface Outcome {
  id: string;
  kind: "normal" | "ambulance";
  origin: "N" | "E" | "S" | "W";
  junction_id: string;
  scheduled: number;
  entered: number | null;
  passed: number | null;
  arrived: number | null;
  wait_s: number;
}

export interface Plan {
  junction_id: string;
  epoch: number;
  state: "red" | "green" | "yellow";
  phase: string | null;
  since: number;
  until: number;
  signals: string;
  ack_id: string | null;
  cause: "startup" | "start" | "deadline" | "end" | "ineligible" | "stale" | "fault" | "clearance";
}

export interface Header {
  v: 2;
  run_id: string;
  junction_id: string;
  tick: number;
}

export interface Observation {
  v: 2;
  run_id: string;
  junction_id: string;
  tick: number;
  samples: Array<Sample>;
}

export interface Command {
  v: 2;
  run_id: string;
  junction_id: string;
  tick: number;
  command_id: string;
  epoch: number;
  action: "start" | "extend" | "end";
  phase: string;
  duration_s: number;
}

export interface Status {
  v: 2;
  run_id: string;
  junction_id: string;
  tick: number;
  plan: Plan;
  health: "ok" | "warming" | "stale" | "offline" | "timeout";
}

export interface EventMessage {
  v: 2;
  run_id: string;
  junction_id: string;
  tick: number;
  events: Array<Event>;
}

export interface Result {
  confirmed: Array<Plan>;
  observations: Array<Observation>;
  vehicles: Array<Vehicle>;
  outcomes: Array<Outcome>;
  events: Array<Event>;
}

export interface Frame {
  v: 2;
  run_id: string;
  tick: number;
  time_s: number;
  committed_at: string;
  statuses: Array<Status>;
  observations: Array<Observation>;
  vehicles: Array<Vehicle>;
  outcomes: Array<Outcome>;
  events: Array<Event>;
}

export interface RoadWait {
  N: number | null;
  E: number | null;
  S: number | null;
  W: number | null;
}

export interface Metrics {
  run_id: string;
  seed: number;
  policy: "fixed" | "adaptive_v1" | "adaptive_v2";
  scheduled: number;
  inserted: number;
  passed: number;
  arrived: number;
  unfinished: number;
  pending: number;
  throughput_per_min: number;
  mean_travel_s: number | null;
  mean_wait_s: number | null;
  unfinished_wait_s: number;
  mean_queue: number;
  max_queue: number;
  road_wait_s: RoadWait;
  fairness_gap_s: number | null;
  wasted_green_s: number;
  ambulance_delay_s: number | null;
  normal_wait_s: number | null;
  recovery_s: number | null;
}

export interface Comparison {
  scenario: "low" | "balanced" | "uneven" | "ambulance" | "blockage";
  seeds: Array<number>;
  rows: Array<Metrics>;
}

export interface ComparisonRequest {
  run_ids: Array<string>;
}

export interface Receipt {
  run_id: string;
  event_id: string;
  state: "queued";
}

export interface ApiError {
  code: "unknown_run" | "missing_tick" | "inactive_run" | "late_event" | "duplicate_id" | "incompatible_runs" | "invalid_request" | "unavailable";
  detail: string;
}

export interface FrameMessage {
  v: 2;
  type: "frame";
  data: Frame;
}

export interface Heartbeat {
  v: 2;
  type: "heartbeat";
  run_id: string;
  last_tick: number | null;
}

export interface Finished {
  v: 2;
  type: "finished";
  data: RunInfo;
}

export type StreamMessage = FrameMessage | Heartbeat | Finished;
