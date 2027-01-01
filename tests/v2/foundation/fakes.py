"""Scripted test doubles with autospec signatures and mock_calls. No timing policy."""
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import create_autospec

from v2.shared import ports
from v2.shared.validation import validate


def fixture(name):
    root = Path(__file__).resolve().parents[1] / "fixtures"
    return json.loads((root / f"{name}.json").read_text())


def mock(port):
    return create_autospec(port, instance=True, spec_set=True)


def Engine():
    engine = mock(ports.Engine)
    engine.reset.return_value = fixture("map")
    engine.events.side_effect = lambda tick, due: deepcopy(due)
    frames = fixture("frames")

    def replay(tick, plans):
        frame = deepcopy(frames[tick])
        return dict(confirmed=deepcopy(plans), **{k: frame[k] for k in
                    ("observations", "vehicles", "outcomes", "events")})

    engine.step.side_effect = replay
    return engine


def Controller(policy, junction):
    controller = mock(ports.Controller)
    commands = {x["tick"]: x for x in fixture("commands")}
    controller.decide.side_effect = lambda tick, observation, status, events: deepcopy(commands.get(tick))
    return controller


def Actuator(junction, run_id):
    actuator = mock(ports.Actuator)
    trace = fixture("frames")
    actuator.advance.side_effect = lambda tick, enabled, fresh, eligible, command: deepcopy(
        trace[tick]["statuses"][0]["plan"])
    return actuator


def Bus():
    bus = mock(ports.Bus)
    queue = []
    bus.health.return_value = (True, 0)

    def publish(topic, payload):
        if not validate(topic, payload):
            raise ValueError("invalid MQTT")
        queue.append((topic, deepcopy(payload)))

    def drain():
        batch = queue.copy()
        queue.clear()
        return batch

    bus.publish.side_effect = publish
    bus.drain.side_effect = drain
    return bus


def Store(path):
    store = mock(ports.Store)
    rows = {}
    store.write.side_effect = lambda frame: rows.update({frame["run_id"]: deepcopy(frame)})
    store.latest.side_effect = lambda run_id: deepcopy(rows.get(run_id))
    return store


def Api():
    api = mock(ports.Api)
    api.drain.return_value = []
    return api
