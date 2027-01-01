// Finds finished runs that can be compared fairly (CONTRACT.md §9) and loads the comparison.
import { useEffect, useState } from "react";
import type { Comparison, Policy, RunInfo } from "../../shared/types";
import { ApiFailure, type ApiClient } from "../data/api";

const POLICIES: Policy[] = ["fixed", "adaptive_v1", "adaptive_v2"];

export interface Trio { seed: number; runIds: string[] }
/** Runs that differ only in seed and policy. `trios` holds one run per policy for each seed. */
export interface Group { key: string; scenario: RunInfo["spec"]["scenario"]; horizon: number; revision: string; trios: Trio[] }

/**
 * Groups in list order, so newest first. A seed counts only with all three policies on identical inputs.
 * The server makes the final check, because some rules (missing ticks, added events) need every frame.
 */
export function comparable(runs: RunInfo[]): Group[] {
  const groups = new Map<string, Group & { seeds: Map<string, RunInfo[]> }>();
  for (const run of runs) {
    const { spec } = run;
    if (run.state !== "finished") continue;
    const key = JSON.stringify([spec.scenario, spec.horizon, run.revision, run.sumo_version, spec.network_id]);
    const group = groups.get(key)
      ?? { key, scenario: spec.scenario, horizon: spec.horizon, revision: run.revision, trios: [], seeds: new Map<string, RunInfo[]>() };
    groups.set(key, group);
    const inputs = JSON.stringify([spec.seed, run.input_hash, spec.demand_id, spec.schedule]);
    const same = group.seeds.get(inputs) ?? [];
    group.seeds.set(inputs, same);
    // The list is newest first, so a repeated run never replaces a newer one.
    if (!same.some(r => r.spec.policy === spec.policy)) same.push(run);
  }
  return [...groups.values()].flatMap(({ seeds, ...group }) => {
    const trios = new Map<number, Trio>();
    for (const same of seeds.values()) {
      const { seed } = same[0].spec;
      if (same.length === POLICIES.length && !trios.has(seed)) {
        trios.set(seed, { seed, runIds: POLICIES.map(p => same.find(r => r.spec.policy === p)!.spec.run_id) });
      }
    }
    return trios.size ? [{ ...group, trios: [...trios.values()].sort((a, b) => a.seed - b.seed) }] : [];
  });
}

export interface Loaded { comparison: Comparison | null; loading: boolean; error: string | null; retry: () => void }

/** `runIds` empty means nothing is selected. */
export function useComparison(api: ApiClient, runIds: string[]): Loaded {
  const [round, setRound] = useState(0);
  const [result, setResult] = useState<{ for: string; comparison: Comparison | null; error: string | null } | null>(null);
  const wanted = `${round} ${runIds.join(" ")}`;
  useEffect(() => {
    if (!runIds.length) return;
    let cancelled = false;
    const done = (comparison: Comparison | null, error: string | null) => {
      if (!cancelled) setResult({ for: wanted, comparison, error });
    };
    api.compare(runIds).then(c => done(c, null), (e: ApiFailure) => done(null, e.code === "incompatible_runs"
      ? `These runs cannot be compared. ${e.message}.` : `${e.message}.`));
    return () => { cancelled = true; };
  }, [api, wanted]);

  const current = result?.for === wanted ? result : null;
  return {
    comparison: current?.comparison ?? null, error: current?.error ?? null,
    loading: runIds.length > 0 && !current, retry: () => setRound(n => n + 1),
  };
}
