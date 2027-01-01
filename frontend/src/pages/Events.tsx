import type { Event } from "../../shared/types";
import { clock, EVENT_KIND, EVENT_STATE, laneName, reasonText } from "../app/describe";
import { Empty, Panel, StatusMark, Table } from "../app/ui";

export function Events({ events }: { events: Event[] }) {
  if (!events.length) {
    return <Empty title="No events in this run"><p>Ambulances and lane closures are listed here once they are requested.</p></Empty>;
  }
  const newest = [...events].sort((a, b) => b.at - a.at || (a.event_id < b.event_id ? -1 : 1));
  return (
    <Panel title="Events">
      <Table label="Events" head={["Event", "Type", "State", "Lane", "Window", "Details"]}>
        {newest.map(e => (
          <tr key={e.event_id}>
            <th scope="row">{e.event_id}</th>
            <td>{EVENT_KIND[e.kind]}{e.vehicle_id && ` (${e.vehicle_id})`}</td>
            <td><StatusMark {...EVENT_STATE[e.state]} /></td>
            <td>{laneName(e.lane_id)}</td>
            <td>{clock(e.at)} to {clock(e.end)}</td>
            <td>{details(e)}</td>
          </tr>
        ))}
      </Table>
    </Panel>
  );
}

function details(e: Event): string {
  if (e.reason) return reasonText(e.reason);
  if (e.resolved !== null) return `Ended at ${clock(e.resolved)}`;
  return e.activated !== null ? `Started at ${clock(e.activated)}` : "";
}
