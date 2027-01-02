import json
import unittest
from unittest.mock import MagicMock, patch

from tests.v2.foundation.fakes import fixture
from v2.iot import Bus
from v2.shared import config as c
from v2.shared import ports

RUN = fixture("spec")["run_id"]
NETWORK = fixture("map")
COMMAND = fixture("commands")[0]
TOPIC = c.topic(RUN, "J01", "command")
OK = MagicMock(is_failure=False)
FAIL = MagicMock(is_failure=True)


def message(payload=COMMAND, topic=TOPIC, retain=False):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return MagicMock(topic=topic, payload=raw, retain=retain)


class Transport(unittest.TestCase):
    def setUp(self):
        patcher = patch("v2.iot.bus.mqtt.Client")
        self.client = patcher.start().return_value
        self.addCleanup(patcher.stop)
        self.client.subscribe.return_value = (0, 1)
        self.client.publish.return_value.rc = 0
        self.bus = Bus()
        with patch.object(Bus, "_run"):
            self.bus.start(RUN, NETWORK)

    def connect(self):
        self.bus._on_connect(self.client, None, None, OK, None)
        self.bus._on_subscribe(self.client, None, 1, [OK, OK], None)

    def receive(self, **kwargs):
        self.bus._on_message(self.client, None, message(**kwargs))
        return self.bus.drain()

    def test_port(self):
        self.assertIsInstance(self.bus, ports.Bus)

    def test_ready_only_after_suback_for_exact_topics(self):
        self.bus._on_connect(self.client, None, None, OK, None)
        self.assertEqual(self.bus.health(), (False, 0))
        self.assertEqual([t for t, _ in self.client.subscribe.call_args.args[0]],
                         [c.topic(RUN, "J01", "sensors"), TOPIC])
        self.bus._on_subscribe(self.client, None, 99, [OK, OK], None)
        self.assertEqual(self.bus.health(), (False, 0))
        self.bus._on_subscribe(self.client, None, 1, [OK, OK], None)
        self.assertEqual(self.bus.health(), (True, 0))

    def test_rejected_subscription(self):
        self.bus._on_connect(self.client, None, None, OK, None)
        self.bus._on_subscribe(self.client, None, 1, [OK, FAIL], None)
        self.assertFalse(self.bus.health()[0])
        self.client.disconnect.assert_called()

    def test_disconnect_fences_queue_and_generation(self):
        self.connect()
        self.bus._on_message(self.client, None, message())
        self.bus._on_disconnect(self.client, None, None, OK, None)
        self.bus._lost()  # the network loop also reports the loss once it returns
        self.assertEqual(self.bus.health(), (False, 1))
        self.assertEqual(self.bus.drain(), [])
        self.connect()
        self.assertEqual(self.bus.health(), (True, 1))

    def test_valid_and_duplicate_messages_pass_through(self):
        self.connect()
        self.bus._on_message(self.client, None, message())
        self.assertEqual(self.receive(), [(TOPIC, COMMAND)] * 2)

    def test_invalid_messages_are_dropped(self):
        self.connect()
        cases = [dict(retain=True), dict(payload=b"{"), dict(payload=b"\xff"),
                 dict(payload=b'{"v":2,"v":2}'), dict(payload=dict(COMMAND, extra=1)),
                 dict(payload=dict(COMMAND, epoch=False)),
                 dict(topic=c.topic(RUN, "J02", "command"))]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(self.receive(**case), [])

    def test_publish_errors(self):
        with self.assertRaises(RuntimeError):
            self.bus.publish(TOPIC, COMMAND)
        self.connect()
        with self.assertRaises(ValueError):
            self.bus.publish(TOPIC, dict(COMMAND, epoch=False))
        other = "87654321-1234-4234-8234-123456789abc"
        with self.assertRaises(ValueError):
            self.bus.publish(c.topic(other, "J01", "command"), dict(COMMAND, run_id=other))
        self.client.publish.return_value.rc = 4
        with self.assertRaises(RuntimeError):
            self.bus.publish(TOPIC, COMMAND)

    def test_backoff_sequence(self):
        self.client.connect.side_effect = OSError("refused")
        delays = []
        self.bus._stop = MagicMock()
        self.bus._stop.is_set.return_value = False
        self.bus._stop.wait.side_effect = lambda d: delays.append(d) or len(delays) == 8
        self.bus._run()
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30, 30])

    def test_start_once_and_close_twice(self):
        with self.assertRaises(RuntimeError):
            self.bus.start(RUN, NETWORK)
        self.bus._thread = None
        self.bus.close()
        self.bus.close()
        self.client.disconnect.assert_called_once()
