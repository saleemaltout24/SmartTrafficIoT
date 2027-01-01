// Deterministic stand-in for the simulation, one Frame per tick. Cars follow the map's lanes,
// keep their distance and obey the lamps, so the browser can be built before SUMO is connected.
import type {
  Event, Frame, Kind, Map as NetworkMap, Observation, Outcome, Plan, Request, Sample, Spec, Status, Vehicle,
} from "../../shared/types";
import { ROADS } from "./map";
import { Signals } from "./signals";

const SUBSTEP = 0.25;
const MAX_SPEED = 13.9;
const ACCEL = 2.6;
const BRAKE = 4.5;
const CAR_M = 5;
const GAP_M = 2.5;
const STOP_MARGIN = 0.5;
const STOPPED = 0.1;
const DEMAND: Record<Spec["scenario"], number[]> = {
  low: [0.1, 0.1, 0.1, 0.1], balanced: [0.3, 0.3, 0.3, 0.3], uneven: [0.8, 0.2, 0.8, 0.2],
  ambulance: [0.3, 0.3, 0.3, 0.3], blockage: [0.3, 0.3, 0.3, 0.3],
};

/** One movement from map edge to map edge. Every exit lane is fed by one link, so nothing merges. */
interface Track { fromLane: string; toLane: string; points: number[][]; at: number[]; stop: number; exit: number; end: number }
interface Car { id: string; kind: Kind; link: number; s: number; v: number; waited: number; stoppedFor: number; passed: boolean }
interface Departure { id: string; kind: Kind; link: number; second: number }

export class Traffic {
  readonly horizon: number;
  events: Event[];
  private tick = 0;
  private readonly tracks: Track[];
  private readonly signals: Signals;
  private readonly departures: Departure[];
  private next = 0;
  private readonly pending: Departure[][] = Array.from({ length: 12 }, () => []);
  private readonly cars: Car[][] = Array.from({ length: 12 }, () => []); // front of the track first
  private readonly outcomes = new Map<string, Outcome>();
  private samples: Sample[] | null = null;
  private readonly junctionId: string;

  constructor(private readonly spec: Spec, map: NetworkMap, private readonly startedAt: number) {
    const [junction] = map.junctions;
    this.junctionId = junction.id;
    this.horizon = spec.horizon;
    const shapes = new Map(junction.lanes.map(l => [l.id, l.shape]));
    this.tracks = junction.links.map(l => track(l.from_lane, l.to_lane, shapes.get(l.from_lane)!, shapes.get(l.to_lane)!));
    this.signals = new Signals(junction, spec.policy);
    this.departures = schedule(spec);
    this.events = spec.schedule.map(scheduled);
  }

  /** Same request twice is harmless; a late one is recorded as rejected (§6). */
  submit(request: Request): void {
    if (this.events.some(e => e.event_id === request.event_id)) return;
    const event = scheduled(request);
    this.events.push(request.at < this.tick ? { ...event, ...rejected("late_event", this.tick) } : event);
  }

  /** Simulate [tick, tick + 1) and return its committed frame. */
  step(): Frame {
    const { tick } = this;
    this.events = this.events.map(e => this.transition(e, tick));
    const health: Status["health"] = tick === 0 ? "warming" : "ok";
    const plan = this.signals.advance(tick, this.samples, this.events);
    for (; this.departures[this.next]?.second === tick; this.next++) this.schedule(this.departures[this.next]);
    this.insert(tick);
    for (let i = 0; i < 1 / SUBSTEP; i++) this.cars.forEach((cars, link) => this.move(cars, link, plan));
    this.finishStep(tick + 1);
    this.samples = this.measure();
    this.tick++;
    if (this.tick === this.horizon) {
      this.events = this.events.map(e => (e.end === this.horizon ? this.transition(e, this.horizon) : e));
    }
    return this.frame(tick, plan, health);
  }

  private schedule(d: Departure): void {
    this.pending[d.link].push(d);
    this.outcomes.set(d.id, {
      id: d.id, kind: d.kind, origin: ROADS[Math.floor(d.link / 3)], junction_id: this.junctionId,
      scheduled: d.second, entered: null, passed: null, arrived: null, wait_s: 0,
    });
  }

  private insert(tick: number): void {
    const closed = this.closedLanes();
    this.pending.forEach((queue, link) => {
      const last = this.cars[link].at(-1);
      const room = last ? last.s - CAR_M - GAP_M : Infinity;
      if (!queue.length || room < 0 || closed.has(this.tracks[link].fromLane)) return;
      const { id, kind } = queue.shift()!;
      this.cars[link].push({ id, kind, link, s: 0, v: Math.min(MAX_SPEED, safeSpeed(room, last?.v ?? MAX_SPEED)), waited: 0, stoppedFor: 0, passed: false });
      this.update(id, { entered: tick });
    });
  }

