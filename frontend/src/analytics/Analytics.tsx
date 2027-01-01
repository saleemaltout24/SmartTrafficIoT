import type { Comparison, Metrics, Policy } from "../../shared/types";
import "./Analytics.css";

const POLICIES: readonly Policy[] = ["fixed", "adaptive_v1", "adaptive_v2"];
const POLICY_LABEL: Record<Policy, string> = {
  fixed: "Fixed",
  adaptive_v1: "Adaptive V1",
  adaptive_v2: "Adaptive V2",
};
const SCENARIO_LABEL: Record<Comparison["scenario"], string> = {
  low: "Low demand",
  balanced: "Balanced demand",
  uneven: "Uneven demand",
  ambulance: "Ambulance priority",
  blockage: "Lane blockage",
};

type MetricKey = Exclude<keyof Metrics, "run_id" | "seed" | "policy" | "road_wait_s">;
type Metric = { key: MetricKey; label: string; unit: string; direction?: "lower" | "higher" };
const METRICS: readonly Metric[] = [
  { key: "scheduled", label: "Scheduled", unit: "veh" },
  { key: "inserted", label: "Inserted", unit: "veh" },
  { key: "passed", label: "Passed stop line", unit: "veh", direction: "higher" },
  { key: "arrived", label: "Arrived", unit: "veh", direction: "higher" },
  { key: "unfinished", label: "Unfinished", unit: "veh", direction: "lower" },
  { key: "pending", label: "Pending insertion", unit: "veh", direction: "lower" },
  { key: "throughput_per_min", label: "Throughput", unit: "veh/min", direction: "higher" },
  { key: "mean_travel_s", label: "Mean travel (completed)", unit: "s", direction: "lower" },
  { key: "mean_wait_s", label: "Mean wait (completed)", unit: "s", direction: "lower" },
  { key: "unfinished_wait_s", label: "Unfinished total wait", unit: "s", direction: "lower" },
  { key: "mean_queue", label: "Mean queue", unit: "veh", direction: "lower" },
  { key: "max_queue", label: "Peak queue", unit: "veh", direction: "lower" },
  { key: "fairness_gap_s", label: "Road fairness gap", unit: "s", direction: "lower" },
  { key: "wasted_green_s", label: "Wasted green", unit: "s", direction: "lower" },
  { key: "ambulance_delay_s", label: "Ambulance delay", unit: "s", direction: "lower" },
  { key: "normal_wait_s", label: "Ordinary traffic mean wait", unit: "s", direction: "lower" },
  { key: "recovery_s", label: "Recovery time", unit: "s", direction: "lower" },
];
const PRIMARY = ["throughput_per_min", "mean_wait_s", "unfinished", "mean_queue"] as const;
const DELTA = ["throughput_per_min", "mean_wait_s", "unfinished", "mean_queue", "fairness_gap_s", "ambulance_delay_s", "recovery_s", "normal_wait_s", "wasted_green_s"] as const;
const getMetric = (key: MetricKey): Metric => METRICS.find(m => m.key === key)!;
const format = (value: number | null): string => value === null ? "—" : Number.isInteger(value) ? String(value) : value.toFixed(2);

function average(values: Array<number | null>): { value: number | null; count: number } {
  const observed = values.filter((value): value is number => value !== null);
  return {
    value: observed.length ? observed.reduce((sum, value) => sum + value, 0) / observed.length : null,
    count: observed.length,
  };
}

function pairedDelta(comparison: Comparison, baseline: Policy, key: MetricKey) {
  const values = comparison.seeds.map(seed => {
    const fixed = comparison.rows.find(r => r.seed === seed && r.policy === baseline)?.[key];
    const v2 = comparison.rows.find(r => r.seed === seed && r.policy === "adaptive_v2")?.[key];
    // Never treat a missing or inapplicable measurement as zero.
    return fixed == null || v2 == null ? null : v2 - fixed;
  });
  return average(values);
}

function DeltaCell({ comparison, baseline, metric }: { comparison: Comparison; baseline: Policy; metric: Metric }) {
  const { value, count } = pairedDelta(comparison, baseline, metric.key);
  const change = value === null ? null : Math.abs(value) < 1e-9 ? 0 : value;
  const favorable = change === null || change === 0 ? null : metric.direction === "higher" ? change > 0 : change < 0;
  const label = change === null ? "Not applicable" : change === 0 ? "No change" : favorable ? "Better" : "Worse";
  return <td>
    <span className={`wp05-delta wp05-${favorable === null ? "neutral" : favorable ? "better" : "worse"}`}>
      {change === null ? "—" : `${change > 0 ? "+" : ""}${format(change)} ${metric.unit}`} · {label}
    </span>
    <small>{count}/{comparison.seeds.length} paired seeds</small>
  </td>;
}

