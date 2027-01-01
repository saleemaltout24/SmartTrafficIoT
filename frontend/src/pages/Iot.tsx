import type { Frame, Junction, Map as NetworkMap, Status } from "../../shared/types";
import type { LiveState } from "../data/live";
import { clock, HEALTH, ROAD, type Label } from "../app/describe";
import { MIN_EXIT_M, readiness, type Moment, type Readiness } from "../app/history";
import { Panel, StatusMark, Table } from "../app/ui";
import { lampOf } from "../map/scene";

const STRIP = 60;
const COUNTS: [keyof LiveState["counts"], string][] = [
  ["gap", "Missed updates recovered"], ["duplicate", "Repeated updates ignored"],
  ["reconnect", "Reconnection attempts"], ["invalid", "Invalid messages refused"],
  ["foreign", "Messages from other runs refused"],
];
const READY: Record<Readiness, Label> = {
  ready: { text: "Yes", tone: "good" },
  closed: { text: "No, lane closed", tone: "critical" },
  exit_closed: { text: "No, exit lane closed", tone: "critical" },
  exit_full: { text: `No, exit has under ${MIN_EXIT_M} m free`, tone: "warning" },
};
const LAMP = { r: ["red", "Red"], y: ["yellow", "Yellow"], G: ["green", "Green"] } as const;
const TURN: Record<string, string> = { R: "right turn", T: "straight", L: "left turn" };

interface Props { map: NetworkMap; frame: Frame; history: Moment[]; counts: LiveState["counts"] }

export function Iot({ map, frame, history, counts }: Props) {
  return (
    <div className="stack">
      {map.junctions.map(j => <Health key={j.id} id={j.id} history={history} status={frame.statuses.find(s => s.junction_id === j.id)!} />)}
      {map.junctions.map(j => <Lanes key={j.id} junction={j} frame={frame} />)}
      <Panel title="This browser's connection">
        <dl className="figures">
          {COUNTS.map(([key, name]) => <div key={key}><dt>{name}</dt><dd>{counts[key]}</dd></div>)}
        </dl>
      </Panel>
    </div>
  );
}

const EFFECT: Record<Status["health"], string> = {
  ok: "The controller is receiving current readings.",
  warming: "The first readings are on their way.",
  stale: "No new green starts until readings are current again.",
  timeout: "Messages took too long, so this update may lack a decision.",
  offline: "The message broker is unreachable. All signals are held red.",
};

function Health({ id, status, history }: { id: string; status: Status; history: Moment[] }) {
  const recent = history.slice(-STRIP).flatMap(m => {
    const found = m.statuses.find(s => s.junction_id === id);
    return found ? [found] : [];
  });
  const problem = history.flatMap(m => m.statuses)
    .filter(s => s.junction_id === id && !["ok", "warming"].includes(s.health)).at(-1);
  const healthy = recent.filter(s => s.health === "ok").length;
  return (
    <Panel title={`Sensor and control link at ${id}`}>
      <p className="link-state"><StatusMark {...HEALTH[status.health]} /><span>{EFFECT[status.health]}</span></p>
      <div className="strip" role="img" aria-label={`${healthy} of the last ${recent.length} updates were healthy`}>
        {recent.map(s => <i key={s.tick} className={`cell-${HEALTH[s.health].tone}`} title={`${clock(s.tick + 1)}: ${HEALTH[s.health].text}`} />)}
      </div>
      <p className="hint">{healthy} of the last {recent.length} updates were healthy. {problem
        ? `Last problem: ${HEALTH[problem.health].text.toLowerCase()} at ${clock(problem.tick + 1)}.`
        : "No problems in the last two minutes."}</p>
    </Panel>
  );
}

function Lanes({ junction, frame }: { junction: Junction; frame: Frame }) {
  const samples = new Map(frame.observations.flatMap(o => o.samples).map(s => [s.lane_id, s]));
  return (
    <Panel title={`Lane sensors at ${junction.id}`}>
      <Table label={`Lane sensors at ${junction.id}`}
        head={["Approach", "Movement", "Signal", "Vehicles", "Queued", "Average speed", "Longest wait", "Free exit space", "Lane and exit clear"]}>
        {junction.links.map(link => {
          const s = samples.get(link.from_lane)!;
          const [, road, turn] = link.id.split(".");
          const [lamp, name] = LAMP[lampOf(frame, junction, link.from_lane)!];
          return (
            <tr key={link.id} className={link.index % 3 === 0 ? "group" : undefined}>
              <th scope="row">{ROAD[road as keyof typeof ROAD]}</th>
              <td>{TURN[turn]}</td>
              <td><span className="status"><i className={`dot lamp-${lamp}`} aria-hidden="true" />{name}</span></td>
              <td>{s.count}</td>
              <td>{s.queue}</td>
              <td>{s.count ? `${Math.round(s.speed_mps * 3.6)} km/h` : "No vehicles"}</td>
              <td>{clock(Math.floor(s.wait_s))}</td>
              <td>{Math.round(s.exit_free_m)} m</td>
              <td><StatusMark {...READY[readiness(s, link.to_lane, frame.events)]} /></td>
            </tr>
          );
        })}
      </Table>
    </Panel>
  );
}
