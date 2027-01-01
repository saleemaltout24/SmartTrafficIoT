import { useMemo, useState, type ComponentType } from "react";
import type { AnalyticsProps } from "../../shared/analytics";
import type { RunInfo } from "../../shared/types";
import { comparable, useComparison } from "../app/comparisons";
import { clock, SCENARIO } from "../app/describe";
import { Empty, Panel } from "../app/ui";
import type { ApiClient } from "../data/api";

/** `View` is WP-05's component. This page only chooses the runs and fetches the comparison. */
interface Props { api: ApiClient; runs: RunInfo[]; mock: boolean; View: ComponentType<AnalyticsProps> | null }

export function Analytics({ api, runs, mock, View }: Props) {
  const groups = useMemo(() => comparable(runs), [runs]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [left, setLeft] = useState<number[]>([]);
  const group = groups.find(g => g.key === chosen) ?? groups[0];
  const trios = View && group ? group.trios.filter(t => !left.includes(t.seed)) : [];
  const { comparison, loading, error, retry } = useComparison(api, trios.flatMap(t => t.runIds));

  if (!View) {
    return <Empty title="Analytics is not connected yet">
      <p>Policy comparisons appear here once the WP-05 component is merged.</p>
    </Empty>;
  }
  if (!group) {
    return <Empty title="No runs to compare yet">
      <p>{mock ? "Mock data has no finished comparison runs. Use the traffic server to see this page."
        : "Finish a run with each of the three policies, using the same scenario and seed."}</p>
    </Empty>;
  }
  return (
    <div className="stack">
      <Panel title="Runs to compare">
        <div className="compare">
          <label>Scenario
            <select value={group.key} onChange={e => { setChosen(e.target.value); setLeft([]); }}>
              {groups.map(g => (
                <option key={g.key} value={g.key}>{SCENARIO[g.scenario]}, {clock(g.horizon)} long, version {g.revision.slice(0, 8)}</option>
              ))}
            </select>
          </label>
          <fieldset className="choices">
            <legend>Seeds</legend>
            {group.trios.map(({ seed }) => (
              <label key={seed}>
                <input type="checkbox" checked={!left.includes(seed)}
                  onChange={e => setLeft(e.target.checked ? left.filter(s => s !== seed) : [...left, seed])} />{seed}
              </label>
            ))}
          </fieldset>
          {error && <button onClick={retry}>Try again</button>}
        </div>
      </Panel>
      <View comparison={comparison} loading={loading} error={error} />
    </div>
  );
}
