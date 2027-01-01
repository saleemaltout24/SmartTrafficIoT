import type { Plan } from "../../shared/types";
import { CAUSE, clock, phaseText, ROAD } from "../app/describe";
import type { Green } from "../app/history";
import { Empty, Panel, Table } from "../app/ui";

// Limits every policy shares (§5).
const MIN_GREEN = 10;
const MAX_GREEN = 40;
const SHOWN = 8;

export function SignalPanel({ plan, time, green }: { plan: Plan; time: number; green: Green | undefined }) {
  const elapsed = time - plan.since;
  return (
    <Panel title={`Signals at ${plan.junction_id}`}>
      <div className="signal">
        <i className={`lamp lamp-${plan.state}`} aria-hidden="true" />
        <p><strong>{phaseText(plan)}</strong>
          {/* The deadline is when the controller may decide, not a promise of green (§8). */}
          <span>Next decision possible in {Math.max(0, plan.until - time)} s</span></p>
      </div>
      {plan.state === "green" && <>
        <div className="green-time" role="img" aria-label={`Green for ${elapsed} of at most ${MAX_GREEN} seconds`}>
          <i style={{ width: `${Math.min(100, (elapsed / MAX_GREEN) * 100)}%` }} />
          <b style={{ left: `${(MIN_GREEN / MAX_GREEN) * 100}%` }} />
        </div>
        <p className="hint">Green for {elapsed} s. Minimum {MIN_GREEN} s, maximum {MAX_GREEN} s.</p>
      </>}
      <p className="why">{plan.state === "green" && green ? `When chosen: ${situation(green)}.` : `${CAUSE[plan.cause]}.`}</p>
    </Panel>
  );
}

export function Decisions({ junctionId, greens, time }: { junctionId: string; greens: Green[]; time: number }) {
  return (
    <Panel title={`Recent decisions at ${junctionId}`} className="decisions">
      {greens.length === 0 ? <Empty title="No green signal yet" /> : (
        <Table label={`Recent decisions at ${junctionId}`} head={["Started", "Direction", "When chosen", "Green time", "Why it ended"]}>
          {greens.slice(-SHOWN).reverse().map(g => (
            <tr key={g.start}>
              <td>{clock(g.start)}</td>
              <th scope="row">{ROAD[g.road]}</th>
              <td>{situation(g)}</td>
              <td>{(g.end ?? time) - g.start} s{g.extended > 0 && `, extended by ${g.extended} s`}</td>
              <td>{g.cause ? CAUSE[g.cause] : "Still green"}</td>
            </tr>
          ))}
        </Table>
      )}
    </Panel>
  );
}

/** Facts from the readings. The contract does not publish the controller's own scoring. */
function situation({ queued, longestWait, ambulance }: Green): string {
  const facts = queued === null || longestWait === null ? "readings not available"
    : `${queued} queued, longest wait ${clock(longestWait)}`;
  return ambulance ? `ambulance priority, ${facts}` : facts;
}
