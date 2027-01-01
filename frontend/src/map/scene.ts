// What to draw for a frame, decided without drawing it.
import type { Frame, Junction, Kind, Map as NetworkMap, Sample } from "../../shared/types";
import { distanceTo, type Point } from "./geometry";

export const CAR = { length: 5, width: 2 };
export const AMBULANCE = { length: 6.5, width: 2.4 };
const QUEUE_SPACE_M = 7.5;

export interface Drawn { id: string; kind: Kind; x: number; y: number; heading: number; alpha: number }

/** `t` runs 0 to 1 between two adjacent frames. Vehicles seen in only one of them never move. */
export function interpolate(previous: Frame | null, frame: Frame, t: number): Drawn[] {
  const before = new Map(previous?.vehicles.map(v => [v.id, v]));
  return frame.vehicles.map(({ id, kind, x, y, heading_deg }) => {
    const old = before.get(id);
    if (!old) return { id, kind, x, y, heading: heading_deg, alpha: previous ? t : 1 };
    const turn = ((heading_deg - old.heading_deg + 540) % 360) - 180;
    return {
      id, kind, x: old.x + (x - old.x) * t, y: old.y + (y - old.y) * t,
      heading: (old.heading_deg + turn * t + 360) % 360, alpha: 1,
    };
  });
}

export type Congestion = 0 | 1 | 2 | 3;
export const CONGESTION = ["Flowing", "Light queue", "Building queue", "Heavy queue"];

/** Share of the lane taken by stopped vehicles. A display scale, not a contract value. */
export function congestion(sample: Sample, laneLength: number): Congestion {
  const share = (sample.queue * QUEUE_SPACE_M) / laneLength;
  return share === 0 ? 0 : share < 0.25 ? 1 : share < 0.55 ? 2 : 3;
}

/** Lamp in front of an inbound lane, from confirmed signals only. */
export function lampOf(frame: Frame, junction: Junction, laneId: string): "r" | "y" | "G" | null {
  const link = junction.links.find(l => l.from_lane === laneId);
  const plan = frame.statuses.find(s => s.junction_id === junction.id)?.plan;
  return link && plan ? plan.signals[link.index] as "r" | "y" | "G" : null;
}

export const closedLanes = (frame: Frame): Set<string> =>
  new Set(frame.events.filter(e => e.kind === "blockage" && e.state === "active").map(e => e.lane_id));

/** Ambulances that currently hold an active priority request. */
export const priorityVehicles = (frame: Frame): Set<string> =>
  new Set(frame.events.flatMap(e => (e.kind === "ambulance" && e.state === "active" && e.vehicle_id ? [e.vehicle_id] : [])));

export type Target = { type: "vehicle" | "lane"; id: string };

/** Vehicles win over the lane beneath them. `reach` is the pointer tolerance in metres. */
export function pick(at: Point, vehicles: Drawn[], map: NetworkMap, reach: number): Target | null {
  let best: Target | null = null;
  let nearest = Math.max(CAR.length / 2, reach);
  for (const v of vehicles) {
    const heading = (v.heading * Math.PI) / 180;
    const half = (v.kind === "ambulance" ? AMBULANCE : CAR).length / 2; // x, y is the front bumper.
    const distance = Math.hypot(at[0] - v.x + Math.sin(heading) * half, at[1] - v.y + Math.cos(heading) * half);
    if (distance < nearest) [best, nearest] = [{ type: "vehicle", id: v.id }, distance];
  }
  if (best) return best;
  const lane = map.junctions.flatMap(j => j.lanes).find(l => distanceTo(at, l.shape) <= l.width_m / 2);
  return lane ? { type: "lane", id: lane.id } : null;
}
