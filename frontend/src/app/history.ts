// The last two minutes of a run, kept so pages can explain decisions and recent health.
import { useEffect, useRef, useState } from "react";
import type { Event, Frame, Plan, Road, Sample } from "../../shared/types";
import type { ApiClient } from "../data/api";
import type { LiveState } from "../data/live";
import { fitsMap } from "../data/validate";

export const WINDOW = 120;
const PAGE = 60; // The most one history request may return (§8).
const RETRY_TICKS = 5;

/** What the pages need from a frame. Vehicles and outcomes would only take memory. */
export type Moment = Pick<Frame, "tick" | "statuses" | "observations" | "events">;

/** Merge frames by tick and keep the window that ends at `last`. */
export function merge(known: Moment[], frames: Moment[], last: number): Moment[] {
  const byTick = new Map(known.map(m => [m.tick, m]));
  for (const { tick, statuses, observations, events } of frames) byTick.set(tick, { tick, statuses, observations, events });
  return [...byTick.values()].filter(m => m.tick > last - WINDOW && m.tick <= last).sort((a, b) => a.tick - b.tick);
}

/** Oldest tick of the window that is not known yet, or null when it is complete. */
export function firstMissing(known: Moment[], last: number): number | null {
  const start = Math.max(0, last - WINDOW + 1);
  const i = known.findIndex((m, k) => m.tick !== start + k);
  const missing = i >= 0 ? start + i : start + known.length;
  return missing <= last ? missing : null;
}

export function useHistory(api: ApiClient, { runId, map, frame }: LiveState): Moment[] {
  const [log, setLog] = useState<{ runId: string | null; moments: Moment[] }>({ runId: null, moments: [] });
  const busy = useRef(false);
  const retryAt = useRef({ runId, tick: 0 });
  const last = frame?.tick ?? null;
  const moments = log.runId === runId ? log.moments : [];

  useEffect(() => {
    if (frame) setLog(old => ({ runId, moments: merge(old.runId === runId ? old.moments : [], [frame], frame.tick) }));
  }, [runId, frame]);

  useEffect(() => {
    // Until the newest frame is merged, the log always looks incomplete.
    if (runId === null || last === null || !map || busy.current || moments.at(-1)?.tick !== last) return;
    const missing = firstMissing(moments, last);
    if (missing === null || (retryAt.current.runId === runId && last < retryAt.current.tick)) return;
    busy.current = true;
    const pause = () => { retryAt.current = { runId, tick: last + RETRY_TICKS }; };
    api.history(runId, missing, PAGE).then(frames => {
      const found = frames.filter(f => fitsMap(f, map));
      if (!found.some(f => f.tick === missing)) pause();
      setLog(old => (old.runId === runId ? { runId, moments: merge(old.moments, found, old.moments.at(-1)!.tick) } : old));
    }, pause).finally(() => { busy.current = false; });
  }, [api, runId, map, last, moments]);

  return moments;
}

export interface Green {
  road: Road;
  start: number;
  /** Null while it is still green. */
  end: number | null;
  /** Seconds added beyond the time first granted. */
  extended: number;
  cause: Plan["cause"] | null;
  /** Readings the decision was based on, one tick before the start. */
  queued: number | null;
  longestWait: number | null;
  ambulance: boolean;
}

/** Green phases that start inside the log, oldest first. */
export function greens(history: Moment[], junctionId: string): Green[] {
  const found: Green[] = [];
  let open: { green: Green; epoch: number } | null = null;
  history.forEach((moment, i) => {
    const plan = moment.statuses.find(s => s.junction_id === junctionId)?.plan;
    if (!plan) return;
    if (open && plan.epoch === open.epoch) {
      if (plan.ack_id) open.green.extended++;
      return;
    }
    if (open) {
      if (plan.epoch === open.epoch + 1) Object.assign(open.green, { end: plan.since, cause: plan.cause });
      else found.pop(); // The end fell into a hole that has not been filled yet.
      open = null;
    }
    if (plan.state !== "green" || plan.since !== moment.tick) return;
    const road = plan.phase!.slice(-1) as Road;
    const arm = `${junctionId}.${road}.`;
    const before = history[i - 1]?.tick === moment.tick - 1 ? samplesOf(history[i - 1], arm) : null;
    const green: Green = {
      road, start: plan.since, end: null, extended: 0, cause: null,
      queued: before && before.reduce((sum, s) => sum + s.queue, 0),
      longestWait: before && Math.floor(Math.max(0, ...before.map(s => s.wait_s))),
      ambulance: moment.events.some(e => e.kind === "ambulance" && e.state === "active" && e.lane_id.startsWith(arm)),
    };
    open = { green, epoch: plan.epoch };
    found.push(green);
  });
  return found;
}

const samplesOf = (moment: Moment, prefix: string): Sample[] =>
  moment.observations.flatMap(o => o.samples).filter(s => s.lane_id.startsWith(prefix));

export type Readiness = "ready" | "closed" | "exit_closed" | "exit_full";
export const MIN_EXIT_M = 8;

/** Whether the next green may release this inbound lane (§5). */
export function readiness(sample: Sample, exitLane: string, events: Event[]): Readiness {
  const closed = (lane: string) => events.some(e => e.kind === "blockage" && e.state === "active" && e.lane_id === lane);
  if (closed(sample.lane_id)) return "closed";
  if (closed(exitLane)) return "exit_closed";
  return sample.exit_free_m < MIN_EXIT_M ? "exit_full" : "ready";
}
