import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { Event, Frame, Sample, Scenario } from "../../shared/types";
import { firstMissing, greens, merge, readiness, WINDOW } from "../../src/app/history";
import { isFrame } from "../../src/data/validate";
import { Signals } from "../../src/mock/signals";
import { Traffic, type Trouble } from "../../src/mock/traffic";
import { Iot } from "../../src/pages/Iot";
import { Decisions, SignalPanel } from "../../src/pages/Signals";
import eventsJson from "../../../tests/v2/fixtures/events.json";
import framesJson from "../../../tests/v2/fixtures/frames.json";
import network from "../../../tests/v2/fixtures/map.json";

const frames = framesJson as Frame[];
const closure = (eventsJson as Event[]).find(e => e.kind === "blockage" && e.state === "active")!;
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").replace(/ \./g, ".");
const counts = { duplicate: 0, gap: 0, foreign: 0, invalid: 0, reconnect: 0 };

function simulate(scenario: Scenario, troubles: Trouble[] = [], horizon = 180): Frame[] {
  const traffic = new Traffic({
    run_id: frames[0].run_id, scenario, policy: "adaptive_v2", seed: 42, horizon, network_id: "single", demand_id: "x",
    schedule: scenario === "ambulance" ? [{
      event_id: "amb1", junction_id: "J01", kind: "ambulance", at: 45, end: 180, lane_id: "J01.E.in.1", vehicle_id: "em1",
    }] : [],
  }, network, 0, troubles);
  return Array.from({ length: horizon }, () => traffic.step());
}

test("the log keeps the newest window in order and knows what is missing", () => {
  const run = simulate("low");
  let log = merge([], [run[150]], 150);
  expect(firstMissing(log, 150)).toBe(150 - WINDOW + 1);
  log = merge(log, run.slice(31, 91), 150);
  expect(firstMissing(log, 150)).toBe(91);
  log = merge(log, run.slice(91, 151), 150);
  expect(firstMissing(log, 150)).toBeNull();
  expect([log.length, log[0].tick, log.at(-1)!.tick]).toEqual([WINDOW, 31, 150]);
  expect(merge(log, [run[151]], 151)[0].tick).toBe(32);
  expect(firstMissing(merge([], run.slice(0, 5), 4), 4)).toBeNull();
  expect(log[0]).not.toHaveProperty("vehicles");
});

test("the shared trace reads as two decisions", () => {
  expect(greens(frames, "J01")).toEqual([
    { road: "N", start: 2, end: 12, extended: 0, cause: "end", queued: 1, longestWait: 2, ambulance: false },
    { road: "E", start: 17, end: null, extended: 0, cause: null, queued: 1, longestWait: 7, ambulance: false },
  ]);
  const html = text(renderToStaticMarkup(<Decisions junctionId="J01" greens={greens(frames, "J01")} time={18} />));
  expect(html).toContain("0:17 East 1 queued, longest wait 0:07 1 s Still green");
  expect(html).toContain("0:02 North 1 queued, longest wait 0:02 10 s The controller ended it");
});

test("greens that began before the log are left out, and holes never invent an end", () => {
  expect(greens(frames.slice(5), "J01").map(g => g.start)).toEqual([17]);
  expect(greens([...frames.slice(0, 5), ...frames.slice(15)], "J01").map(g => g.start)).toEqual([17]);
  expect(greens([frames[2]], "J01")[0]).toMatchObject({ queued: null, longestWait: null });
});

test("a green is extended while only its own road has traffic, up to the maximum", () => {
  const signals = new Signals(network.junctions[0], "adaptive_v2");
  const only = (road: string, count: number): Sample[] => frames[0].observations[0].samples.map(s => ({
    ...s, queue: 0, wait_s: 0, count: s.lane_id.startsWith(`J01.${road}.`) ? count : 0,
  }));
  const replay = (ticks: number, samples: (tick: number) => Sample[]) => Array.from({ length: ticks }, (_, tick) => ({
    ...frames[0], tick, statuses: [{ ...frames[0].statuses[0], tick, plan: signals.advance(tick, tick ? samples(tick) : null, []) }],
    observations: [{ ...frames[0].observations[0], tick, samples: samples(tick) }],
  }));
  // Demand until tick 20, then none: green 2 to 12, held second by second, ended when the road empties.
  const [first] = greens(replay(40, tick => only("N", tick <= 20 ? 3 : 0)), "J01");
  expect(first).toMatchObject({ road: "N", start: 2, end: 21, extended: 9, cause: "end" });
  const endless = new Signals(network.junctions[0], "adaptive_v2");
  const plans = Array.from({ length: 60 }, (_, tick) => endless.advance(tick, tick ? only("E", 3) : null, []));
  expect(plans.find(p => p.state === "yellow")).toMatchObject({ since: 42, cause: "deadline" });
});

test("ambulance priority is recognised", () => {
  const urgent = greens(simulate("ambulance"), "J01").filter(g => g.ambulance);
  expect(urgent.map(g => g.road)).toEqual(["E"]);
});

test("the signal panel explains the present state", () => {
  const panel = (tick: number) => text(renderToStaticMarkup(
    <SignalPanel plan={frames[tick].statuses[0].plan} time={tick + 1} green={greens(frames, "J01").find(g => g.start === frames[tick].statuses[0].plan.since)} />));
  expect(panel(0)).toContain("All directions red Next decision possible in 1 s Starting with every signal red.");
  expect(panel(5)).toContain("Green for 4 s. Minimum 10 s, maximum 40 s. When chosen: 1 queued, longest wait 0:02.");
  expect(panel(12)).toContain("North yellow Next decision possible in 2 s The controller ended it.");
});

test("a lane is ready only when it, its exit and the exit space allow it", () => {
  const sample = { lane_id: "J01.N.in.1", exit_free_m: 8 } as Sample;
  expect(readiness(sample, "J01.S.out.1", [])).toBe("ready");
  expect(readiness({ ...sample, exit_free_m: 7.9 }, "J01.S.out.1", [])).toBe("exit_full");
  expect(readiness(sample, "J01.S.out.1", [closure])).toBe("closed");
  expect(readiness(sample, "J01.S.out.1", [{ ...closure, lane_id: "J01.S.out.1" }])).toBe("exit_closed");
  expect(readiness(sample, "J01.S.out.1", [{ ...closure, state: "cleared" }])).toBe("ready");
});

test("sensor trouble in the mock follows the safety rules and shows on the IoT page", () => {
  const run = simulate("uneven", [{ health: "stale", from: 60, to: 75 }, { health: "offline", from: 130, to: 136 }]);
  expect(run.every(isFrame)).toBe(true);
  const plans = run.map(f => f.statuses[0].plan);
  const started = plans.filter(p => p.cause === "start").map(p => p.since);
  expect(started.some(t => t >= 60 && t < 75)).toBe(false);
  expect(plans.slice(130, 138).every(p => p.state === "red")).toBe(true);
  expect(started.some(t => t >= 138)).toBe(true);
  const page = (tick: number) => text(renderToStaticMarkup(
    <Iot map={network} frame={run[tick]} history={run.slice(Math.max(0, tick - 119), tick + 1)} counts={counts} />));
  expect(page(40)).toContain("No problems in the last two minutes.");
  expect(page(65)).toContain("Readings out of date No new green starts until readings are current again.");
  expect(page(132)).toContain("All signals are held red.");
  expect(page(140)).toContain("54 of the last 60 updates were healthy. Last problem: offline at 2:16.");
});
