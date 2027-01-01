"""Regenerate synthetic examples. map.json comes exclusively from sumo_smoke."""
import json
from pathlib import Path

from v2.shared import config as c

ROOT = Path(__file__).resolve().parents[1] / "fixtures"
RUN = "12345678-1234-4234-8234-123456789abc"
J = "J01"


def header(t):
    return dict(v=2, run_id=RUN, junction_id=J, tick=t)


def command(t, action, epoch, road="N"):
    return dict(**header(t), command_id=f"{J}_{t}", epoch=epoch, action=action,
                phase=f"{J}.P{road}", duration_s=10 if action == "start" else 0)


def example_frame(t):
    # An explicit trace, not an implementation of the actuator.
    trace = [
        (0, "red", None, 2, "startup", "r"*12),
        (2, "green", "J01.PN", 12, "start", "GGG"+"r"*9),
        (12, "yellow", "J01.PN", 15, "end", "yyy"+"r"*9),
        (15, "red", None, 17, "clearance", "r"*12),
        (17, "green", "J01.PE", 27, "start", "rrrGGG"+"r"*6),
    ]
    epoch = max(i for i, row in enumerate(trace) if row[0] <= t)
    since, state, phase, until, cause, signals = trace[epoch]
    plan = dict(junction_id=J, epoch=epoch, state=state, phase=phase, since=since,
                until=until, signals=signals, cause=cause,
                ack_id=f"{J}_{t}" if t in (2, 12, 17) else None)
    status = dict(**header(t), plan=plan, health="ok" if t else "warming")
    samples, vehicles, outcomes = [], [], []
    for lane in sorted(a for _, a, _ in c.links(J)):
        north = lane == "J01.N.in.1"
        east = lane == "J01.E.in.1" and t >= 10
        occupied = (north and t < 2) or east
        samples.append(dict(lane_id=lane, queue=int(occupied), count=int(occupied),
                            speed_mps=0, wait_s=(t+1 if north else t-9) if occupied else 0,
                            exit_free_m=80))
        if north or east:
            wait = min(t+1, 2) if north else t-9
            car = "carN" if north else "carE"
            start = 0 if north else 10
            outcomes.append(dict(id=car, kind="normal", origin=lane[4], junction_id=J,
                                 scheduled=start, entered=start, passed=3 if north and t>=2 else None,
                                 arrived=12 if north and t>=11 else None, wait_s=wait))
            if east or t < 11:
                current = lane if occupied else ("J01.S.out.1" if t >= 5 else None)
                vehicles.append(dict(id=car, kind="normal", x=-4.8 if north else 14,
                                     y=(14-max(0,t-1)*12 if north else 4.8),
                                     heading_deg=180 if north else 270, speed_mps=0 if occupied else 12,
                                     lane_id=current, wait_s=wait))
    return dict(v=2, run_id=RUN, tick=t, time_s=t+1, committed_at=f"2027-01-01T00:00:{t+1:02}.000Z",
                statuses=[status], observations=[dict(**header(t), samples=samples)],
                vehicles=vehicles, outcomes=outcomes, events=[])


def examples():
    frames = [example_frame(t) for t in range(18)]
    spec = dict(run_id=RUN, scenario="balanced", policy="adaptive_v2", seed=42,
                horizon=18, network_id="single", demand_id="balanced_42", schedule=[])
    info = dict(spec=spec, state="finished", started_at="2027-01-01T00:00:00.000Z",
                ended_at=frames[-1]["committed_at"], reason=None, revision="synthetic",
                sumo_version=c.SUMO_VERSION, input_hash="0"*64)
    commands = [command(2, "start", 0), command(12, "end", 1), command(17, "start", 3, "E")]
    events = []
    for kind, lane, car, end in [("ambulance", "E", "em1", 180), ("blockage", "N", None, 105)]:
        req = dict(event_id="amb1" if car else "block1", junction_id=J, kind=kind,
                   at=45, end=end, lane_id=f"J01.{lane}.in.1", vehicle_id=car)
        for state, activated, resolved, reason in [
            ("scheduled", None, None, None), ("active", 45, None, None),
            ("passed" if car else "cleared", 45, 62 if car else end, None),
            ("rejected", None, 45, "invalid_route" if car else "overlap"),
        ]:
            events.append(dict(**req, state=state, activated=activated, resolved=resolved, reason=reason))
    events.append(dict(events[1], state="expired", resolved=180))
    ws = [dict(v=2, type="frame", data=frames[t]) for t in (0, 0, 2)]
    ws.extend([dict(v=2, type="heartbeat", run_id=RUN, last_tick=2),
               dict(v=2, type="frame", data=frames[-1]), dict(v=2, type="finished", data=info)])
    rows = [dict(run_id=RUN[:-1]+suffix, seed=42, policy=p, scheduled=2, inserted=2, passed=1,
                 arrived=1, unfinished=1, pending=0, throughput_per_min=60/18, mean_travel_s=12,
                 mean_wait_s=2, unfinished_wait_s=8, mean_queue=10/18, max_queue=1,
                 road_wait_s=dict(N=2, E=8, S=None, W=None), fairness_gap_s=6, wasted_green_s=9,
                 ambulance_delay_s=None, normal_wait_s=5, recovery_s=None)
            for suffix, p in zip("abc", c.POLICIES)]
    bad = [dict(reason=reason, payload=dict(commands[0], **mutation)) for reason, mutation in [
        ("scope", dict(phase="J02.PN")), ("expiry", dict(tick=1, command_id="J01_1")),
        ("id", dict(command_id="J01_1")), ("shape", dict(extra=True)), ("enum", dict(action="skip"))]]
    bad.append(dict(reason="conflict", payload=dict(frames[2]["statuses"][0],
                    plan=dict(frames[2]["statuses"][0]["plan"], signals="GGGGrrrrrrrr"))))
    return dict(spec=spec, run=info, frames=frames, commands=commands, events=events, ws=ws,
                comparison=dict(scenario="balanced", seeds=[42], rows=rows), invalid=bad,
                api=dict(receipt=dict(run_id=RUN, event_id="amb1", state="queued"),
                         error=dict(code="late_event", detail="Request arrived too late")),
                scenarios=[dict(policy=p, scheduled=2, inserted=2, passed=1, arrived=1) for p in c.POLICIES],
                faults=[dict(fault=f, expected=expected) for f, expected in
                        [("disconnect","red"), ("generation","red"), ("stale","clearance"),
                         ("readback","failed")]])


def render(data):
    if isinstance(data, list):
        return "[\n  " + ",\n  ".join(json.dumps(row) for row in data) + "\n]\n"
    return json.dumps(data, indent=2) + "\n"


if __name__ == "__main__":
    for name, data in examples().items():
        (ROOT / f"{name}.json").write_text(render(data))
