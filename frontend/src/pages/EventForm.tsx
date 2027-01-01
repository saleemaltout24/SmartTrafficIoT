import { useState, type FormEvent } from "react";
import type { Map as NetworkMap } from "../../shared/types";
import { laneName } from "../app/describe";
import { approaching, buildRequest, progress, unavailable, type Choice, type Requests } from "../app/requests";
import { Panel, StatusMark } from "../app/ui";
import type { LiveState } from "../data/live";

const CHOICES: [Choice, string][] = [["ambulance", "Ambulance"], ["accident", "Accident"], ["closure", "Lane closure"]];
const DELAYS: [number, string][] = [[0, "As soon as possible"], [15, "In 15 seconds"], [30, "In 30 seconds"], [60, "In 1 minute"]];
const DURATIONS: [number, string][] = [[30, "30 seconds"], [60, "1 minute"], [120, "2 minutes"], [300, "5 minutes"]];
const ACTION: Record<Choice, string> = {
  ambulance: "Request priority", accident: "Report accident", closure: "Close lane",
};

export function EventForm({ state, map, requests }: { state: LiveState; map: NetworkMap; requests: Requests }) {
  const [choice, setChoice] = useState<Choice>("closure");
  const [lane, setLane] = useState("");
  const [vehicle, setVehicle] = useState("");
  const [delay, setDelay] = useState(0);
  const [duration, setDuration] = useState(60);
  const [problem, setProblem] = useState<string | null>(null);

  const { frame, run } = state;
  const ambulances = frame ? approaching(frame) : [];
  // The chosen ambulance may pass while the form is open; fall back to one that is still coming.
  const chosen = ambulances.find(a => a.vehicleId === vehicle) ?? ambulances[0];
  const reason = unavailable(state)
    ?? (choice === "ambulance" && !chosen ? "No ambulance is approaching that still needs a request." : null);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (reason || !frame || !run) return;
    const target = choice === "ambulance" ? chosen.vehicleId : lane;
    const made = buildRequest({ choice, target, delay: choice === "ambulance" ? 0 : delay, duration },
      frame, run.spec.horizon, Date.now().toString(36));
    setProblem(typeof made === "string" ? made : null);
    if (typeof made !== "string") requests.send(made);
  };

  return (
    <Panel title="Add an event">
      <form className="event-form" onSubmit={submit} onChange={() => setProblem(null)}>
        <fieldset className="choices">
          <legend>Type</legend>
          {CHOICES.map(([value, name]) => (
            <label key={value}>
              <input type="radio" name="choice" value={value} checked={choice === value} onChange={() => setChoice(value)} />{name}
            </label>
          ))}
        </fieldset>
        {choice === "ambulance" ? (
          chosen && <label>Ambulance
            <select value={chosen.vehicleId} onChange={e => setVehicle(e.target.value)}>
              {ambulances.map(a => <option key={a.vehicleId} value={a.vehicleId}>{a.vehicleId}, {laneName(a.laneId)}</option>)}
            </select>
          </label>
        ) : <>
          <label>Lane
            <select value={lane} onChange={e => setLane(e.target.value)}>
              <option value="">Choose a lane</option>
              {map.junctions.flatMap(j => (["in", "out"] as const).map(side => (
                <optgroup key={j.id + side} label={`${j.id} ${side === "in" ? "approaches" : "exits"}`}>
                  {j.lanes.filter(l => l.id.includes(`.${side}.`)).map(l => <option key={l.id} value={l.id}>{laneName(l.id)}</option>)}
                </optgroup>
              )))}
            </select>
          </label>
          <label>Starts
            <select value={delay} onChange={e => setDelay(Number(e.target.value))}>
              {DELAYS.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
            </select>
          </label>
        </>}
        <label>{choice === "ambulance" ? "Give priority for at most" : "Lasts"}
          <select value={duration} onChange={e => setDuration(Number(e.target.value))}>
            {DURATIONS.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </label>
        {(reason ?? problem) && <p className="form-note" role="alert">{reason ?? problem}</p>}
        <button className="primary" disabled={reason !== null}>{ACTION[choice]}</button>
        <p className="hint">Adding an event leaves this run out of policy comparisons.</p>
      </form>
      {requests.sent.length > 0 && (
        <ul className="sent" aria-label="Your requests" aria-live="polite">
          {requests.sent.map(s => {
            const { detail, ...label } = progress(s, frame);
            const [kind] = s.request.event_id.split("_");
            return (
              <li key={s.request.event_id}>
                <strong>{CHOICES.find(([value]) => value === kind)?.[1]}</strong> {laneName(s.request.lane_id)}
                <div><StatusMark {...label} /> <span className="hint">{detail}</span></div>
                {s.phase === "unsure" && label.text === "Not confirmed" && (
                  <button onClick={() => requests.send(s.request)}>Send again</button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}
