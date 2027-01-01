import type { Frame, Map as NetworkMap, Plan, Sample } from "../../shared/types";
import { clock, phaseText, ROAD } from "../app/describe";
import { Panel, Table } from "../app/ui";
import { MapView } from "../map/MapView";

interface Props { map: NetworkMap; frame: Frame; previous: Frame | null; outdated: boolean }

export function Live({ map, frame, previous, outdated }: Props) {
  const samples = frame.observations.flatMap(o => o.samples);
  const figures: [string, string | number][] = [
    ["Vehicles on the map", frame.vehicles.length],
    ["Queued", sum(samples, "queue")],
    ["Longest current wait", clock(longest(samples))],
    ["Completed trips", frame.outcomes.filter(o => o.arrived !== null).length],
  ];
  return (
    <div className="live">
      <MapView map={map} frame={frame} previous={previous} outdated={outdated} />
      <div className="side">
        {frame.statuses.map(({ junction_id, plan }) => (
          <Panel key={junction_id} title={`Signals at ${junction_id}`}>
            <Signal plan={plan} time={frame.time_s} />
          </Panel>
        ))}
        <Panel title="Right now">
          <dl className="figures">
            {figures.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
          </dl>
        </Panel>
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

function Signal({ plan, time }: { plan: Plan; time: number }) {
  return (
    <div className="signal">
      <i className={`lamp lamp-${plan.state}`} aria-hidden="true" />
      <p><strong>{phaseText(plan)}</strong>
        {/* The deadline is when the controller may decide, not a promise of green (§8). */}
        <span>Next decision possible in {Math.max(0, plan.until - time)} s</span></p>
    </div>
  );
}

const sum = (samples: Sample[], key: "queue" | "count") => samples.reduce((total, s) => total + s[key], 0);
const longest = (samples: Sample[]) => Math.floor(Math.max(0, ...samples.map(s => s.wait_s)));
