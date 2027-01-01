// Wording for contract values. Every status pairs a tone with text, never color alone.
import type { Event, Plan, Policy, Road, RunInfo, Scenario, Status } from "../../shared/types";
import type { LiveState } from "../data/live";

export type Tone = "good" | "warning" | "critical" | "neutral";
export interface Label { text: string; tone: Tone }

export const POLICY: Record<Policy, string> = {
  fixed: "Fixed timing", adaptive_v1: "Adaptive V1", adaptive_v2: "Adaptive V2",
};
export const SCENARIO: Record<Scenario, string> = {
  low: "Low traffic", balanced: "Balanced traffic", uneven: "Uneven traffic",
  ambulance: "Ambulance", blockage: "Lane closure",
};
export const ROAD: Record<Road, string> = { N: "North", E: "East", S: "South", W: "West" };
export const HEALTH: Record<Status["health"], Label> = {
  ok: { text: "Healthy", tone: "good" },
  warming: { text: "Starting up", tone: "neutral" },
  stale: { text: "Readings out of date", tone: "warning" },
  timeout: { text: "Messages delayed", tone: "warning" },
  offline: { text: "Offline", tone: "critical" },
};
const HEALTH_ORDER: Status["health"][] = ["offline", "timeout", "stale", "warming", "ok"];

/** Accidents and closures are one kind in the contract (§6). This page marks accidents in the ID. */
export const eventKind = ({ kind, event_id }: Pick<Event, "kind" | "event_id">): string =>
  kind === "ambulance" ? "Ambulance" : event_id.startsWith("accident_") ? "Accident" : "Lane closure";
export const EVENT_STATE: Record<Event["state"], Label> = {
  scheduled: { text: "Scheduled", tone: "neutral" },
  active: { text: "Active", tone: "warning" },
  passed: { text: "Passed", tone: "good" },
  cleared: { text: "Cleared", tone: "good" },
  rejected: { text: "Rejected", tone: "critical" },
  expired: { text: "Expired", tone: "critical" },
};
const REASON: Record<string, string> = {
  late_event: "The request arrived too late",
  invalid_route: "The vehicle does not use this lane",
  already_passed: "The vehicle had already passed",
  overlap: "The lane was already closed",
};
/** Engines may send reasons this list does not know. Show those as sent. */
export const reasonText = (reason: string | null): string => (reason ? REASON[reason] ?? reason : "");

export const worstHealth = (statuses: Status[]): Label | null => {
  const worst = HEALTH_ORDER.find(h => statuses.some(s => s.health === h));
  return worst ? HEALTH[worst] : null;
};

/** Simulated seconds as m:ss. */
export const clock = (seconds: number): string =>
  `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

export function laneName(laneId: string): string {
  const [, road, direction, index] = laneId.split(".");
  const side = ["right", "middle", "left"][Number(index)];
  return `${ROAD[road as Road]} ${direction === "in" ? "approach" : "exit"}, ${side} lane`;
}

export function phaseText(plan: Plan): string {
  if (plan.state === "red") return "All directions red";
  return `${roadOf(plan.phase!)} ${plan.state}`;
}

export const roadOf = (phase: string): string => ROAD[phase.slice(-1) as Road];

/** Why the junction entered its present state (§3, §5). */
export const CAUSE: Record<Plan["cause"], string> = {
  startup: "Starting with every signal red",
  start: "Chosen by the controller",
  deadline: "Its green time ran out",
  end: "The controller ended it",
  ineligible: "A lane closed or its exit filled up",
  stale: "Sensor readings were out of date",
  fault: "Safety stop after a control fault",
  clearance: "Clearing the junction before the next green",
};

export function runName({ spec, state, started_at }: RunInfo): string {
  const time = new Date(started_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return `${SCENARIO[spec.scenario]}, ${POLICY[spec.policy]}, ${state} (${time})`;
}

export function connectionLabel(state: LiveState): Label {
  if (state.stale) return { text: "No new data", tone: "warning" };
  switch (state.connection) {
    case "live": return { text: "Live", tone: "good" };
    case "idle": return { text: "No run selected", tone: "neutral" };
    case "connecting": return { text: "Connecting", tone: "neutral" };
    case "disconnected": return { text: "Disconnected", tone: "critical" };
    case "unknown_run": return { text: "Run not found", tone: "critical" };
    case "ended": return state.run?.state === "failed"
      ? { text: "Run failed", tone: "critical" } : { text: "Run finished", tone: "neutral" };
  }
}

/** Shown above every page when what is on screen may not be what is happening. */
export function notice(state: LiveState): Label | null {
  const shown = state.frame ? ` Showing ${clock(state.frame.time_s)}, the last update received.` : "";
  if (state.stale) return { tone: "warning", text: `The run has sent no new data for five seconds.${shown}` };
  if (state.run?.state === "failed") {
    return { tone: "critical", text: `The run failed${state.run.reason ? `: ${state.run.reason}` : ""}.${shown}` };
  }
  // Also while reconnecting, so the notice does not blink between attempts.
  if (state.connection === "disconnected" || (state.connection === "connecting" && state.counts.reconnect > 0)) {
    return { tone: "critical", text: `${state.error ?? "The live connection was lost"}. Reconnecting.${shown}` };
  }
  return null;
}
