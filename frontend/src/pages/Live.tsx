import type { ReactNode } from "react";
import type { Frame, Map as NetworkMap, Sample } from "../../shared/types";
import { clock, ROAD } from "../app/describe";
import { greens, type Moment } from "../app/history";
import { Panel, Table } from "../app/ui";
import { MapView } from "../map/MapView";
import { Decisions, SignalPanel } from "./Signals";

interface Props { map: NetworkMap; frame: Frame; previous: Frame | null; history: Moment[]; outdated: boolean; form?: ReactNode }

export function Live({ map, frame, previous, history, outdated, form }: Props) {
  const samples = frame.observations.flatMap(o => o.samples);
  const junctions = frame.statuses.map(({ junction_id, plan }) => ({ id: junction_id, plan, greens: greens(history, junction_id) }));
  const figures: [string, string | number][] = [
    ["Vehicles on the map", frame.vehicles.length],
    ["Queued", sum(samples, "queue")],
    ["Longest current wait", clock(longest(samples))],
    ["Completed trips", frame.outcomes.filter(o => o.arrived !== null).length],
  ];
  return (
    <div className="live">
      <div className="map-area"><MapView map={map} frame={frame} previous={previous} outdated={outdated} /></div>
      <div className="side">
        {junctions.map(j => (
          <SignalPanel key={j.id} plan={j.plan} time={frame.time_s} green={j.greens.find(g => g.start === j.plan.since)} />
        ))}
        <Panel title="Right now">
          <dl className="figures">
            {figures.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
          </dl>
        </Panel>
        {form}
      </div>
      <div className="stack wraps">
        {junctions.map(j => <Decisions key={j.id} junctionId={j.id} greens={j.greens} time={frame.time_s} />)}
      </div>
      <div className="side">
        {frame.observations.map(o => (
          <Panel key={o.junction_id} title={`Approaches at ${o.junction_id}`}>
            <Table label="Traffic by approach" head={["Approach", "Vehicles", "Queued", "Longest wait"]}>
              {(["N", "E", "S", "W"] as const).map(road => {
                const lanes = o.samples.filter(s => s.lane_id.startsWith(`${o.junction_id}.${road}.`));
                return (
                  <tr key={road}>
                    <th scope="row">{ROAD[road]}</th><td>{sum(lanes, "count")}</td>
                    <td>{sum(lanes, "queue")}</td><td>{clock(longest(lanes))}</td>
                  </tr>
                );
              })}
            </Table>
          </Panel>
        ))}
      </div>
    </div>
  );
}

const sum = (samples: Sample[], key: "queue" | "count") => samples.reduce((total, s) => total + s[key], 0);
const longest = (samples: Sample[]) => Math.floor(Math.max(0, ...samples.map(s => s.wait_s)));