  private move(cars: Car[], link: number, plan: Plan): void {
    const { stop } = this.tracks[link];
    const lamp = plan.signals[link];
    cars.forEach((car, i) => {
      let limit = Math.min(MAX_SPEED, car.v + ACCEL * SUBSTEP);
      const leader = cars[i - 1];
      if (leader) limit = Math.min(limit, safeSpeed(leader.s - CAR_M - GAP_M - car.s, leader.v));
      const toLine = stop - STOP_MARGIN - car.s;
      const mustStop = lamp === "r" || (lamp === "y" && car.v ** 2 / (2 * BRAKE) <= toLine);
      if (!car.passed && mustStop && car.s < stop) limit = Math.min(limit, safeSpeed(Math.max(0, toLine), 0));
      car.v = Math.max(0, limit);
      car.s += car.v * SUBSTEP;
      if (car.s >= stop) car.passed = true;
    });
  }

  private finishStep(boundary: number): void {
    this.cars.forEach((cars, link) => {
      const { stop, end } = this.tracks[link];
      for (const car of cars) {
        const stopped = car.v < STOPPED;
        car.stoppedFor = stopped ? car.stoppedFor + 1 : 0;
        if (stopped) this.update(car.id, { wait_s: ++car.waited });
        if (car.s >= stop && this.outcomes.get(car.id)!.passed === null) {
          this.update(car.id, { passed: boundary });
          this.events = this.events.map(e => (e.vehicle_id === car.id && e.state === "active"
            ? { ...e, state: "passed", resolved: boundary } : e));
        }
        if (car.s >= end) this.update(car.id, { arrived: boundary });
      }
      this.cars[link] = cars.filter(car => car.s < end);
    });
  }

  private transition(e: Event, tick: number): Event {
    if (e.state === "active" && tick >= e.end) {
      return { ...e, state: e.kind === "blockage" ? "cleared" : "expired", resolved: e.end };
    }
    if (e.state !== "scheduled" || tick < e.at) return e;
    if (e.kind === "blockage") {
      const overlaps = this.events.some(o => o !== e && o.kind === "blockage" && o.state === "active"
        && o.lane_id === e.lane_id && tick < o.end);
      return overlaps ? { ...e, ...rejected("overlap", tick) } : { ...e, state: "active", activated: tick };
    }
    if (tick >= e.end) return { ...e, state: "expired", resolved: e.end };
    const trip = this.departures.find(d => d.id === e.vehicle_id);
    if (!trip || trip.kind !== "ambulance" || this.tracks[trip.link].fromLane !== e.lane_id) {
      return { ...e, ...rejected("invalid_route", tick) };
    }
    const progress = this.outcomes.get(trip.id);
    if (progress && progress.passed !== null) return { ...e, ...rejected("already_passed", tick) };
    return progress && progress.entered !== null ? { ...e, state: "active", activated: tick } : e;
  }

  private closedLanes(): Set<string> {
    return new Set(this.events.filter(e => e.kind === "blockage" && e.state === "active").map(e => e.lane_id));
  }

  private measure(): Sample[] {
    return this.tracks.map((t, link): Sample => {
      const inbound = this.cars[link].filter(c => c.s < t.stop);
      const queued = inbound.filter(c => c.v < STOPPED);
      const rear = this.cars[link].filter(c => c.s >= t.exit).map(c => c.s - CAR_M - t.exit);
      return {
        lane_id: t.fromLane, queue: queued.length, count: inbound.length,
        speed_mps: round(inbound.reduce((sum, c) => sum + c.v, 0) / (inbound.length || 1)),
        wait_s: Math.max(0, ...queued.map(c => c.stoppedFor)),
        exit_free_m: round(Math.min(t.end - t.exit, Math.max(0, Math.min(Infinity, ...rear)))),
      };
    }).sort((a, b) => (a.lane_id < b.lane_id ? -1 : 1));
  }

