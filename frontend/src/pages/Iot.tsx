import type { Frame } from "../../shared/types";
import type { LiveState } from "../data/live";
import { clock, HEALTH } from "../app/describe";
import { Panel, StatusMark, Table } from "../app/ui";

const COUNTS: [keyof LiveState["counts"], string][] = [
  ["gap", "Missed updates recovered"], ["duplicate", "Repeated updates ignored"],
  ["reconnect", "Reconnection attempts"], ["invalid", "Invalid messages refused"],
  ["foreign", "Messages from other runs refused"],
];

export function Iot({ frame, counts }: { frame: Frame; counts: LiveState["counts"] }) {
  return (
    <div className="stack">
      <Panel title="Junction telemetry">
        <Table label="Junction telemetry" head={["Junction", "Control inputs", "Lane sensors", "Reading taken at"]}>
          {frame.statuses.map((status, i) => (
            <tr key={status.junction_id}>
              <th scope="row">{status.junction_id}</th>
              <td><StatusMark {...HEALTH[status.health]} /></td>
              <td>{frame.observations[i].samples.length}</td>
              <td>{clock(frame.time_s)}</td>
            </tr>
          ))}
        </Table>
      </Panel>
      <Panel title="This browser's connection">
        <dl className="figures">
          {COUNTS.map(([key, name]) => <div key={key}><dt>{name}</dt><dd>{counts[key]}</dd></div>)}
        </dl>
      </Panel>
    </div>
  );
}
