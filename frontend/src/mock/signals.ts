// Signal timing for mock runs, following CONTRACT.md §5. Stands in for WP-01 and WP-03 during
// browser development only. Nothing here is evidence about the real controller.
import type { Event, Junction, Plan, Policy, Sample } from "../../shared/types";
import { ROADS } from "./map";

const MIN_GREEN = 10;
const MAX_GREEN = 40;
const FIXED_GREEN = 30;
const YELLOW = 3;
const ALL_RED = 2;
const FAULT_HOLD = 3;
const OVERDUE = 60;
const MIN_EXIT_M = 8;

interface Candidate { road: number; links: number[]; rank: number[] }

export class Signals {
  plan: Plan;
  private served = -1;
  private exhausted = -1;

  constructor(private readonly junction: Junction, private readonly policy: Policy) {
    this.plan = {
      junction_id: junction.id, epoch: 0, state: "red", phase: null, since: 0, until: ALL_RED,
      signals: "r".repeat(12), ack_id: null, cause: "startup",
    };
  }

  /** `samples` are the previous tick's readings, or null at startup and while they are stale. */
  advance(tick: number, samples: Sample[] | null, events: Event[], critical = false): Plan {
    this.plan = { ...this.plan, ack_id: null };
    if (critical) {
      // Every critical tick pushes the release back, so two healthy red ticks must follow.
      if (this.plan.state !== "red") this.enter(tick, "red", FAULT_HOLD, "r".repeat(12), "fault");
      return this.plan = { ...this.plan, until: tick + FAULT_HOLD };
    }
    const { plan } = this;
    const closed = new Set(events.filter(e => e.kind === "blockage" && e.state === "active").map(e => e.lane_id));
    const open = this.junction.links.filter(l => !closed.has(l.from_lane) && !closed.has(l.to_lane));
    const readings = new Map(samples?.map(s => [s.lane_id, s]));

    if (plan.state === "yellow") {
      if (tick >= plan.until) this.enter(tick, "red", ALL_RED, "r".repeat(12), "clearance");
    } else if (plan.state === "green") {
      const lit = [...plan.signals].flatMap((s, i) => (s === "G" ? [i] : []));
      const clear = (cause: Plan["cause"]) =>
        this.enter(tick, "yellow", YELLOW, plan.signals.replaceAll("G", "y"), cause);
      // Mid-green this checks closures only. A car that has just entered the exit lane also
      // brings exit_free_m below 8 m, and would otherwise end nearly every mock green at once.
      if (lit.some(i => !open.some(l => l.index === i))) return clear("ineligible");
      const elapsed = tick - plan.since;
      if (!samples && elapsed >= MIN_GREEN) return clear("stale");
      if (this.policy === "adaptive_v2" && elapsed >= MIN_GREEN && samples) {
        const winner = this.winner(this.candidates(open, readings, events));
        const current = winner?.road === this.served && winner.links.some(
          i => lit.includes(i) && readings.get(this.junction.links[i].from_lane)!.count > 0);
        if (!winner || winner.road !== this.served) {
          clear("end");
          this.plan.ack_id = this.ack(tick);
        } else if (tick === plan.until && current && elapsed < MAX_GREEN) {
          this.plan = { ...plan, until: tick + 1, ack_id: this.ack(tick) };
        }
      }
      if (this.plan.state === "green" && tick >= this.plan.until) {
        if (elapsed >= MAX_GREEN) this.exhausted = this.served;
        clear("deadline");
      }
    } else if (tick >= plan.until && samples) {
      const winner = this.winner(this.candidates(open, readings, events));
      if (winner) {
        this.served = winner.road;
        this.exhausted = -1;
        const queue = winner.links.reduce(
          (sum, i) => sum + readings.get(this.junction.links[i].from_lane)!.queue, 0);
        const duration = { fixed: FIXED_GREEN, adaptive_v1: Math.min(MAX_GREEN, 10 + 2 * queue), adaptive_v2: MIN_GREEN };
        const mask = this.junction.links.map(l => (winner.links.includes(l.index) ? "G" : "r")).join("");
        this.enter(tick, "green", duration[this.policy], mask, "start");
        this.plan.ack_id = this.ack(tick);
      }
    }
    return this.plan;
  }

  private ack(tick: number): string {
    return `${this.junction.id}_${tick}`;
  }

  private enter(tick: number, state: Plan["state"], duration: number, signals: string,
                cause: Plan["cause"]): Plan {
    return this.plan = {
      junction_id: this.junction.id, epoch: this.plan.epoch + 1, state,
      phase: state === "red" ? null : `${this.junction.id}.P${ROADS[this.served]}`,
      since: tick, until: tick + duration, signals, ack_id: null, cause,
    };
  }

  /** Feasible phases in cyclic order after the last one served. */
  private candidates(open: Junction["links"], readings: Map<string, Sample>, events: Event[]): Candidate[] {
    return [1, 2, 3, 4].flatMap(step => {
      const road = (this.served + step + 4) % 4;
      const lit = road === this.served && this.plan.state === "green";
      const links = open.filter(l => Math.floor(l.index / 3) === road
        && (lit || readings.get(l.from_lane)!.exit_free_m >= MIN_EXIT_M));
      if (!links.length) return [];
      if (this.policy !== "adaptive_v2") return [{ road, links: links.map(l => l.index), rank: [] }];
      const lanes = links.map(l => readings.get(l.from_lane)!);
      const urgent = events.filter(e => e.kind === "ambulance" && e.state === "active"
        && links.some(l => l.from_lane === e.lane_id)).map(e => e.activated!);
      const count = lanes.reduce((sum, s) => sum + s.count, 0);
      if (!count && !urgent.length) return [];
      const wait = Math.max(...lanes.map(s => s.wait_s));
      const queue = lanes.reduce((sum, s) => sum + s.queue, 0);
      const room = Math.min(...lanes.map(s => s.exit_free_m), 40) / 40;
      return [{
        road, links: links.map(l => l.index),
        rank: [urgent.length ? -Math.min(...urgent) : -Infinity, wait >= OVERDUE ? wait : 0,
          2 * queue + count + wait / 10 + room],
      }];
    });
  }

  private winner(all: Candidate[]): Candidate | null {
    const rested = all.filter(c => c.road !== this.exhausted || (c.rank[0] ?? -Infinity) > -Infinity);
    const pool = rested.length ? rested : all;
    return pool.reduce<Candidate | null>((best, c) => (!best || better(c.rank, best.rank) ? c : best), null);
  }
}

/** Strictly better only, so ties keep cyclic order. */
function better(a: number[], b: number[]): boolean {
  const i = a.findIndex((value, k) => value !== b[k]);
  return i >= 0 && a[i] > b[i];
}
