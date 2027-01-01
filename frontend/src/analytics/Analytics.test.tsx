import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, test } from "vitest";
import type { AnalyticsProps } from "../../shared/analytics";
import type { Comparison } from "../../shared/types";
import fixture from "../../../tests/v2/fixtures/comparison.json";
import { Analytics } from "./Analytics";

const example = fixture as Comparison;
const render = (props: AnalyticsProps) => renderToStaticMarkup(<Analytics {...props} />);

describe("WP-05 Analytics, without WP-04 shell", () => {
  test("loading, error and empty are distinct and never invent results", () => {
    expect(render({ comparison: null, loading: true, error: null })).toContain("Loading paired comparisons");
    const error = render({ comparison: null, loading: false, error: "Incompatible runs" });
    expect(error).toContain('role="alert"');
    expect(error).toContain("Incompatible runs");
    expect(render({ comparison: null, loading: false, error: null })).toContain("No comparison available");
  });
  test("renders official comparison, all policy labels, metric units and nulls", () => {
    const html = render({ comparison: example, loading: false, error: null });
    for (const text of ["Balanced demand", "Fixed", "Adaptive V1", "Adaptive V2", "Throughput", "Unfinished", "Pending insertion", "Ambulance delay", "Recovery time", "N mean wait", "Seeds: 42", "Not applicable", "No change", "veh/min"]) expect(html).toContain(text);
    expect(html).toContain("3.33");
    expect(html).toContain("— means not applicable, not zero");
  });
  test("paired deltas expose better and worse instead of declaring a winner", () => {
    const comparison = structuredClone(example);
    comparison.rows[2].mean_wait_s = 1;
    comparison.rows[2].throughput_per_min = 2;
    const html = render({ comparison, loading: false, error: null });
    expect(html).toContain("-1 s · Better");
    expect(html).toContain("-1.33 veh/min · Worse");
    expect(html).toContain("no overall winner is assumed");
  });
  test("nulls cannot become a zero delta or unfair unpaired mean", () => {
    const comparison = structuredClone(example);
    comparison.rows[0].mean_wait_s = null;
    comparison.rows[2].mean_wait_s = 8;
    const html = render({ comparison, loading: false, error: null });
    expect(html).toContain("Not applicable");
    expect(html).toContain("0/1 paired seeds");
    expect(html).toContain("+6 s · Worse");
  });
});