/** Named export consumed by WP-04. This component is props-only, never fetches. */
export function Analytics({ comparison, loading, error }: { comparison: Comparison | null; loading: boolean; error: string | null }) {
  if (loading) return <section className="wp05-analytics" aria-busy="true"><h2>Performance analytics</h2><p role="status">Loading paired comparisons…</p></section>;
  if (error) return <section className="wp05-analytics"><h2>Performance analytics</h2><p role="alert" className="wp05-error">{error}</p></section>;
  if (!comparison || !comparison.rows.length) return <section className="wp05-analytics"><h2>Performance analytics</h2><p role="status">No comparison available. Select a complete trio of finished runs.</p></section>;

  return <section className="wp05-analytics" aria-label="SmartTrafficIoT performance analytics">
    <header className="wp05-header">
      <div><span className="wp05-kicker">COM469 · WP-05</span><h2>Performance analytics</h2><p>Paired comparison of fixed, V1-derived adaptive and V2 control.</p></div>
      <div className="wp05-badge"><strong>{SCENARIO_LABEL[comparison.scenario]}</strong><span>{comparison.seeds.length} paired seed{comparison.seeds.length === 1 ? "" : "s"} · {comparison.rows.length} runs</span><span>Seeds: {comparison.seeds.join(", ")}</span></div>
    </header>
    <div className="wp05-cards">
      {PRIMARY.map(key => {
        const metric = getMetric(key);
        const groups = POLICIES.map(policy => ({ policy, ...average(comparison.rows.filter(row => row.policy === policy).map(row => row[key])) }));
        const max = Math.max(0, ...groups.map(group => group.value ?? 0));
        return <article className="wp05-card" key={key}>
          <h3>{metric.label} <small>({metric.unit})</small></h3><p>{metric.direction === "higher" ? "Higher is better" : "Lower is better"} · seed means</p>
          {groups.map(group => <div key={group.policy} className="wp05-bar-row">
            <div><span>{POLICY_LABEL[group.policy]}</span><strong>{format(group.value)}</strong></div>
            <div className="wp05-bar-track" aria-hidden="true"><div className={`wp05-bar wp05-bar-${group.policy}`} style={{ width: `${group.value === null || max === 0 ? 0 : 100 * group.value / max}%` }} /></div>
            <small>{group.count}/{comparison.seeds.length} seeds</small>
          </div>)}
        </article>;
      })}
    </div>
    <div className="wp05-section">
      <h3>Paired differences: V2 minus baseline</h3>
      <p>Only seeds with both measurements contribute. Negative differences can be favorable for waiting and queues; no overall winner is assumed.</p>
      <div className="wp05-scroll"><table><caption>Mean per-seed deltas</caption><thead><tr><th scope="col">Metric</th><th scope="col">vs Fixed</th><th scope="col">vs Adaptive V1</th></tr></thead><tbody>
        {DELTA.map(key => <tr key={key}><th scope="row">{getMetric(key).label}</th><DeltaCell comparison={comparison} baseline="fixed" metric={getMetric(key)} /><DeltaCell comparison={comparison} baseline="adaptive_v1" metric={getMetric(key)} /></tr>)}
      </tbody></table></div>
    </div>
    <div className="wp05-section">
      <h3>Per-seed detail</h3>
      <p>Actual insertion differences, unfinished demand and disruption metrics remain visible instead of being hidden by averages.</p>
      <div className="wp05-scroll" tabIndex={0} aria-label="Scrollable per-seed metrics"><table><caption>All approved run metrics (— means not applicable, not zero)</caption>
        <thead><tr><th scope="col">Seed</th><th scope="col">Policy / run</th>{METRICS.map(metric => <th scope="col" key={metric.key}>{metric.label} ({metric.unit})</th>)}{(["N", "E", "S", "W"] as const).map(road => <th scope="col" key={road}>{road} mean wait (s)</th>)}</tr></thead>
        <tbody>{comparison.rows.map(row => <tr key={row.run_id}><td>{row.seed}</td><th scope="row"><strong>{POLICY_LABEL[row.policy]}</strong><small title={row.run_id}>{row.run_id.slice(0, 8)}…{row.run_id.slice(-4)}</small></th>{METRICS.map(metric => <td key={metric.key}>{format(row[metric.key])}</td>)}{(["N", "E", "S", "W"] as const).map(road => <td key={road}>{format(row.road_wait_s[road])}</td>)}</tr>)}</tbody>
      </table></div>
    </div>
    <footer className="wp05-note">The mean wait and travel metrics include completed trips only. Unfinished wait includes accrued stopped time and pending insertion age. Null ambulance delay or recovery indicates no applicable outcome; consult the benchmark report for non-service and excluded runs.</footer>
  </section>;
}
