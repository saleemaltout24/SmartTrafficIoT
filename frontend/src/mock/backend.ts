// In-browser stand-in for the WP-05 server. It answers at the fetch and WebSocket seams, so the
// real ApiClient and LiveClient run unchanged on top of it.
import type { ApiError, Frame, Request, RunInfo, Scenario, Spec, StreamMessage } from "../../shared/types";
import type { Fetch } from "../data/api";
import type { OpenSocket, Socket } from "../data/live";
import { buildMap } from "./map";
import { Traffic, type Trouble } from "./traffic";

const LIVE_HORIZON = 600;
/** The uneven run also shows late readings, then a lost broker, and the safe reaction to both. */
const TROUBLES: Trouble[] = [{ health: "stale", from: 60, to: 75 }, { health: "offline", from: 130, to: 136 }];
const SCENARIOS: Scenario[] = ["balanced", "uneven", "ambulance", "blockage", "low"];

/** Faults to inject into the stream, for tests and for demonstrating recovery. */
export interface Faults { stall: boolean; skip: number; duplicate: boolean }

class MockRun {
  info: RunInfo;
  readonly frames: Frame[] = [];
  readonly sockets = new Set<MockSocket>();
  readonly requests = new Map<string, string>();
  readonly faults: Faults = { stall: false, skip: 0, duplicate: false };
  private readonly traffic: Traffic;
  private timer: ReturnType<typeof setInterval> | undefined;
  private idle = 0;

  constructor(spec: Spec, startedAt: number) {
    this.info = {
      spec, state: "running", started_at: new Date(startedAt).toISOString(), ended_at: null, reason: null,
      revision: "mock", sumo_version: "mock", input_hash: "0".repeat(64),
    };
    this.traffic = new Traffic(spec, buildMap(), startedAt, spec.scenario === "uneven" ? TROUBLES : []);
    for (const request of spec.schedule) this.requests.set(request.event_id, JSON.stringify(request));
  }

  /** The clock starts with the first viewer, so a demonstration always opens at tick 0. */
  play(): void {
    if (this.info.state === "running") this.timer ??= setInterval(() => this.beat(), 1000);
  }

  stop(): void {
    clearInterval(this.timer);
    this.timer = undefined;
  }

  runToEnd(): void {
    while (this.info.state === "running") this.commit();
  }

  submit(request: Request): void {
    this.requests.set(request.event_id, JSON.stringify(request));
    this.traffic.submit(request);
  }

  private beat(): void {
    if (this.faults.stall) {
      if (++this.idle % 2 === 0) {
        this.send({ v: 2, type: "heartbeat", run_id: this.info.spec.run_id, last_tick: this.frames.at(-1)?.tick ?? null });
      }
      return;
    }
    this.commit();
  }

  private commit(): void {
    const frame = this.traffic.step();
    this.frames.push(frame);
    if (this.faults.skip > 0) this.faults.skip--;
    else for (let i = this.faults.duplicate ? 2 : 1; i > 0; i--) this.send({ v: 2, type: "frame", data: frame });
    if (this.frames.length < this.traffic.horizon) return;
    this.stop();
    this.info = { ...this.info, state: "finished", ended_at: frame.committed_at };
    this.send({ v: 2, type: "finished", data: this.info });
    for (const socket of [...this.sockets]) socket.drop(1000);
  }

  private send(message: StreamMessage): void {
    for (const socket of this.sockets) socket.deliver(message);
  }
}

class MockSocket implements Socket {
  onopen: Socket["onopen"] = null;
  onmessage: Socket["onmessage"] = null;
  onclose: Socket["onclose"] = null;
  private closed = false;

  constructor(private readonly run: MockRun | undefined, private readonly refusal = 4404) {
    setTimeout(() => this.accept(), 0); // Handlers are attached after construction.
  }

  deliver(message: StreamMessage): void {
    if (!this.closed) this.onmessage?.({ data: JSON.stringify(message) });
  }

  /** The server ends the connection. */
  drop(code: number): void {
    if (this.closed) return;
    this.close();
    this.onclose?.({ code });
  }

  close(): void {
    this.closed = true;
    this.run?.sockets.delete(this);
  }

