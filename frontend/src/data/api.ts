import type {
  ApiError, Comparison, Event, Frame, Map as NetworkMap, Receipt, Request, RunInfo,
} from "../../shared/types";
import {
  isComparison, isEventList, isFrame, isMap, isReceipt, isRunInfo, isRunList,
} from "./validate";

export const API_ORIGIN = "http://127.0.0.1:8000";
const PREFIX = "/api/v2";
const TIMEOUT_MS = 5000;
/** The server checks every frame of every run first: about 1.5 s for each 180-tick run. */
const COMPARE_TIMEOUT_MS = 120_000;

const CODES: ApiError["code"][] = [
  "unknown_run", "missing_tick", "inactive_run", "late_event", "duplicate_id", "incompatible_runs",
  "invalid_request", "unavailable",
];

/** Every failed call rejects with this. `bad_response` means the server broke the contract. */
export class ApiFailure extends Error {
  constructor(readonly code: ApiError["code"] | "bad_response", detail: string, readonly status = 0) {
    super(detail);
    this.name = "ApiFailure";
  }
}

export type Fetch = (url: string, init?: RequestInit) => Promise<Response>;

export class ApiClient {
  constructor(
    private readonly fetch: Fetch = (url, init) => globalThis.fetch(url, init),
    private readonly origin = API_ORIGIN,
  ) {}

  runs(): Promise<RunInfo[]> {
    return this.call("/runs", isRunList);
  }

  async run(runId: string): Promise<RunInfo> {
    const info = await this.call(path(runId), isRunInfo);
    return own(info, info.spec.run_id, runId);
  }

  map(runId: string): Promise<NetworkMap> {
    return this.call(path(runId, "map"), isMap);
  }

  async snapshot(runId: string, tick?: number): Promise<Frame> {
    const query = tick === undefined ? "" : `?tick=${tick}`;
    const frame = await this.call(path(runId, "snapshot") + query, isFrame);
    return own(frame, frame.run_id, runId);
  }

  async history(runId: string, fromTick = 0, limit = 60): Promise<Frame[]> {
    const frames = await this.call(
      `${path(runId, "history")}?from_tick=${fromTick}&limit=${limit}`,
      (v): v is Frame[] => Array.isArray(v) && v.every(isFrame),
    );
    return own(frames, frames.every(f => f.run_id === runId) ? runId : "", runId);
  }

  events(runId: string): Promise<Event[]> {
    return this.call(path(runId, "events"), isEventList);
  }

  /** Acceptance is provisional. Safe to repeat with an identical request (§8). */
  async submit(runId: string, request: Request): Promise<Receipt> {
    const receipt = await this.call(path(runId, "events"), isReceipt, request);
    return own(receipt, receipt.event_id === request.event_id ? receipt.run_id : "", runId);
  }

  compare(runIds: string[]): Promise<Comparison> {
    return this.call("/comparisons", isComparison, { run_ids: runIds }, COMPARE_TIMEOUT_MS);
  }

  private async call<T>(route: string, valid: (v: unknown) => v is T, body?: unknown, timeout = TIMEOUT_MS): Promise<T> {
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), timeout);
    try {
      let response: Response;
      let data: unknown;
      try {
        response = await this.fetch(this.origin + PREFIX + route, {
          signal: abort.signal,
          ...(body === undefined ? {} : {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
          }),
        });
        data = await response.json().catch(error => {
          if (abort.signal.aborted) throw error;
          return undefined; // Not JSON. Classified below.
        });
      } catch {
        throw new ApiFailure("unavailable", abort.signal.aborted
          ? "The server took too long to answer" : "The server cannot be reached");
      }
      if (!response.ok) throw failure(response.status, data);
      if (!valid(data)) throw new ApiFailure("bad_response", `Unexpected data from ${route}`, response.status);
      return data;
    } finally {
      clearTimeout(timer);
    }
  }
}

const path = (runId: string, leaf?: string) =>
  `/runs/${encodeURIComponent(runId)}${leaf ? `/${leaf}` : ""}`;

function own<T>(value: T, actual: string, expected: string): T {
  if (actual !== expected) throw new ApiFailure("bad_response", "The answer belongs to another request");
  return value;
}

function failure(status: number, data: unknown): ApiFailure {
  const { code, detail } = (data ?? {}) as Partial<ApiError>;
  if (CODES.includes(code!) && typeof detail === "string") return new ApiFailure(code!, detail, status);
  // FastAPI's built-in errors and proxies do not use the contract's error shape.
  return new ApiFailure(status === 422 ? "invalid_request" : status >= 500 ? "unavailable" : "bad_response",
    `The server answered ${status}`, status);
}
