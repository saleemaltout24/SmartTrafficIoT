import unittest

from tests.v2.foundation import fakes
from v2.shared import config, types
from v2.shared.validation import matches, validate


class SimulationSeams(unittest.TestCase):
    def test_replay_without_broker(self):
        engine = fakes.Engine()
        spec = fakes.fixture("spec")
        self.assertTrue(matches(engine.reset(spec), types.Map))
        event = fakes.fixture("events")[0]
        self.assertEqual(engine.events(0, [event]), [event])
        frames = fakes.fixture("frames")
        for frame in frames:
            result = engine.step(frame["tick"], [frame["statuses"][0]["plan"]])
            self.assertTrue(matches(result, types.Result))
            self.assertTrue(validate(config.topic(spec["run_id"], "J01", "sensors"),
                                     result["observations"][0]))
        self.assertEqual(engine.step.call_count, len(frames))
        engine.red()
        engine.close()
