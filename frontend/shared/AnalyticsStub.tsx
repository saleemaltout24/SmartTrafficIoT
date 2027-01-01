import type { AnalyticsProps } from "./analytics";

// Test alias only. Never resolve this component in the application build.
export function Analytics({ loading, error, comparison }: AnalyticsProps) {
  return <output>{error ?? (loading ? "Loading" : comparison?.scenario)}</output>;
}
