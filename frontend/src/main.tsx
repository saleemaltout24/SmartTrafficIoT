// Phase 1 check page: proves the data layer end to end. The app shell replaces it in phase 2.
import { useEffect, useState, useSyncExternalStore } from "react";
import { createRoot } from "react-dom/client";
import type { RunInfo } from "../shared/types";
import { openSource, type Source } from "./data/source";

function DataCheck({ api, live, mock }: Source) {
  const state = useSyncExternalStore(live.subscribe, live.getState);
  const [runs, setRuns] = useState<RunInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const load = () => {
    setError(null);
    api.runs().then(found => {
      setRuns(found);
      if (live.getState().runId === null && found.length) live.select(found[0].spec.run_id);
    }, (reason: Error) => setError(reason.message));
  };
  useEffect(() => {
    load();
    return () => live.stop();
  }, []);

  const { frame, run } = state;
  const samples = frame?.observations.flatMap(o => o.samples) ?? [];
  const rows: [string, string | number][] = [
    ["Connection", state.stale ? "live, but no new data" : state.connection],
    ["Problem", state.error ?? "none"],
    ["Run", run ? `${run.spec.scenario}, ${run.spec.policy}, ${run.state}` : "none"],
    ["Tick", frame ? `${frame.tick} of ${run?.spec.horizon}` : "waiting"],
    ["Signals", frame?.statuses.map(s => `${s.junction_id} ${s.plan.state} ${s.plan.phase ?? ""} ${s.plan.signals}`).join() ?? "waiting"],
    ["Vehicles on the map", frame?.vehicles.length ?? 0],
    ["Queued vehicles", samples.reduce((sum, s) => sum + s.queue, 0)],
    ["Events", frame?.events.map(e => `${e.event_id} ${e.state}`).join(", ") || "none"],
    ["Handled messages", Object.entries(state.counts).map(([k, n]) => `${k} ${n}`).join(", ")],
  ];
  return (
    <main>
      <h1>SmartTrafficIoT V2 data check</h1>
      <p>{mock ? "Mock data generated in this browser. Not simulation results." : "Data source: the local server at 127.0.0.1:8000."}</p>
      {error && <p role="alert">{error} <button onClick={load}>Try again</button></p>}
      <label>Run{" "}
        <select value={state.runId ?? ""} onChange={e => live.select(e.target.value)}>
          {runs.map(r => <option key={r.spec.run_id} value={r.spec.run_id}>{r.spec.scenario}, {r.state}, {r.started_at}</option>)}
        </select>
      </label>
      <table><tbody>{rows.map(([name, value]) => <tr key={name}><th align="left">{name}</th><td>{value}</td></tr>)}</tbody></table>
    </main>
  );
}

const root = createRoot(document.getElementById("root")!);
void openSource().then(source => root.render(<DataCheck {...source} />));
