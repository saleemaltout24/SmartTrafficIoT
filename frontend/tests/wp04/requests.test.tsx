import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import type { Event, Frame, Request, RunInfo } from "../../shared/types";
import { approaching, buildRequest, progress, unavailable, type Draft } from "../../src/app/requests";
import { eventKind } from "../../src/app/describe";
import type { LiveState } from "../../src/data/live";
import { EventForm } from "../../src/pages/EventForm";
import framesJson from "../../../tests/v2/fixtures/frames.json";
import network from "../../../tests/v2/fixtures/map.json";
import runJson from "../../../tests/v2/fixtures/run.json";

const frame = (framesJson as Frame[])[10];
const run = { ...runJson, state: "running", ended_at: null, spec: { ...runJson.spec, horizon: 180 } } as RunInfo;
const live = (change: Partial<LiveState> = {}): LiveState => ({
  runId: run.spec.run_id, run, map: network, frame, previous: null, connection: "live", stale: false, error: null,
  counts: { duplicate: 0, gap: 0, foreign: 0, invalid: 0, reconnect: 0 }, ...change,
});
const withAmbulance: Frame = { ...frame, vehicles: [{ ...frame.vehicles[0], id: "em1", kind: "ambulance" }, frame.vehicles[1]] };
const draft: Draft = { choice: "closure", target: "J01.N.in.1", delay: 0, duration: 60 };
const event = (r: Request, change: Partial<Event> = {}): Event => ({ ...r, state: "scheduled", activated: null, resolved: null, reason: null, ...change });

test("closures and accidents become blockage requests inside the accepted window", () => {
  const closure = buildRequest(draft, frame, 180, "a1");
  expect(closure).toEqual({
    event_id: "closure_a1", junction_id: "J01", kind: "blockage", at: 13, end: 73, lane_id: "J01.N.in.1", vehicle_id: null,
  });
  const accident = buildRequest({ ...draft, choice: "accident", delay: 30, duration: 300 }, frame, 180, "a2") as Request;
  expect(accident).toMatchObject({ event_id: "accident_a2", kind: "blockage", at: 43, end: 180 });
  expect([closure as Request, accident].map(eventKind)).toEqual(["Lane closure", "Accident"]);
});

test("an ambulance request takes its lane from the vehicle", () => {
  expect(approaching(withAmbulance)).toEqual([{ vehicleId: "em1", laneId: "J01.E.in.1" }]);
  const request = buildRequest({ ...draft, choice: "ambulance", target: "em1" }, withAmbulance, 180, "a3") as Request;
  expect(request).toMatchObject({ kind: "ambulance", vehicle_id: "em1", lane_id: "J01.E.in.1", junction_id: "J01" });
  const requested = { ...withAmbulance, events: [event(request)] };
  expect(approaching(requested)).toEqual([]);
  const leaving = { ...withAmbulance, vehicles: [{ ...withAmbulance.vehicles[0], lane_id: "J01.W.out.1" }] };
  expect(approaching(leaving)).toEqual([]);
  expect(buildRequest({ ...draft, choice: "ambulance", target: "carN" }, withAmbulance, 180, "a4")).toContain("Choose an ambulance");
});

test("requests that cannot work are stopped with a reason", () => {
  expect(buildRequest({ ...draft, target: "" }, frame, 180, "b")).toBe("Choose a lane.");
  expect(buildRequest({ ...draft, delay: 60 }, frame, 60, "b")).toContain("The run ends before");
  const first = buildRequest(draft, frame, 180, "b") as Request;
  const busy = { ...frame, events: [event(first, { state: "active", activated: 13 })] };
  expect(buildRequest({ ...draft, delay: 30 }, busy, 180, "c")).toContain("already closed");
  expect(typeof buildRequest({ ...draft, delay: 60 }, busy, 180, "c")).toBe("object");
  expect(typeof buildRequest({ ...draft, target: "J01.N.in.0" }, busy, 180, "c")).toBe("object");
});

test("the form is closed unless the run is live", () => {
  expect(unavailable(live())).toBeNull();
  expect(unavailable(live({ connection: "ended", run: { ...run, state: "finished" } }))).toContain("has ended");
  for (const change of [{ stale: true }, { connection: "disconnected" }, { frame: null }] as Partial<LiveState>[]) {
    expect(unavailable(live(change))).toContain("live data");
  }
  expect(unavailable(live({ run: { ...run, spec: { ...run.spec, horizon: 13 } } }))).toContain("about to end");
  const form = (state: LiveState) => renderToStaticMarkup(<EventForm state={state} map={network} requests={{ sent: [], send: () => {} }} />);
  expect(form(live())).not.toContain("disabled");
  expect(form(live()).match(/<option value="J01/g)).toHaveLength(24);
  expect(form(live({ stale: true }))).toContain("disabled");
});

test("feedback follows the simulation, not the receipt", () => {
  const request = buildRequest(draft, frame, 180, "d") as Request;
  const at = (phase: "sending" | "queued" | "refused" | "unsure", tick = 11, events: Event[] = []) =>
    progress({ request, phase, message: "Because." }, { ...frame, tick, events });
  expect(at("sending").text).toBe("Sending");
  expect(at("queued")).toMatchObject({ text: "Queued", detail: "Waiting for the simulation." });
  expect(at("queued", 30)).toMatchObject({ text: "Not confirmed", tone: "warning" });
  expect(at("refused")).toMatchObject({ text: "Refused", detail: "Because." });
  // The answer was lost but the event arrived: the frame settles it.
  expect(at("unsure", 14, [event(request, { state: "active", activated: 13 })])).toMatchObject({ text: "Active", detail: "Until 1:13." });
  expect(at("queued", 14, [event(request, { state: "rejected", resolved: 13, reason: "overlap" })]))
    .toMatchObject({ text: "Rejected", tone: "critical", detail: "The lane was already closed." });
  expect(at("queued", 80, [event(request, { state: "cleared", activated: 13, resolved: 73 })]).detail).toBe("Ended at 1:13.");
});
