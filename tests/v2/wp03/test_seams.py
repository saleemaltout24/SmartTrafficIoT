import unittest

from tests.v2.foundation import fakes
from v2.shared import config, ports


class IoTSeams(unittest.TestCase):
    def test_echo_and_outage_without_controller(self):
        bus = fakes.Bus()
        cmd = fakes.fixture("commands")[0]
        topic = config.topic(cmd["run_id"], cmd["junction_id"], "command")
        bus.publish(topic, cmd)
        self.assertEqual(bus.drain(), [(topic, cmd)])
        self.assertEqual(bus.drain(), [])
        with self.assertRaises(ValueError):
            bus.publish(topic, dict(cmd, epoch=False))
        bus.health.side_effect = [(True, 0), (False, 1), (True, 1)]
        self.assertNotEqual(bus.health(), bus.health())
        self.assertEqual(bus.health(), (True, 1))

    def test_scripted_actuator(self):
        j = fakes.fixture("map")["junctions"][0]
        actuator = fakes.Actuator(j, fakes.fixture("spec")["run_id"])
        self.assertIsInstance(actuator, ports.Actuator)
        with self.assertRaises(TypeError):
            actuator.advance(0)
        self.assertEqual(actuator.advance(0, True, False, [], None)["signals"], "r"*12)