  private frame(tick: number, plan: Plan, health: Status["health"]): Frame {
    const header = { v: 2 as const, run_id: this.spec.run_id, junction_id: this.junctionId, tick };
    const observation: Observation = { ...header, samples: this.samples! };
    const vehicles = this.cars.flat().map((car): Vehicle => {
      const t = this.tracks[car.link];
      const { x, y, heading } = locate(t, car.s);
      return {
        id: car.id, kind: car.kind, x: round(x), y: round(y), heading_deg: round(heading) % 360,
        speed_mps: round(car.v), wait_s: car.waited,
        lane_id: car.s < t.stop ? t.fromLane : car.s >= t.exit ? t.toLane : null,
      };
    });
    return {
      v: 2, run_id: this.spec.run_id, tick, time_s: tick + 1,
      committed_at: new Date(this.startedAt + (tick + 1) * 1000).toISOString(),
      statuses: [{ ...header, plan, health }], observations: [observation],
      vehicles: vehicles.sort(byId), outcomes: [...this.outcomes.values()].sort(byId),
      events: [...this.events].sort((a, b) => (a.event_id < b.event_id ? -1 : 1)),
    };
  }

  /** Replace rather than mutate: earlier frames share these objects. */
  private update(id: string, change: Partial<Outcome>): void {
    this.outcomes.set(id, { ...this.outcomes.get(id)!, ...change });
  }
}

const byId = (a: { id: string }, b: { id: string }) => (a.id < b.id ? -1 : 1);
const round = (v: number) => Math.round(v * 100) / 100;
const scheduled = (r: Request): Event => ({ ...r, state: "scheduled", activated: null, resolved: null, reason: null });
const rejected = (reason: string, tick: number) => ({ state: "rejected" as const, resolved: tick, reason });

/** Fastest speed from which a car can still stop behind something `gap` metres ahead. */
function safeSpeed(gap: number, leaderSpeed: number): number {
  if (gap <= 0) return 0;
  const reach = BRAKE * SUBSTEP;
  return Math.min(gap / SUBSTEP, -reach + Math.sqrt(reach ** 2 + leaderSpeed ** 2 + 2 * BRAKE * gap));
}

function track(fromLane: string, toLane: string, inbound: number[][], outbound: number[][]): Track {
  const a = inbound.at(-1)!;
  const d = outbound[0];
  const pull = 0.55 * Math.hypot(d[0] - a[0], d[1] - a[1]);
  const [u, w] = [direction(inbound.at(-2)!, a), direction(d, outbound[1])];
  const b = [a[0] + u[0] * pull, a[1] + u[1] * pull];
  const c = [d[0] - w[0] * pull, d[1] - w[1] * pull];
  const curve = Array.from({ length: 15 }, (_, i) => {
    const t = (i + 1) / 16;
    const weights = [(1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t ** 2 * (1 - t), t ** 3];
    return [0, 1].map(axis => [a, b, c, d].reduce((sum, p, k) => sum + weights[k] * p[axis], 0));
  });
  const points = [...inbound, ...curve, ...outbound];
  const at = [0];
  for (let i = 1; i < points.length; i++) {
    at.push(at[i - 1] + Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]));
  }
  return { fromLane, toLane, points, at, stop: at[inbound.length - 1], exit: at[points.length - outbound.length], end: at.at(-1)! };
}

function direction(from: number[], to: number[]): number[] {
  const length = Math.hypot(to[0] - from[0], to[1] - from[1]);
  return [(to[0] - from[0]) / length, (to[1] - from[1]) / length];
}

function locate({ points, at }: Track, s: number): { x: number; y: number; heading: number } {
  const i = Math.max(1, at.findIndex(d => d > s));
  const [a, b] = [points[i - 1], points[i]];
  const t = (s - at[i - 1]) / (at[i] - at[i - 1]);
  const [east, north] = direction(a, b);
  return {
    x: a[0] + t * (b[0] - a[0]), y: a[1] + t * (b[1] - a[1]),
    heading: (Math.atan2(east, north) * 180 / Math.PI + 360) % 360,
  };
}

/** §9 demand shape with a local generator, so counts differ from the Python benchmark files. */
function schedule({ scenario, seed, horizon }: Spec): Departure[] {
  const random = generator(seed);
  const all: Departure[] = [];
  for (let second = 0; second < horizon; second++) {
    ROADS.forEach((road, arm) => {
      const [drawn, turn] = [random(), random()];
      if (drawn < DEMAND[scenario][arm]) {
        all.push({ id: `car_${second}_${road}`, kind: "normal", link: arm * 3 + (turn < 0.2 ? 0 : turn < 0.8 ? 1 : 2), second });
      }
    });
    // em1 is the benchmark ambulance. The rest arrive unrequested, for trying the event form.
    if (scenario === "ambulance" && second >= 45 && (second - 45) % 75 === 0) {
      const n = (second - 45) / 75;
      all.push({ id: `em${n + 1}`, kind: "ambulance", link: ((n + 1) % 4) * 3 + 1, second });
    }
  }
  return all;
}

function generator(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32;
  };
}

