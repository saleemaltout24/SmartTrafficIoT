import { useCallback, useEffect, useState } from "react";
import type { RunInfo } from "../../shared/types";
import type { ApiClient } from "../data/api";

const REFRESH_MS = 10_000;
const RETRY_MS = 3000;

export interface RunList { runs: RunInfo[] | null; error: string | null; reload: () => void }

/** Keeps the list current, because new runs are started outside the browser. */
export function useRuns(api: ApiClient): RunList {
  const [list, setList] = useState<Omit<RunList, "reload">>({ runs: null, error: null });
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound(n => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const again = (delay: number) => {
      if (!cancelled) timer = setTimeout(reload, delay);
    };
    api.runs().then(runs => {
      if (!cancelled) setList({ runs, error: null });
      again(REFRESH_MS);
    }, (error: Error) => {
      if (!cancelled) setList(old => ({ ...old, error: error.message }));
      again(RETRY_MS);
    });
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [api, round, reload]);

  return { ...list, reload };
}

/** The API names no current run. Prefer one in progress, else the newest (list order). */
export const defaultRun = (runs: RunInfo[]): string | null =>
  (runs.find(r => r.state === "running") ?? runs[0])?.spec.run_id ?? null;
