import type { Comparison } from "./types";

export interface AnalyticsProps {
  comparison: Comparison | null;
  loading: boolean;
  error: string | null;
}
