import { afterEach, expect, test, vi } from "vitest";
import type { Frame, Policy, Request, Scenario } from "../../shared/types";
import { ApiClient } from "../../src/data/api";
import { LiveClient } from "../../src/data/live";
import { isFrame } from "../../src/data/validate";
import { MockBackend } from "../../src/mock/backend";
import { buildMap } from "../../src/mock/map";
import { Traffic } from "../../src/mock/traffic";

const RUN = "12345678-1234-4234-8234-123456789abc";
const AMBULANCE: Request = {
  event_id: "amb1", junction_id: "J01", kind: "ambulance", at: 45, end: 180, lane_id: "J01.E.in.1", vehicle_id: "em1",
};
const CLOSURE: Request = {
  event_id: "block1", junction_id: "J01", kind: "blockage", at: 45, end: 105, lane_id: "J01.N.in.1", vehicle_id: null,
};

function simulate(scenario: Scenario, policy: Policy = "adaptive_v2", schedule: Request[] = [], horizon = 180): Frame[] {
  const traffic = new Traffic({
    run_id: RUN, scenario, policy, seed: 42, horizon, network_id: "single", demand_id: `${scenario}_42`, schedule,
  }, buildMap(), 0);
  return Array.from({ length: horizon }, () => traffic.step());
}
const plans = (frames: Frame[]) => frames.map(f => f.statuses[0].plan);
const event = (f: Frame, id: string) => f.events.find(e => e.event_id === id);

afterEach(() => vi.useRealTimers());

test.each<[Scenario, Policy]>([
  ["low", "fixed"], ["balanced", "adaptive_v1"], ["uneven", "adaptive_v2"], ["ambulance", "adaptive_v2"], ["blockage", "adaptive_v2"],
])("%s traffic under %s gives valid, safe and moving frames", (scenario, policy) => {
  const frames = simulate(scenario, policy, scenario === "ambulance" ? [AMBULANCE] : scenario === "blockage" ? [CLOSURE] : []);
  expect(frames.every(isFrame)).toBe(true);
  plans(frames).forEach((p, t, all) => {
    const before = all[t - 1];
    if (!before || p.epoch === before.epoch) return;
    expect(p.epoch).toBe(before.epoch + 1);
    expect(p.state).toBe({ red: "green", green: "yellow", yellow: "red" }[before.state]);
    const held = t - before.since;
    if (before.state === "yellow") expect(held).toBe(3);
    if (before.state === "red") expect(held).toBeGreaterThanOrEqual(2);
    if (before.state === "green") {
      expect(held).toBeLessThanOrEqual(40);
      if (p.cause !== "ineligible") expect(held).toBeGreaterThanOrEqual(10);
    }
  });
  expect(frames.at(-1)!.outcomes.filter(o => o.arrived !== null).length).toBeGreaterThan(20);
});

test("cars keep apart, never jump, and cross only on their own lamp", () => {
  const frames = simulate("balanced");
  const links = buildMap().junctions[0].links;
  frames.forEach((f, t) => {
    for (const [i, a] of f.vehicles.entries()) for (const b of f.vehicles.slice(i + 1)) {
      if (a.lane_id && a.lane_id === b.lane_id) expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThanOrEqual(5);
    }
    for (const car of f.vehicles) {
      const was = frames[t - 1]?.vehicles.find(v => v.id === car.id);
      if (!was) continue;
      expect(Math.hypot(car.x - was.x, car.y - was.y)).toBeLessThanOrEqual(14);
      if (was.lane_id?.includes(".in.") && car.lane_id !== was.lane_id) {
        const link = links.find(l => l.from_lane === was.lane_id)!;
        expect(f.statuses[0].plan.signals[link.index]).not.toBe("r");
      }
    }
  });
});

test("the same seed repeats exactly", () => {
  expect(simulate("uneven")).toEqual(simulate("uneven"));
});

test("an ambulance is activated, served and resolved", () => {
  const frames = simulate("ambulance", "adaptive_v2", [AMBULANCE]);
  expect(event(frames[44], "amb1")?.state).toBe("scheduled");
  expect(frames.some(f => event(f, "amb1")?.state === "active")).toBe(true);
  const final = frames.at(-1)!;
  const passed = final.outcomes.find(o => o.id === "em1")!.passed;
  expect(event(final, "amb1")).toMatchObject({ state: "passed", resolved: passed });
});

