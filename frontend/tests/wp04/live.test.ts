import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ApiClient } from "../../src/data/api";
import { LiveClient, type Socket } from "../../src/data/live";
import framesJson from "../../../tests/v2/fixtures/frames.json";
import network from "../../../tests/v2/fixtures/map.json";
import runJson from "../../../tests/v2/fixtures/run.json";
import stream from "../../../tests/v2/fixtures/ws.json";

const RUN = runJson.spec.run_id;
const OTHER = RUN.replace("1", "2");
const running = { ...runJson, state: "running", ended_at: null };

class FakeSocket implements Socket {
  onopen: Socket["onopen"] = null;
  onmessage: Socket["onmessage"] = null;
  onclose: Socket["onclose"] = null;
  closed = false;
  constructor(readonly url: string) {}
  close() { this.closed = true; }
  send(message: unknown) { this.onmessage?.({ data: typeof message === "string" ? message : JSON.stringify(message) }); }
  frame(tick: number) { this.send({ v: 2, type: "frame", data: framesJson[tick] }); }
  beat(last_tick: number | null) { this.send({ v: 2, type: "heartbeat", run_id: RUN, last_tick }); }
}

let sockets: FakeSocket[];
let latest: number | null;
let online: boolean;
let client: LiveClient;
const settle = () => vi.advanceTimersByTimeAsync(0);
const socket = () => sockets.at(-1)!;
const state = () => client.getState();

beforeEach(() => {
  vi.useFakeTimers();
  sockets = [];
  latest = 0;
  online = true;
  const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
  const api = new ApiClient(async url => {
    if (!online) throw new TypeError("refused");
    if (url.includes(OTHER) && !url.endsWith("/map")) return json({ code: "unknown_run", detail: "No such run" }, 404);
    if (url.endsWith("/map")) return json(network);
    if (url.endsWith("/snapshot")) {
      return latest === null ? json({ code: "missing_tick", detail: "None" }, 404) : json(framesJson[latest]);
    }
    return json(running);
  });
  client = new LiveClient(api, url => {
    sockets.push(new FakeSocket(url));
    return socket();
  });
});
afterEach(() => {
  client.stop();
  vi.useRealTimers();
});

async function connect() {
  client.select(RUN);
  await settle();
  socket().onopen!({});
}

test("the shared stream replays to the terminal state", async () => {
  await connect();
  expect(socket().url).toBe(`ws://127.0.0.1:8000/api/v2/runs/${RUN}/stream`);
  for (const message of stream) {
    if (message.type === "frame") latest = (message.data as { tick: number }).tick;
    socket().send(message);
    await settle();
  }
  socket().onclose!({ code: 1000 });
  await vi.advanceTimersByTimeAsync(60_000);
  expect(state()).toMatchObject({
    connection: "ended", stale: false, frame: { tick: 17 }, run: { state: "finished" },
    counts: { duplicate: 1, gap: 2, foreign: 0, invalid: 0, reconnect: 0 },
  });
  expect(sockets).toHaveLength(1);
});

test("positions may be interpolated between adjacent ticks only", async () => {
  await connect();
  socket().frame(0);
  expect(state().previous).toBeNull();
  socket().frame(1);
  expect(state().previous?.tick).toBe(0);
  latest = 5;
  socket().frame(5);
  await settle();
  expect([state().frame?.tick, state().previous]).toEqual([5, null]);
});

test("old and duplicate ticks never move the clock back", async () => {
  await connect();
  for (const tick of [0, 1, 2, 1, 2]) socket().frame(tick);
  expect(state().frame?.tick).toBe(2);
  expect(state().counts.duplicate).toBe(2);
});

test("frames arriving during a resync are kept in order, the snapshot wins over older ones", async () => {
  await connect();
  socket().frame(0);
  latest = 4;
  socket().frame(3);
  socket().frame(4);
  socket().frame(5);
  socket().send(stream.at(-1));
  expect(state().frame?.tick).toBe(0);
  await settle();
  expect([state().frame?.tick, state().previous?.tick, state().connection]).toEqual([5, 4, "ended"]);
});