  private accept(): void {
    if (this.closed) return;
    if (!this.run) return this.drop(this.refusal);
    const { run } = this;
    run.sockets.add(this);
    this.onopen?.({});
    const latest = run.frames.at(-1);
    if (latest) this.deliver({ v: 2, type: "frame", data: latest });
    if (run.info.state === "running") return run.play();
    this.deliver({ v: 2, type: "finished", data: run.info });
    this.drop(1000);
  }
}

export class MockBackend {
  private readonly runs = new Map<string, MockRun>();
  offline = false;

  constructor(now = Date.now()) {
    SCENARIOS.forEach((scenario, i) => this.add(spec(scenario, i + 1, LIVE_HORIZON), now - i * 1000));
    this.add(spec("balanced", 9, 180), now - 3_600_000).runToEnd();
  }

  fetch: Fetch = async (url, init) => {
    if (this.offline) throw new TypeError("mock network down");
    const { pathname, searchParams } = new URL(url);
    const [root, runId, leaf] = pathname.replace("/api/v2/", "").split("/");
    const post = init?.method === "POST";
    if (root === "comparisons") return error(503, "unavailable", "Comparisons need finished runs from the real backend");
    if (!runId) {
      return json([...this.runs.values()].map(r => r.info).sort((a, b) => (a.started_at < b.started_at ? 1 : -1)));
    }
    const run = this.runs.get(runId);
    if (!run) return error(404, "unknown_run", "No such run");
    if (leaf === undefined) return json(run.info);
    if (leaf === "map") return json(buildMap());
    if (leaf === "events") {
      return post ? this.submit(run, JSON.parse(String(init!.body))) : json(run.frames.at(-1)?.events ?? []);
    }
    if (leaf === "snapshot") {
      const tick = searchParams.get("tick");
      const frame = tick === null ? run.frames.at(-1) : run.frames[Number(tick)];
      return frame ? json(frame) : error(404, "missing_tick", "No such tick");
    }
    const from = Number(searchParams.get("from_tick") ?? 0);
    return json(run.frames.slice(from, from + Number(searchParams.get("limit") ?? 60)));
  };

  openSocket: OpenSocket = url => {
    if (this.offline) return new MockSocket(undefined, 1006);
    return new MockSocket(this.runs.get(new URL(url).pathname.split("/").at(-2)!));
  };

  faults(runId: string): Faults {
    return this.runs.get(runId)!.faults;
  }

  /** Cut every stream of a run, as a crash (1006) or slow-consumer close (1013) would. */
  drop(runId: string, code = 1006): void {
    for (const socket of [...this.runs.get(runId)!.sockets]) socket.drop(code);
  }

  stop(): void {
    for (const run of this.runs.values()) run.stop();
  }

  private add(s: Spec, startedAt: number): MockRun {
    const run = new MockRun(s, startedAt);
    this.runs.set(s.run_id, run);
    return run;
  }

  private submit(run: MockRun, request: Request): Response {
    const { horizon } = run.info.spec;
    const known = run.requests.get(request.event_id);
    if (run.info.state !== "running") return error(409, "inactive_run", "The run has ended");
    if (known === undefined) {
      if (!(request.at < request.end && request.end <= horizon)
        || (request.kind === "ambulance") !== (request.vehicle_id !== null)) {
        return error(422, "invalid_request", "Check the event times and vehicle");
      }
      if (request.at < (run.frames.at(-1)?.tick ?? -1) + 2) return error(409, "late_event", "Request arrived too late");
      run.submit(request);
    } else if (known !== JSON.stringify(request)) {
      return error(409, "duplicate_id", "Another event already uses this ID");
    }
    return json({ run_id: run.info.spec.run_id, event_id: request.event_id, state: "queued" }, 202);
  }
}

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const error = (status: number, code: ApiError["code"], detail: string) => json({ code, detail }, status);

function spec(scenario: Scenario, n: number, horizon: number): Spec {
  const event = { junction_id: "J01", at: 45 };
  const schedule: Request[] = scenario === "ambulance"
    ? [{ ...event, event_id: "amb1", kind: "ambulance", end: 180, lane_id: "J01.E.in.1", vehicle_id: "em1" }]
    : scenario === "blockage"
      ? [{ ...event, event_id: "block1", kind: "blockage", end: 105, lane_id: "J01.N.in.1", vehicle_id: null }] : [];
  return {
    run_id: `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`, scenario, policy: "adaptive_v2",
    seed: 42, horizon, network_id: "single", demand_id: `${scenario}_42`, schedule,
  };
}
