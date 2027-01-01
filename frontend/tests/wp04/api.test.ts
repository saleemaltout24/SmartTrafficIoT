import { afterEach, expect, test, vi } from "vitest";
import type { Request } from "../../shared/types";
import { ApiClient, ApiFailure, type Fetch } from "../../src/data/api";
import { isComparison, isEventList, isFrame, isMap, isStreamMessage } from "../../src/data/validate";
import { buildMap } from "../../src/mock/map";
import api from "../../../tests/v2/fixtures/api.json";
import comparison from "../../../tests/v2/fixtures/comparison.json";
import events from "../../../tests/v2/fixtures/events.json";
import frames from "../../../tests/v2/fixtures/frames.json";
import invalid from "../../../tests/v2/fixtures/invalid.json";
import network from "../../../tests/v2/fixtures/map.json";
import run from "../../../tests/v2/fixtures/run.json";
import stream from "../../../tests/v2/fixtures/ws.json";

const RUN = run.spec.run_id;
const answer = (data: unknown, status = 200) =>
  vi.fn<Fetch>(async () => new Response(typeof data === "string" ? data : JSON.stringify(data), { status }));
const failureOf = (promise: Promise<unknown>) => promise.then(() => null, (e: ApiFailure) => [e.code, e.status]);

afterEach(() => vi.useRealTimers());

test("every shared fixture passes the browser checks", () => {
  expect(isMap(network)).toBe(true);
  expect(frames.every(isFrame)).toBe(true);
  expect(stream.every(isStreamMessage)).toBe(true);
  expect(isEventList(events)).toBe(true);
  expect(isComparison(comparison)).toBe(true);
});

test("altered frames are refused", () => {
  const broken = (edit: (f: any) => void) => {
    const copy = structuredClone(frames[2]);
    edit(copy);
    return isFrame(copy);
  };
  expect(broken(() => {})).toBe(true);
  expect(broken(f => { f.extra = 1; })).toBe(false);
  expect(broken(f => { delete f.events; })).toBe(false);
  expect(broken(f => { f.tick = 3; })).toBe(false);
  expect(broken(f => { f.statuses[0].run_id = RUN.replace("1", "2"); })).toBe(false);
  expect(broken(f => { f.vehicles[0].x = null; })).toBe(false);
  expect(broken(f => { f.vehicles.push(f.vehicles[0]); })).toBe(false);
  expect(broken(f => { f.observations[0].samples.pop(); })).toBe(false);
  const unsafe = invalid.find(i => i.reason === "conflict")!.payload;
  expect(broken(f => { f.statuses[0].plan = unsafe.plan; })).toBe(false);
});

test("the mock map equals the shared map", () => {
  expect(buildMap()).toEqual(network);
});

test("reads use the agreed addresses", async () => {
  const fetch = answer(frames[2]);
  await new ApiClient(fetch).snapshot(RUN, 2);
  expect(fetch.mock.calls[0][0]).toBe(`http://127.0.0.1:8000/api/v2/runs/${RUN}/snapshot?tick=2`);
  const history = answer(frames);
  expect(await new ApiClient(history).history(RUN, 0, 18)).toHaveLength(18);
  expect(history.mock.calls[0][0]).toContain("/history?from_tick=0&limit=18");
  expect(await new ApiClient(answer([run])).runs()).toEqual([run]);
});

test("an event request is posted unchanged and returns its receipt", async () => {
  const request: Request = {
    event_id: "amb1", junction_id: "J01", kind: "ambulance", at: 45, end: 180, lane_id: "J01.E.in.1", vehicle_id: "em1",
  };
  const fetch = answer(api.receipt, 202);
  expect(await new ApiClient(fetch).submit(RUN, request)).toEqual(api.receipt);
  expect(fetch.mock.calls[0][1]?.method).toBe("POST");
  expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toEqual(request);
});

test("failures keep a usable reason", async () => {
  const code = (data: unknown, status: number) => failureOf(new ApiClient(answer(data, status)).run(RUN));
  expect(await code(api.error, 409)).toEqual(["late_event", 409]);
  expect(await code({ detail: [] }, 422)).toEqual(["invalid_request", 422]);
  expect(await code("<html>", 502)).toEqual(["unavailable", 502]);
  expect(await code({ ...run, extra: 1 }, 200)).toEqual(["bad_response", 200]);
  expect(await code({ ...run, spec: { ...run.spec, run_id: RUN.replace("1", "2") } }, 200)).toEqual(["bad_response", 0]);
  const down = new ApiClient(async () => { throw new TypeError("refused"); });
  expect(await failureOf(down.runs())).toEqual(["unavailable", 0]);
});

test("a server that never answers times out", async () => {
  vi.useFakeTimers();
  const hang: Fetch = (_, init) => new Promise((_, reject) =>
    init!.signal!.addEventListener("abort", () => reject(new Error("aborted"))));
  const result = failureOf(new ApiClient(hang).runs());
  await vi.advanceTimersByTimeAsync(5000);
  expect(await result).toEqual(["unavailable", 0]);
  // A comparison of all benchmark runs takes the real server far longer than any other request.
  const settled = vi.fn();
  const comparing = failureOf(new ApiClient(hang).compare([RUN])).then(settled);
  await vi.advanceTimersByTimeAsync(100_000);
  expect(settled).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(20_000);
  await comparing;
});
