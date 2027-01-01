// Turning a form into an event request (§6) and following it until the simulation answers.
import { useCallback, useEffect, useRef, useState } from "react";
import type { Event, Frame, Request } from "../../shared/types";
import { ApiFailure, type ApiClient } from "../data/api";
import type { LiveState } from "../data/live";
import { EVENT_STATE, reasonText, clock, type Label } from "./describe";

/** The server accepts latest tick + 2. One more allows for a tick passing on the way. */
const LEAD_TICKS = 3;
/** Ticks after which a queued request should have shown up in a frame. */
const ANSWER_TICKS = 5;
const SHOWN = 4;

export type Choice = "ambulance" | "accident" | "closure";
export interface Draft { choice: Choice; target: string; delay: number; duration: number }

export interface Approaching { vehicleId: string; laneId: string }

/** Ambulances still before their stop line and not already requested. */
export function approaching(frame: Frame): Approaching[] {
  const taken = new Set(frame.events.filter(e => e.state === "scheduled" || e.state === "active").map(e => e.vehicle_id));
  return frame.vehicles.flatMap(v => (v.kind === "ambulance" && v.lane_id?.includes(".in.") && !taken.has(v.id)
    ? [{ vehicleId: v.id, laneId: v.lane_id }] : []));
}

/** Why a request cannot be made now, or null when it can. */
export function unavailable(state: LiveState): string | null {
  const { run, frame, connection, stale } = state;
  if (run && run.state !== "running") return "This run has ended, so events can no longer be added.";
  if (connection !== "live" || stale || !frame || !run) return "Events can be added once live data is arriving again.";
  if (frame.tick + LEAD_TICKS >= run.spec.horizon) return "This run is about to end, so there is no time for another event.";
  return null;
}

/** A complete request, or a sentence saying what to change. */
export function buildRequest(draft: Draft, frame: Frame, horizon: number, id: string): Request | string {
  const at = frame.tick + LEAD_TICKS + draft.delay;
  if (at >= horizon) return "The run ends before that start time. Choose an earlier start.";
  const end = Math.min(horizon, at + draft.duration);
  if (draft.choice === "ambulance") {
    const found = approaching(frame).find(a => a.vehicleId === draft.target);
    if (!found) return "Choose an ambulance that is still approaching the junction.";
    return {
      event_id: `ambulance_${id}`, junction_id: found.laneId.slice(0, 3), kind: "ambulance", at, end,
      lane_id: found.laneId, vehicle_id: found.vehicleId,
    };
  }
  if (!draft.target) return "Choose a lane.";
  const clash = frame.events.some(e => e.kind === "blockage" && e.lane_id === draft.target
    && (e.state === "scheduled" || e.state === "active") && e.at < end && at < e.end);
  if (clash) return "That lane is already closed or due to close in this period.";
  // The contract has one event for both. The ID keeps the word that was chosen.
  return {
    event_id: `${draft.choice}_${id}`, junction_id: draft.target.slice(0, 3), kind: "blockage", at, end,
    lane_id: draft.target, vehicle_id: null,
  };
}

export interface Sent { request: Request; phase: "sending" | "queued" | "refused" | "unsure"; message: string | null }

/** What to tell the user. The simulation's own record wins over anything the browser assumed. */
export function progress({ request, phase, message }: Sent, frame: Frame | null): Label & { detail: string } {
  const event = frame?.events.find(e => e.event_id === request.event_id);
  if (event) return { ...EVENT_STATE[event.state], detail: outcome(event) };
  if (phase === "sending") return { text: "Sending", tone: "neutral", detail: "" };
  if (phase === "refused") return { text: "Refused", tone: "critical", detail: message ?? "" };
  if (phase === "unsure") return { text: "Not confirmed", tone: "warning", detail: message ?? "" };
  return (frame?.tick ?? 0) > request.at + ANSWER_TICKS
    ? { text: "Not confirmed", tone: "warning", detail: "The server accepted it, but the simulation has not recorded it." }
    : { text: "Queued", tone: "neutral", detail: "Waiting for the simulation." };
}

function outcome(e: Event): string {
  if (e.reason) return `${reasonText(e.reason)}.`;
  if (e.state === "scheduled") return `Starts at ${clock(e.at)}.`;
  if (e.state === "active") return e.kind === "ambulance" ? `Priority until it passes, at most ${clock(e.end)}.` : `Until ${clock(e.end)}.`;
  return e.resolved === null ? "" : `Ended at ${clock(e.resolved)}.`;
}

const REFUSED: Partial<Record<ApiFailure["code"], string>> = {
  late_event: "The start time had already passed. Send a new request.",
  inactive_run: "The run has ended.",
  duplicate_id: "Another event already uses this ID. Send a new request.",
  unknown_run: "The server does not know this run.",
};

export interface Requests { sent: Sent[]; send: (request: Request) => void }

export function useRequests(api: ApiClient, runId: string | null): Requests {
  const [sent, setSent] = useState<Sent[]>([]);
  const current = useRef(runId);
  useEffect(() => {
    current.current = runId;
    setSent([]);
  }, [runId]);

  /** Sending the identical request again is safe, so this also serves as the retry. */
  const send = useCallback((request: Request) => {
    if (runId === null) return;
    const update = (phase: Sent["phase"], message: string | null) => {
      if (current.current !== runId) return;
      setSent(old => [{ request, phase, message }, ...old.filter(s => s.request.event_id !== request.event_id)].slice(0, SHOWN));
    };
    update("sending", null);
    api.submit(runId, request).then(() => update("queued", null), (error: ApiFailure) => {
      // Without a clear answer the request may or may not have arrived.
      if (error.code === "unavailable" || error.code === "bad_response") update("unsure", `${error.message}.`);
      else update("refused", REFUSED[error.code] ?? `${error.message}.`);
    });
  }, [api, runId]);

  return { sent, send };
}