test("a failed snapshot falls back to the complete frames already received", async () => {
  await connect();
  socket().frame(0);
  latest = null;
  socket().frame(3);
  await settle();
  expect(state().frame?.tick).toBe(3);
});

test("a heartbeat naming a newer tick triggers recovery", async () => {
  await connect();
  socket().frame(0);
  latest = 6;
  socket().beat(6);
  await settle();
  expect(state().frame?.tick).toBe(6);
});

test("heartbeats without progress turn stale after five seconds, a new tick clears it", async () => {
  await connect();
  socket().frame(0);
  for (let i = 0; i < 2; i++) {
    await vi.advanceTimersByTimeAsync(2000);
    socket().beat(0);
  }
  expect(state().stale).toBe(false);
  await vi.advanceTimersByTimeAsync(1000);
  expect(state()).toMatchObject({ stale: true, connection: "live" });
  socket().frame(1);
  expect(state().stale).toBe(false);
});

test("reconnects after 1, 2, 4, 8 and 8 seconds, then starts over once data returns", async () => {
  await connect();
  socket().frame(0);
  for (const seconds of [1, 2, 4, 8, 8]) {
    socket().onclose!({ code: 1006 });
    expect(state().connection).toBe("disconnected");
    const before = sockets.length;
    await vi.advanceTimersByTimeAsync(seconds * 1000 - 1);
    expect(sockets).toHaveLength(before);
    await vi.advanceTimersByTimeAsync(1);
    expect(sockets).toHaveLength(before + 1);
  }
  expect(state().frame?.tick).toBe(0);
  socket().onopen!({});
  socket().frame(1);
  socket().onclose!({ code: 1013 });
  await vi.advanceTimersByTimeAsync(1000);
  expect(sockets).toHaveLength(7);
});

test("starts once the server comes up", async () => {
  online = false;
  client.select(RUN);
  await settle();
  expect(state()).toMatchObject({ connection: "disconnected", error: "The server cannot be reached" });
  online = true;
  await vi.advanceTimersByTimeAsync(1000);
  expect(sockets).toHaveLength(1);
});

test("an unknown run is final, from either REST or the stream", async () => {
  client.select(OTHER);
  await vi.advanceTimersByTimeAsync(20_000);
  expect([state().connection, sockets.length]).toEqual(["unknown_run", 0]);
  await connect();
  socket().onclose!({ code: 4404 });
  await vi.advanceTimersByTimeAsync(20_000);
  expect([state().connection, sockets.length]).toEqual(["unknown_run", 1]);
});

test("foreign, malformed and mismatched messages are counted and ignored", async () => {
  await connect();
  socket().frame(0);
  socket().send("{not json");
  socket().send({ v: 2, type: "reset" });
  socket().send({ v: 2, type: "heartbeat", run_id: OTHER, last_tick: 9 });
  const elsewhere = JSON.parse(JSON.stringify(framesJson[1]).replaceAll("J01", "J02"));
  socket().send({ v: 2, type: "frame", data: elsewhere });
  expect(state()).toMatchObject({ frame: { tick: 0 }, counts: { invalid: 3, foreign: 1, gap: 0 } });
});

test("changing run drops everything that belonged to the previous one", async () => {
  await connect();
  const old = socket();
  old.frame(0);
  latest = 3;
  old.frame(3); // A snapshot is now in flight for the old selection.
  client.select(RUN);
  expect(state()).toMatchObject({ frame: null, connection: "connecting", counts: { gap: 0 } });
  expect(old.closed).toBe(true);
  old.frame(4);
  old.onclose?.({ code: 1006 });
  await settle();
  expect([state().frame, sockets.length]).toEqual([null, 2]);
});
