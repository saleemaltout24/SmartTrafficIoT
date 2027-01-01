import { Analytics as View } from "@analytics";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { Policy, RunInfo } from "../../shared/types";
import { comparable } from "../../src/app/comparisons";
import { ApiClient } from "../../src/data/api";
import { Analytics } from "../../src/pages/Analytics";
import runJson from "../../../tests/v2/fixtures/run.json";

const base = { ...runJson, state: "finished" } as RunInfo;
const run = (id: string, seed: number, policy: Policy, change: Partial<RunInfo> = {}, spec: Partial<RunInfo["spec"]> = {}): RunInfo => ({
  ...base, input_hash: String(seed).padStart(64, "0"), ...change,
  spec: { ...base.spec, run_id: id, seed, policy, scenario: "low", demand_id: `low_${seed}`, schedule: [], ...spec },
});
const trio = (name: string, seed: number, change?: Partial<RunInfo>, spec?: Partial<RunInfo["spec"]>) =>
  (["adaptive_v2", "fixed", "adaptive_v1"] as const).map(p => run(`${name}-${p}`, seed, p, change, spec));

test("only complete trios of finished runs on identical inputs are offered", () => {
  const groups = comparable([
    ...trio("b", 42), ...trio("a", 7),
    ...trio("c", 99).slice(0, 2), // one policy missing
    ...trio("d", 5).map((r, i) => (i ? r : { ...r, state: "failed" as const })),
    ...trio("e", 6).map((r, i) => (i ? r : { ...r, input_hash: "f".repeat(64) })),
  ]);
  expect(groups).toHaveLength(1);
  expect(groups[0].trios).toEqual([
    { seed: 7, runIds: ["a-fixed", "a-adaptive_v1", "a-adaptive_v2"] },
    { seed: 42, runIds: ["b-fixed", "b-adaptive_v1", "b-adaptive_v2"] },
  ]);
});

test("runs that differ in scenario, length or version are never mixed", () => {
  const groups = comparable([
    ...trio("a", 7), ...trio("b", 7, {}, { horizon: 60 }), ...trio("c", 7, { revision: "other" }), ...trio("d", 7, {}, { scenario: "uneven" }),
  ]);
  expect(groups.map(g => g.trios.length)).toEqual([1, 1, 1, 1]);
  const split = trio("a", 7).map((r, i) => (i ? r : { ...r, revision: "other" }));
  expect(comparable(split)).toEqual([]);
});

test("the newest run is used when one was repeated", () => {
  const [group] = comparable([run("new", 7, "fixed"), ...trio("old", 7)]);
  expect(group.trios[0].runIds).toEqual(["new", "old-adaptive_v1", "old-adaptive_v2"]);
});

test("the page hands WP-05 a loading comparison and explains when there is none", () => {
  const page = (runs: RunInfo[], view: typeof View | null = View) => renderToStaticMarkup(
    <Analytics api={new ApiClient(async () => new Response())} runs={runs} mock={false} View={view} />);
  expect(page(trio("a", 7))).toContain("<output>Loading</output>");
  expect(page([])).toContain("No runs to compare yet");
  expect(page(trio("a", 7), null)).toContain("not connected yet");
});
