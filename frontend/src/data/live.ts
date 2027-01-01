// Follows one run over REST and WebSocket (CONTRACT.md §8) and exposes a single immutable state.
import type { Frame, Map as NetworkMap, RunInfo, StreamMessage } from "../../shared/types";
import { API_ORIGIN, ApiFailure, type ApiClient } from "./api";
import { fitsMap, isStreamMessage } from "./validate";

export const RETRY_MS = [1000, 2000, 4000, 8000];
export const STALE_MS = 5000;

/** The part of WebSocket in use, so the mock can stand in for it. */
export interface Socket {
  onopen: ((event: any) => void) | null;
  onmessage: ((event: any) => void) | null;
  onclose: ((event: any) => void) | null;
  close(): void;
}
export type OpenSocket = (url: string) => Socket;

export interface LiveState {
  runId: string | null;
  run: RunInfo | null;
  map: NetworkMap | null;
  frame: Frame | null;
  /** Set only when exactly one tick older than `frame`, so positions may be interpolated. */
  previous: Frame | null;
  connection: "idle" | "connecting" | "live" | "disconnected" | "ended" | "unknown_run";
  /** Running, but no new tick for five seconds. Heartbeats do not clear this. */
  stale: boolean;
  error: string | null;
  /** Messages handled defensively since this run was selected. */
  counts: { duplicate: number; gap: number; foreign: number; invalid: number; reconnect: number };
}

const empty = (runId: string | null): LiveState => ({
  runId, run: null, map: null, frame: null, previous: null,
  connection: runId === null ? "idle" : "connecting", stale: false, error: null,
  counts: { duplicate: 0, gap: 0, foreign: 0, invalid: 0, reconnect: 0 },
});

type Timer = ReturnType<typeof setTimeout>;

export class LiveClient {
  private state = empty(null);
  private readonly listeners = new Set<() => void>();
  private socket: Socket | null = null;
  private retryTimer: Timer | undefined;
  private staleTimer: Timer | undefined;
  private attempt = 0;
  /** Bumped on every run change. Async work from an older selection compares and gives up. */
  private selection = 0;
  /** Non-null while a snapshot is being fetched. Holds messages that arrive meanwhile. */
  private held: StreamMessage[] | null = null;

  constructor(
    private readonly api: ApiClient,
    private readonly open: OpenSocket = url => new WebSocket(url),
    private readonly origin = API_ORIGIN.replace(/^http/, "ws"),
  ) {}

  getState = (): LiveState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  select(runId: string | null): void {
    this.stop();
    this.attempt = 0;
    this.state = empty(runId);
    this.emit();
    if (runId !== null) void this.start(runId, this.selection);
  }

  /** Stop all activity and keep the last state readable. */
  stop(): void {
    this.selection++;
    clearTimeout(this.retryTimer);
    clearTimeout(this.staleTimer);
    this.closeSocket();
  }

  private async start(runId: string, selection: number): Promise<void> {
    try {
      const [run, map] = await Promise.all([this.api.run(runId), this.api.map(runId)]);
      if (selection !== this.selection) return;
      this.set({ run, map });
      this.connect(runId);
    } catch (error) {
      if (selection !== this.selection) return;
      if (error instanceof ApiFailure && error.code === "unknown_run") {
        this.set({ connection: "unknown_run", error: error.message });
      } else {
        this.retry(() => void this.start(runId, selection), error instanceof Error ? error.message : String(error));
      }
    }
  }

  private connect(runId: string): void {
    const socket = this.open(`${this.origin}/api/v2/runs/${encodeURIComponent(runId)}/stream`);
    this.socket = socket;
    const current = () => this.socket === socket;
    socket.onopen = () => {
      if (!current()) return;
      this.set({ connection: "live", error: null });
      this.watchProgress();
    };
    socket.onmessage = event => {
      if (current()) this.receive(event.data);
    };
    socket.onclose = event => {
      if (!current()) return;
      this.closeSocket();
      if (this.state.connection === "ended") return;
      clearTimeout(this.staleTimer);
      if (event.code === 4404) {
        this.set({ connection: "unknown_run", stale: false, error: "The server does not know this run" });
        return;
      }
      this.retry(() => this.connect(runId), event.code === 1013
        ? "The browser fell behind the stream" : "The live connection was lost");
    };
  }

  private retry(action: () => void, error: string): void {
    const delay = RETRY_MS[Math.min(this.attempt++, RETRY_MS.length - 1)];
    this.set({ connection: "disconnected", stale: false, error });
    this.retryTimer = setTimeout(() => {
      this.count("reconnect");
      this.set({ connection: "connecting" });
      action();
    }, delay);
  }

  private receive(raw: unknown): void {
    let message: unknown;
    try {
      message = JSON.parse(String(raw));
    } catch {
      return this.count("invalid");
    }
    if (!isStreamMessage(message)) return this.count("invalid");
    if (runOf(message) !== this.state.runId) return this.count("foreign");
    if (message.type === "frame" && !fitsMap(message.data, this.state.map!)) return this.count("invalid");
    this.attempt = 0;
    if (this.held) this.held.push(message);
    else this.handle(message);
  }

  private handle(message: StreamMessage): void {
    const last = this.state.frame?.tick ?? null;
    if (message.type === "finished") {
      clearTimeout(this.staleTimer);
      this.set({ run: message.data, connection: "ended", stale: false, error: null });
    } else if (message.type === "heartbeat") {
      // Alive but not progress. A newer committed tick here means its frame never reached us.
      if (message.last_tick !== null && message.last_tick > (last ?? -1)) void this.resync([]);
    } else if (last === null || message.data.tick === last + 1) {
      this.accept(message.data);
    } else if (message.data.tick <= last) {
      this.count("duplicate");
    } else {
      void this.resync([message]);
    }
  }

  private async resync(held: StreamMessage[]): Promise<void> {
    const { selection } = this;
    this.held = held;
    this.count("gap");
    const snapshot = await this.api.snapshot(this.state.runId!).catch(() => null);
    // A closed socket clears `held`; its replacement starts again from the latest frame.
    if (selection !== this.selection || this.held !== held) return;
    this.held = null;
    if (snapshot && fitsMap(snapshot, this.state.map!)) this.accept(snapshot);
    for (const message of held) {
      // Frames are complete snapshots, so anything newer is usable even if the fetch failed.
      if (message.type === "frame") this.accept(message.data);
      else if (message.type === "finished") this.handle(message);
    }
  }

  private accept(frame: Frame): void {
    const last = this.state.frame;
    if (last && frame.tick <= last.tick) return;
    this.set({ frame, previous: last?.tick === frame.tick - 1 ? last : null, stale: false });
    this.watchProgress();
  }

  private watchProgress(): void {
    clearTimeout(this.staleTimer);
    if (this.state.run?.state !== "running") return;
    this.staleTimer = setTimeout(() => this.set({ stale: true }), STALE_MS);
  }

  private closeSocket(): void {
    const socket = this.socket;
    this.socket = null;
    this.held = null;
    socket?.close();
  }

  private count(key: keyof LiveState["counts"]): void {
    this.set({ counts: { ...this.state.counts, [key]: this.state.counts[key] + 1 } });
  }

  private set(change: Partial<LiveState>): void {
    this.state = { ...this.state, ...change };
    this.emit();
  }

  private emit(): void {
    for (const listener of this.listeners) listener();
  }
}

const runOf = (m: StreamMessage) =>
  m.type === "heartbeat" ? m.run_id : m.type === "frame" ? m.data.run_id : m.data.spec.run_id;
