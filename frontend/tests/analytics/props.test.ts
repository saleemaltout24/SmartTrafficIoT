import { expect, test } from "vitest";
import type { AnalyticsProps } from "../../shared/analytics";
import type { Comparison } from "../../shared/types";
import example from "../../../tests/v2/fixtures/comparison.json";

test("WP-05 receives a complete paired trio independently of the shell", () => {
  const props: AnalyticsProps = { comparison: example as Comparison, loading: false, error: null };
  expect(props.comparison?.rows.map(row => row.policy)).toEqual(["fixed", "adaptive_v1", "adaptive_v2"]);
  expect(props.comparison?.rows[0].ambulance_delay_s).toBeNull();
});
