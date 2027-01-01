import type { ReactNode } from "react";
import type { Event } from "../../shared/types";
import { clock, eventKind, EVENT_STATE, laneName, reasonText } from "../app/describe";
import { Empty, Panel, StatusMark, Table } from "../app/ui";

export const Events = ({ events, form }: { events: Event[]; form?: ReactNode }) => (
  <div className="with-side">
    {events.length ? <div className="wraps"><EventTable events={events} /></div> : (
      <Empty title="No events in this run"><p>Ambulances, accidents and lane closures are listed here once they are requested.</p></Empty>
    )}
    <div className="side">{form}</div>
  </div>
);

function EventTable({ events }: { events: Event[] }) {
  const newest = [...events].sort((a, b) => b.at - a.at || (a.event_id < b.event_id ? -1 : 1));
  return (
    <Panel title="Events">
      <Table label="Events" head={["Event", "State", "Lane", "Window", "Details"]}>
        {newest.map(e => (
          <tr key={e.event_id}>
            <th scope="row">{eventKind(e)}{e.vehicle_id && ` (${e.vehicle_id})`}<div className="hint">{e.event_id}</div></th>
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
