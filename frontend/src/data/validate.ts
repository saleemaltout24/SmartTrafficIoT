// Browser-side boundary checks for CONTRACT.md §2, §3, §7 and §8.
// Shared types vanish at runtime, so every payload is checked before it reaches the UI.
import type {
  Comparison, Event, Frame, Junction, Lane, Link, Map as NetworkMap, Metrics, Observation,
  Outcome, Plan, Receipt, Request, RoadWait, RunInfo, Sample, Spec, Status, StreamMessage, Vehicle,
} from "../../shared/types";

type Check = (value: unknown) => boolean;

const int: Check = v => Number.isSafeInteger(v) && (v as number) >= 0;
const finite: Check = v => typeof v === "number" && Number.isFinite(v);
const positive: Check = v => finite(v) && (v as number) >= 0;
const bool: Check = v => typeof v === "boolean";
const text: Check = v => typeof v === "string" && v.length > 0;
const match = (pattern: RegExp): Check => v => typeof v === "string" && pattern.test(v);
const oneOf = (...values: unknown[]): Check => v => values.includes(v);
const nullable = (check: Check): Check => v => v === null || check(v);
const list = (check: Check): Check => v => Array.isArray(v) && v.every(check);

/** Closed record. The key type makes a missing or misspelled field a compile error. */
function record<T>(fields: Record<keyof T & string, Check>): Check {
  const entries = Object.entries<Check>(fields);
  return v => typeof v === "object" && v !== null && !Array.isArray(v)
    && Object.keys(v).length === entries.length
    && entries.every(([key, check]) => Object.hasOwn(v, key) && check((v as Record<string, unknown>)[key]));
}