test("a closed lane stays red and empty of new cars, then reopens", () => {
  const frames = simulate("blockage", "adaptive_v2", [CLOSURE]);
  for (const f of frames.slice(45, 105)) {
    expect(event(f, "block1")?.state).toBe("active");
    expect(f.statuses[0].plan.signals[1]).not.toBe("G");
  }
  const count = (t: number) => frames[t].observations[0].samples.find(s => s.lane_id === "J01.N.in.1")!.count;
  expect(count(104)).toBeLessThanOrEqual(count(45));
  expect(event(frames[105], "block1")).toMatchObject({ state: "cleared", resolved: 105 });
  expect(frames.slice(105).some(f => f.statuses[0].plan.signals[1] === "G")).toBe(true);
});

async function watch(scenario: Scenario) {
  vi.useFakeTimers();
  const backend = new MockBackend(0);
  const api = new ApiClient(backend.fetch);
  const live = new LiveClient(api, backend.openSocket);
  const run = (await api.runs()).find(r => r.spec.scenario === scenario)!;
  live.select(run.spec.run_id);
  await vi.advanceTimersByTimeAsync(1);
  return { backend, api, live, id: run.spec.run_id, seconds: (n: number) => vi.advanceTimersByTimeAsync(n * 1000) };
}

test("the real client survives faults injected into the mock stream", async () => {
  const { backend, live, id, seconds } = await watch("balanced");
  await seconds(5);
  expect(live.getState()).toMatchObject({ connection: "live", frame: { tick: 4 }, previous: { tick: 3 } });
  backend.faults(id).duplicate = true;
  await seconds(1);
  backend.faults(id).duplicate = false;
  backend.faults(id).skip = 2;
  await seconds(3);
  expect(live.getState()).toMatchObject({ frame: { tick: 8 }, counts: { duplicate: 1, gap: 1 } });
  backend.faults(id).stall = true;
  await seconds(6);
  expect(live.getState()).toMatchObject({ stale: true, connection: "live", frame: { tick: 8 } });
  backend.faults(id).stall = false;
  await seconds(1);
  expect(live.getState().stale).toBe(false);
  backend.drop(id);
  expect(live.getState().connection).toBe("disconnected");
  backend.offline = true;
  await seconds(4);
  expect(live.getState().connection).not.toBe("live");
  backend.offline = false;
  await seconds(10);
  const state = live.getState();
  expect(state.connection).toBe("live");
  expect((await new ApiClient(backend.fetch).snapshot(id)).tick).toBe(state.frame!.tick);
  live.stop();
  backend.stop();
});

test("a mock run plays to its end and a finished run opens as ended", async () => {
  const { backend, api, live, seconds } = await watch("low");
  await seconds(601);
  expect(live.getState()).toMatchObject({ connection: "ended", frame: { tick: 599 }, run: { state: "finished" } });
  live.select((await api.runs()).find(r => r.spec.horizon === 180)!.spec.run_id);
  await seconds(1);
  expect(live.getState()).toMatchObject({ connection: "ended", frame: { tick: 179 } });
  backend.stop();
});

test("event requests are queued, repeated safely and refused with the agreed codes", async () => {
  const { backend, api, live, id, seconds } = await watch("balanced");
  await seconds(5);
  const request = { ...CLOSURE, event_id: "ui1", at: 8, end: 20 };
  const code = (r: Request) => api.submit(id, r).then(() => "ok", e => e.code);
  expect(await api.submit(id, request)).toMatchObject({ event_id: "ui1", state: "queued" });
  expect(await code(request)).toBe("ok");
  expect(await code({ ...request, end: 21 })).toBe("duplicate_id");
  expect(await code({ ...request, event_id: "ui2", at: 5 })).toBe("late_event");
  expect(await code({ ...request, event_id: "ui3", vehicle_id: "em1" })).toBe("invalid_request");
  await seconds(1);
  expect(event(live.getState().frame!, "ui1")?.state).toBe("scheduled");
  await seconds(4);
  expect(event(live.getState().frame!, "ui1")?.state).toBe("active");
  await seconds(12);
  expect(event(live.getState().frame!, "ui1")?.state).toBe("cleared");
  live.stop();
  backend.stop();
});
