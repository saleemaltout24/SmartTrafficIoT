import unittest

from tests.v2.foundation import fakes
from v2.shared import ports
from v2.shared.config import topic
from v2.shared.validation import eligible, live_command


class CoordinatorSeams(unittest.TestCase):
    def test_one_recorded_decision(self):
        spec = fakes.fixture("spec")
        run = spec["run_id"]
        engine, bus, store, api = fakes.Engine(), fakes.Bus(), fakes.Store(":memory:"), fakes.Api()
        for instance, port in [(engine, ports.Engine), (bus, ports.Bus),
                               (store, ports.Store), (api, ports.Api)]:
            self.assertIsInstance(instance, port)
        network = engine.reset(spec)
        j = network["junctions"][0]
        bus.start(run, network)
        previous = fakes.fixture("frames")[1]
        obs, status = previous["observations"][0], previous["statuses"][0]
        bus.publish(topic(run, j["id"], "sensors"), obs)
        _, reading = bus.drain()[0]
        controller = fakes.Controller(spec["policy"], j)
        cmd = controller.decide(2, reading, status, [])
        bus.publish(topic(run, j["id"], "command"), cmd)
        _, echo = bus.drain()[0]
        self.assertTrue(live_command(echo, run, 2, status["plan"]))
        plan = fakes.Actuator(j, run).advance(2, True, True, eligible(j, obs, []), echo)
        result = engine.step(2, [plan])
        frame = fakes.fixture("frames")[2]
        self.assertEqual(result["confirmed"], [frame["statuses"][0]["plan"]])
        store.write(frame)
        api.committed(store.latest(run))
        api.committed.assert_called_once_with(frame)
        engine.step.assert_called_once_with(2, [plan])