const id = match(/^[A-Za-z0-9_-]{1,64}$/);
const runId = match(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
const junctionId = match(/^J(0[1-9]|[1-9]\d)$/);
const laneId = match(/^J(0[1-9]|[1-9]\d)\.[NESW]\.(in|out)\.[012]$/);
const movementId = match(/^J(0[1-9]|[1-9]\d)\.[NESW]\.[RTL]$/);
const phaseId = match(/^J(0[1-9]|[1-9]\d)\.P[NESW]$/);
const utc = match(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/);
const kind = oneOf("normal", "ambulance");
const eventKind = oneOf("ambulance", "blockage");
const policy = oneOf("fixed", "adaptive_v1", "adaptive_v2");
const scenario = oneOf("low", "balanced", "uneven", "ambulance", "blockage");

const requestFields: Record<keyof Request, Check> = {
  event_id: id, junction_id: junctionId, kind: eventKind, at: int, end: int,
  lane_id: laneId, vehicle_id: nullable(id),
};
const request = record<Request>(requestFields);
const event = record<Event>({
  ...requestFields,
  state: oneOf("scheduled", "active", "passed", "cleared", "rejected", "expired"),
  activated: nullable(int), resolved: nullable(int), reason: nullable(text),
});
const spec = record<Spec>({
  run_id: runId, scenario, policy, seed: int, horizon: int, network_id: id, demand_id: id,
  schedule: list(request),
});
const runInfo = record<RunInfo>({
  spec, state: oneOf("running", "finished", "failed"), started_at: utc, ended_at: nullable(utc),
  reason: nullable(text), revision: text, sumo_version: text, input_hash: match(/^[0-9a-f]{64}$/),
});

const point: Check = v => Array.isArray(v) && v.length === 2 && v.every(finite);
const size: Check = v => positive(v) && v !== 0;
const lane = record<Lane>({
  id: laneId, shape: v => list(point)(v) && (v as unknown[]).length >= 2, width_m: size, length_m: size,
});
const link = record<Link>({ index: int, id: movementId, from_lane: laneId, to_lane: laneId });
const junction = record<Junction>({
  id: junctionId, tls_id: text, lanes: list(lane), links: list(link), conflicts: list(list(bool)),
});
const networkMap = record<NetworkMap>({ network_id: id, bounds: list(finite), junctions: list(junction) });

const sample = record<Sample>({
  lane_id: laneId, queue: int, count: int, speed_mps: positive, wait_s: positive, exit_free_m: positive,
});
const header = { v: oneOf(2), run_id: runId, junction_id: junctionId, tick: int };
const observation = record<Observation>({ ...header, samples: list(sample) });
const plan = record<Plan>({
  junction_id: junctionId, epoch: int, state: oneOf("red", "green", "yellow"), phase: nullable(phaseId),
  since: int, until: int, signals: match(/^[ryG]{12}$/), ack_id: nullable(id),
  cause: oneOf("startup", "start", "deadline", "end", "ineligible", "stale", "fault", "clearance"),
});
const status = record<Status>({
  ...header, plan, health: oneOf("ok", "warming", "stale", "offline", "timeout"),
});
const vehicle = record<Vehicle>({
  id, kind, x: finite, y: finite, heading_deg: v => positive(v) && (v as number) < 360,
  speed_mps: positive, lane_id: nullable(laneId), wait_s: positive,
});
const outcome = record<Outcome>({
  id, kind, origin: oneOf("N", "E", "S", "W"), junction_id: junctionId, scheduled: int,
  entered: nullable(int), passed: nullable(int), arrived: nullable(int), wait_s: positive,
});
const frame = record<Frame>({
  v: oneOf(2), run_id: runId, tick: int, time_s: int, committed_at: utc, statuses: list(status),
  observations: list(observation), vehicles: list(vehicle), outcomes: list(outcome), events: list(event),
});

const metric = nullable(positive);
const metrics = record<Metrics>({
  run_id: runId, seed: int, policy, scheduled: int, inserted: int, passed: int, arrived: int,
  unfinished: int, pending: int, throughput_per_min: positive, mean_travel_s: metric, mean_wait_s: metric,
  unfinished_wait_s: positive, mean_queue: positive, max_queue: int,
  road_wait_s: record<RoadWait>({ N: metric, E: metric, S: metric, W: metric }),
  fairness_gap_s: metric, wasted_green_s: int, ambulance_delay_s: metric, normal_wait_s: metric,
  recovery_s: metric,
});

/** Strictly ascending means unique and ordered, as §2 requires of keyed arrays. */
const ascending = (ids: string[]) => ids.every((value, i) => i === 0 || ids[i - 1] < value);

function planAgrees(p: Plan): boolean {
  if (p.state === "red") return p.phase === null && p.signals === "r".repeat(12);
  if (p.phase?.slice(0, 3) !== p.junction_id) return false;
  const lit = p.state === "green" ? "G" : "y";
  const road = "NESW".indexOf(p.phase.slice(-1));
  return p.signals.includes(lit)
    && [...p.signals].every((s, i) => s === "r" || (s === lit && Math.floor(i / 3) === road));
}

export const isRunInfo = (v: unknown): v is RunInfo => runInfo(v);
export const isRunList = (v: unknown): v is RunInfo[] => list(runInfo)(v);
export const isEventList = (v: unknown): v is Event[] => list(event)(v);
export const isReceipt = (v: unknown): v is Receipt =>
  record<Receipt>({ run_id: runId, event_id: id, state: oneOf("queued") })(v);
export const isComparison = (v: unknown): v is Comparison =>
  record<Comparison>({ scenario, seeds: list(int), rows: list(metrics) })(v);

export function isMap(v: unknown): v is NetworkMap {
  if (!networkMap(v)) return false;
  const { bounds, junctions } = v as NetworkMap;
  return bounds.length === 4 && bounds[0] < bounds[2] && bounds[1] < bounds[3]
    && junctions.length > 0 && ascending(junctions.map(j => j.id))
    && junctions.every(j => j.lanes.length === 24 && ascending(j.lanes.map(l => l.id))
      && j.links.length === 12 && j.links.every((l, i) => l.index === i));
}

export function isFrame(v: unknown): v is Frame {
  if (!frame(v)) return false;
  const f = v as Frame;
  const agrees = (h: { run_id: string; tick: number }) => h.run_id === f.run_id && h.tick === f.tick;
  return f.time_s === f.tick + 1
    && f.statuses.every(s => agrees(s) && s.plan.junction_id === s.junction_id && planAgrees(s.plan))
    && f.observations.every(o => agrees(o) && o.samples.length === 12
      && ascending(o.samples.map(s => s.lane_id))
      && o.samples.every(s => s.lane_id.startsWith(`${o.junction_id}.`) && s.lane_id.includes(".in.")
        && s.queue <= s.count))
    && ascending(f.statuses.map(s => s.junction_id))
    && f.statuses.map(s => s.junction_id).join() === f.observations.map(o => o.junction_id).join()
    && ascending(f.vehicles.map(x => x.id)) && ascending(f.outcomes.map(x => x.id))
    && ascending(f.events.map(x => x.event_id));
}

/** A frame must describe exactly the junctions of the map it will be drawn on. */
export const fitsMap = (f: Frame, map: NetworkMap): boolean =>
  f.statuses.map(s => s.junction_id).join() === map.junctions.map(j => j.id).join();

export function isStreamMessage(v: unknown): v is StreamMessage {
  if (typeof v !== "object" || v === null) return false;
  const m = v as Record<string, unknown>;
  if (m.type === "heartbeat") {
    return record<{ v: 2; type: string; run_id: string; last_tick: number | null }>({
      v: oneOf(2), type: text, run_id: runId, last_tick: nullable(int),
    })(v);
  }
  const body: Check = m.type === "frame" ? isFrame : m.type === "finished" ? isRunInfo : () => false;
  return record<{ v: 2; type: string; data: unknown }>({ v: oneOf(2), type: text, data: body })(v);
}
