import { useEffect, useRef, useState, type PointerEvent } from "react";
import type { Frame, Map as NetworkMap } from "../../shared/types";
import { clock, laneName, phaseText } from "../app/describe";
import { COLORS, QUEUE } from "./colors";
import type { IntersectionMap } from "./renderer";
import { closedLanes, CONGESTION, congestion, lampOf, priorityVehicles, type Congestion, type Target } from "./scene";

interface Props { map: NetworkMap; frame: Frame; previous: Frame | null; outdated: boolean }

export function MapView({ map, frame, previous, outdated }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<IntersectionMap | null>(null);
  const [failed, setFailed] = useState(false);
  const [target, setTarget] = useState<Target | null>(null);
  const [close, setClose] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let created: IntersectionMap | null = null;
    setTarget(null);
    // PixiJS is loaded with the map only, so the other pages open without it.
    import("./renderer").then(m => m.IntersectionMap.create(host.current!, map)).then(made => {
      if (cancelled) return made.destroy();
      created = made;
      setView(made);
    }).catch(() => {
      if (!cancelled) setFailed(true);
    });
    return () => {
      cancelled = true;
      created?.destroy();
      setView(null);
    };
  }, [map]);
  useEffect(() => view?.show(frame, previous), [view, frame, previous]);
  useEffect(() => view?.setZoom(close ? 2 : 1), [view, close]);
  useEffect(() => view?.focus(target), [view, target]);

  const point = (e: PointerEvent) => {
    const box = host.current!.getBoundingClientRect();
    const found = view?.at(e.clientX - box.left, e.clientY - box.top) ?? null;
    setTarget(old => (old?.id === found?.id ? old : found));
  };

  return (
    <section className="map" aria-label="Intersection map">
      <div className={`canvas${outdated ? " outdated" : ""}`} ref={host} role="img" aria-label={summary(frame)}
        onPointerMove={point} onPointerDown={point}
        onPointerLeave={e => { if (e.pointerType === "mouse") setTarget(null); }} />
      {failed && <p className="map-failed">The map cannot be drawn in this browser. The tables still show live data.</p>}
      <div className="map-foot">
        <p className="inspect">{(target && describe(target, frame, map)) ?? "Point at or tap a lane or vehicle for details."}</p>
        <button aria-pressed={close} onClick={() => setClose(!close)}>{close ? "Show whole map" : "Zoom to junction"}</button>
        <Legend />
      </div>
    </section>
  );
}

function summary(frame: Frame): string {
  const queued = frame.observations.flatMap(o => o.samples).reduce((sum, s) => sum + s.queue, 0);
  const signals = frame.statuses.map(s => `${s.junction_id} ${phaseText(s.plan)}`).join(", ");
  return `Intersection map. ${signals}. ${vehicles(frame.vehicles.length)}, ${queued} queued.`;
}

const vehicles = (n: number) => `${n} ${n === 1 ? "vehicle" : "vehicles"}`;
const LAMP = { r: "red", y: "yellow", G: "green" };

/** One line about a lane or vehicle, or null once it has left the map. */
export function describe({ type, id }: Target, frame: Frame, map: NetworkMap): string | null {
  if (type === "vehicle") {
    const v = frame.vehicles.find(found => found.id === id);
    if (!v) return null;
    const name = v.kind === "ambulance" ? `Ambulance ${id}${priorityVehicles(frame).has(id) ? " with priority" : ""}` : `Vehicle ${id}`;
    return `${name}: ${Math.round(v.speed_mps * 3.6)} km/h, waited ${clock(Math.floor(v.wait_s))} in total, `
      + (v.lane_id ? laneName(v.lane_id).toLowerCase() : "crossing the junction");
  }
  const junction = map.junctions.find(j => j.lanes.some(l => l.id === id));
  if (!junction) return null;
  const closed = closedLanes(frame).has(id) ? " (closed)" : "";
  const sample = frame.observations.flatMap(o => o.samples).find(s => s.lane_id === id);
  if (!sample) {
    const count = frame.vehicles.filter(v => v.lane_id === id).length;
    return `${laneName(id)}${closed}: ${vehicles(count)} leaving`;
  }
  const level = CONGESTION[congestion(sample, junction.lanes.find(l => l.id === id)!.length_m)];
  return `${laneName(id)}${closed}: signal ${LAMP[lampOf(frame, junction, id)!]}, ${vehicles(sample.count)}, `
    + `${sample.queue} queued (${level.toLowerCase()}), longest wait ${clock(Math.floor(sample.wait_s))}`;
}

const Legend = () => (
  <ul className="legend" aria-label="Map legend">
    {([1, 2, 3] as Congestion[]).map(level => (
      <li key={level}><i className="swatch" style={{ background: QUEUE[level] }} />{CONGESTION[level]}</li>
    ))}
    <li><i className="swatch ring" style={{ borderColor: COLORS.priority }} />Ambulance</li>
    <li><i className="swatch cross" style={{ color: COLORS.closed }}>×</i>Closed lane</li>
    <li><i className="swatch path" style={{ background: COLORS.G }} />Movement allowed</li>
  </ul>
);
