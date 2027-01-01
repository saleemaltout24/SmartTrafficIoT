// Hash routes, so a page and its run survive a reload without any server configuration.
import { useMemo, useSyncExternalStore } from "react";

export const PAGES = ["live", "iot", "events", "analytics"] as const;
export type Page = (typeof PAGES)[number];
export interface Route { page: Page; runId: string | null }

export function parseRoute(hash: string): Route {
  const [path, query] = hash.replace(/^#\/?/, "").split("?");
  return {
    page: PAGES.find(page => page === path) ?? "live",
    runId: new URLSearchParams(query).get("run") || null,
  };
}

export const formatRoute = ({ page, runId }: Route): string =>
  `#/${page}${runId ? `?${new URLSearchParams({ run: runId })}` : ""}`;

const subscribe = (listener: () => void) => {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
};

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  return useMemo(() => parseRoute(hash), [hash]);
}
