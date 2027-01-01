import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { Event, Frame, RunInfo } from "../../shared/types";
import { clock, connectionLabel, laneName, notice, phaseText, reasonText, worstHealth } from "../../src/app/describe";
import { formatRoute, PAGES, parseRoute } from "../../src/app/route";
import { defaultRun } from "../../src/app/runs";
import { Shell } from "../../src/app/Shell";
import type { LiveState } from "../../src/data/live";
import { Events } from "../../src/pages/Events";
import { Iot } from "../../src/pages/Iot";
import { Live } from "../../src/pages/Live";
import eventsJson from "../../../tests/v2/fixtures/events.json";
import framesJson from "../../../tests/v2/fixtures/frames.json";
import network from "../../../tests/v2/fixtures/map.json";
import runJson from "../../../tests/v2/fixtures/run.json";

const frames = framesJson as Frame[];
const finished = runJson as RunInfo;
const running: RunInfo = { ...finished, state: "running", ended_at: null };
const RUN = finished.spec.run_id;
const live = (change: Partial<LiveState> = {}): LiveState => ({
  runId: RUN, run: running, map: null, frame: frames[11], previous: null, connection: "live", stale: false, error: null,
  counts: { duplicate: 0, gap: 0, foreign: 0, invalid: 0, reconnect: 0 }, ...change,
});
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const shell = (state: LiveState, mock = false) => renderToStaticMarkup(
  <Shell route={{ page: "iot", runId: RUN }} runs={[running]} state={state} mock={mock} onRun={() => {}}>content</Shell>);

test("routes keep the page and run through a reload", () => {
  for (const page of PAGES) expect(parseRoute(formatRoute({ page, runId: RUN }))).toEqual({ page, runId: RUN });
  expect(parseRoute("")).toEqual({ page: "live", runId: null });
  expect(parseRoute("#/nowhere?run=")).toEqual({ page: "live", runId: null });
});

test("the default run is the one in progress, else the newest", () => {
  const other = { ...running, spec: { ...running.spec, run_id: "other" } };
  expect(defaultRun([finished, other])).toBe("other");
  expect(defaultRun([finished, { ...other, state: "finished" }])).toBe(RUN);
  expect(defaultRun([])).toBeNull();
});

test("the shell shows run, tick, policy, health and events, and marks the open page", () => {
  const html = shell(live());
  for (const part of ["Live", "0:12 of 0:18", "tick 11", "Adaptive V2", "Healthy", "Active events 0"]) {
    expect(text(html)).toContain(part);
  }
  expect(html.match(/aria-current="page">(\w+)/)?.[1]).toBe("IoT");
  expect(html).toContain(`href="#/events?run=${RUN}"`);
  expect(html).not.toContain("Mock data");
  expect(html).not.toContain("notice");
  expect(shell(live(), true)).toContain("Mock data");
});

test("old data is always announced", () => {
  expect(shell(live({ stale: true }))).toContain("Showing 0:12, the last update received.");
  const lost = live({ connection: "disconnected", error: "The live connection was lost" });
  expect(shell(lost)).toContain("The live connection was lost. Reconnecting.");
  expect(notice({ ...lost, connection: "connecting", counts: { ...lost.counts, reconnect: 1 } })?.tone).toBe("critical");
  expect(notice(live({ connection: "connecting", frame: null }))).toBeNull();
  const failed = live({ connection: "ended", run: { ...running, state: "failed", reason: "readback mismatch" } });
  expect(connectionLabel(failed).text).toBe("Run failed");
  expect(notice(failed)?.text).toContain("The run failed: readback mismatch.");
  expect(notice(live({ connection: "ended", run: finished }))).toBeNull();
});

test("the worst junction decides the health shown", () => {
  const [ok] = frames[5].statuses;
  expect(worstHealth([ok, { ...ok, health: "offline" }, { ...ok, health: "stale" }])?.text).toBe("Offline");
  expect(worstHealth([])).toBeNull();
});

test("wording", () => {
  expect([clock(0), clock(65), clock(600)]).toEqual(["0:00", "1:05", "10:00"]);
  expect(laneName("J01.N.in.1")).toBe("North approach, middle lane");
  expect(laneName("J01.W.out.0")).toBe("West exit, right lane");
  expect([2, 12, 15].map(t => phaseText(frames[t].statuses[0].plan))).toEqual(["North green", "North yellow", "All directions red"]);
  expect([reasonText("overlap"), reasonText("new_reason"), reasonText(null)]).toEqual(["The lane was already closed", "new_reason", ""]);
});

test("pages describe the committed frame", () => {
  const liveText = text(renderToStaticMarkup(<Live map={network} frame={frames[11]} previous={null} history={frames.slice(0, 12)} outdated={false} />));
  expect(liveText).toContain("North green Next decision possible in 0 s");
  expect(liveText).toContain("East 1 1 0:02");
  expect(liveText).toContain("Completed trips 1");
  const iot = text(renderToStaticMarkup(<Iot map={network} frame={frames[0]} history={frames.slice(0, 1)} counts={live().counts} />));
  expect(iot).toContain("Starting up The first readings are on their way.");
  expect(iot).toContain("North straight Red 1 1 0 km/h 0:01 80 m Yes");
  const rejected = eventsJson.find(e => e.reason === "overlap") as Event;
  expect(text(renderToStaticMarkup(<Events events={[rejected]} />)))
    .toContain("block1 Lane closure Rejected North approach, middle lane 0:45 to 1:45 The lane was already closed");
  expect(renderToStaticMarkup(<Events events={[]} />)).toContain("No events in this run");
});
