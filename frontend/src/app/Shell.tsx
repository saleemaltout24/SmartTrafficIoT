import type { ReactNode } from "react";
import type { RunInfo } from "../../shared/types";
import type { LiveState } from "../data/live";
import { clock, connectionLabel, notice, POLICY, runName, worstHealth } from "./describe";
import { formatRoute, PAGES, type Page, type Route } from "./route";
import { StatusMark } from "./ui";

const TITLES: Record<Page, string> = { live: "Live", iot: "IoT", events: "Events", analytics: "Analytics" };

interface Props {
  route: Route;
  runs: RunInfo[];
  state: LiveState;
  mock: boolean;
  onRun: (runId: string) => void;
  children: ReactNode;
}

export function Shell({ route, runs, state, mock, onRun, children }: Props) {
  const warning = notice(state);
  return (
    <div className="shell">
      <header className="top">
        <a className="brand" href={formatRoute({ page: "live", runId: route.runId })}>SmartTraffic<b>IoT</b></a>
        <nav aria-label="Pages">
          {PAGES.map(page => (
            <a key={page} href={formatRoute({ page, runId: route.runId })}
              aria-current={page === route.page ? "page" : undefined}>{TITLES[page]}</a>
          ))}
        </nav>
        {runs.length > 0 && (
          <label className="run-select"><span>Run</span>
            <select value={state.runId ?? ""} onChange={e => onRun(e.target.value)}>
              {!runs.some(r => r.spec.run_id === state.runId) && <option value={state.runId ?? ""}>Choose a run</option>}
              {runs.map(r => <option key={r.spec.run_id} value={r.spec.run_id}>{runName(r)}</option>)}
            </select>
          </label>
        )}
      </header>
      <StatusBar state={state} mock={mock} />
      <div role="status">{warning && <p className={`notice notice-${warning.tone}`}><StatusMark {...warning} /></p>}</div>
      <main>{children}</main>
    </div>
  );
}

function StatusBar({ state, mock }: { state: LiveState; mock: boolean }) {
  const { frame, run } = state;
  const health = frame && worstHealth(frame.statuses);
  const active = frame?.events.filter(e => e.state === "active").length ?? 0;
  return (
    <dl className="bar">
      {mock && <div className="mock"><dt>Source</dt><dd>Mock data</dd></div>}
      <div><dt>Connection</dt><dd><StatusMark {...connectionLabel(state)} /></dd></div>
      {run && frame && <div className="progress">
        <dt>Simulated time</dt>
        <dd>
          {clock(frame.time_s)} of {clock(run.spec.horizon)}
          <progress value={frame.time_s} max={run.spec.horizon} aria-label="Run progress" />
          <small>tick {frame.tick}</small>
        </dd>
      </div>}
      {run && <div><dt>Policy</dt><dd>{POLICY[run.spec.policy]}</dd></div>}
      {health && <div><dt>Control inputs</dt><dd><StatusMark {...health} /></dd></div>}
      {frame && <div><dt>Active events</dt><dd>{active}</dd></div>}
    </dl>
  );
}
