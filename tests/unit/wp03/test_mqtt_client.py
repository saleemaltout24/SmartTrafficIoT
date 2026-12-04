"""Unit tests for the WP-03 MQTT adapter using a fake Paho client (no broker)."""

import json
import logging
import threading
import time
import unittest
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest import mock

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

import config
import mqtt_client
from mqtt_client import MqttClient, decode_payload

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
TOPICS = (*config.SENSOR_TOPICS.values(), config.LIGHT_COMMAND_TOPIC)
NORTH = config.SENSOR_TOPICS["north"]


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def raw_fixture(name):
    return (FIXTURES / f"{name}.json").read_bytes().strip()


CONNACK_OK = ReasonCode(PacketTypes.CONNACK, identifier=0)
CONNACK_REFUSED = ReasonCode(PacketTypes.CONNACK, "Not authorized")
GRANTED = ReasonCode(PacketTypes.SUBACK, identifier=0)
SUB_FAILED = ReasonCode(PacketTypes.SUBACK, identifier=0x80)


class FakePaho:
    """Stands in for paho.mqtt.client.Client at the adapter boundary."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.on_connect = self.on_disconnect = self.on_subscribe = self.on_message = None
        self.subscribe_calls = []
        self.subscribe_result = mqtt.MQTT_ERR_SUCCESS
        self.next_mid = 1
        self.published = []
        self.publish_rc = mqtt.MQTT_ERR_SUCCESS
        self.publish_error = None
        self.disconnect_calls = 0
        self.connect_calls = []
        self.connect_outcomes = []  # Exceptions to raise, or None for success.
        self.loop_actions = []  # Callables run by loop_forever.

    # Methods the adapter calls.
    def subscribe(self, topics):
        mid = self.next_mid
        self.next_mid += 1
        self.subscribe_calls.append((mid, topics))
        return self.subscribe_result, mid

    def publish(self, topic, payload, qos, retain):
        if self.publish_error:
            raise self.publish_error
        self.published.append((topic, payload, qos, retain))
        return SimpleNamespace(rc=self.publish_rc)

    def disconnect(self):
        self.disconnect_calls += 1
        return mqtt.MQTT_ERR_SUCCESS

    def connect(self, host, port, keepalive):
        self.connect_calls.append((host, port, keepalive))
        outcome = self.connect_outcomes.pop(0) if self.connect_outcomes else None
        if outcome is not None:
            raise outcome

    def loop_forever(self, retry_first_connection=False):
        assert retry_first_connection is False
        if self.loop_actions:
            self.loop_actions.pop(0)(self)

    # Helpers that simulate broker events through the registered callbacks.
    def connack(self, reason=CONNACK_OK):
        self.on_connect(self, None, SimpleNamespace(session_present=False), reason, None)

    def suback(self, codes=None, mid=None):
        if mid is None:
            mid = self.subscribe_calls[-1][0]
        if codes is None:
            codes = [GRANTED] * len(self.subscribe_calls[-1][1])
        self.on_subscribe(self, None, mid, codes, None)

    def drop(self):
        self.on_disconnect(self, None, SimpleNamespace(), ReasonCode(PacketTypes.DISCONNECT, identifier=0), None)

    def deliver(self, topic, payload, retain=False):
        message = mqtt.MQTTMessage(topic=topic.encode("utf-8"))
        message.payload = payload
        message.retain = retain
        self.on_message(self, None, message)


class RecordingEvent(threading.Event):
    """Stop event whose waits are recorded instead of slept; sets itself after a limit."""

    def __init__(self, limit):
        super().__init__()
        self.waits = []
        self.limit = limit

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if len(self.waits) >= self.limit:
            self.set()
        return self.is_set()


class AdapterTestCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(mqtt_client.mqtt, "Client", FakePaho)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Failure paths log warnings by design; keep test output readable.
        quiet = mock.patch.object(logging.getLogger("mqtt_client"), "disabled", True)
        quiet.start()
        self.addCleanup(quiet.stop)
        self.adapter = MqttClient("localhost", 1883, "wp03-test")
        self.fake = self.adapter._client
        self.addCleanup(self.adapter.stop)

    def start_without_network(self, topics=TOPICS):
        """Start the adapter with its background loop disabled; tests drive callbacks."""
        with mock.patch.object(MqttClient, "_run", lambda self: None):
            self.adapter.start(topics)

    def make_ready(self):
        self.fake.connack()
        self.fake.suback()
        self.assertTrue(self.adapter.is_ready())


class ConstructionTests(AdapterTestCase):
    def test_paho_configuration(self):
        kwargs = self.fake.kwargs
        self.assertEqual(kwargs["callback_api_version"], mqtt.CallbackAPIVersion.VERSION2)
        self.assertEqual(kwargs["protocol"], mqtt.MQTTv311)
        self.assertIs(kwargs["clean_session"], True)
        self.assertIs(kwargs["reconnect_on_failure"], False)
        self.assertEqual(kwargs["client_id"], "wp03-test")
        self.assertEqual(config.MQTT_PROTOCOL, "3.1.1")

    def test_invalid_configuration_raises_value_error(self):
        for args in (("", 1883, "id"), (None, 1883, "id"), ("localhost", 0, "id"),
                     ("localhost", 65536, "id"), ("localhost", True, "id"),
                     ("localhost", "1883", "id"), ("localhost", 1883, ""),
                     ("localhost", 1883, None)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                MqttClient(*args)

    def test_initial_state(self):
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.adapter.connection_epoch(), 0)
        self.assertEqual(self.adapter.drain(), [])

    def test_start_validates_topics(self):
        for topics in ((), list(TOPICS), ("traffic/+/north",), ("traffic/#",), ("",),
                       (NORTH, NORTH), (NORTH, 5)):
            with self.subTest(topics=topics), self.assertRaises(ValueError):
                self.adapter.start(topics)

    def test_start_only_once(self):
        self.start_without_network()
        with self.assertRaises(RuntimeError):
            self.start_without_network()

    def test_cannot_start_after_stop(self):
        self.adapter.stop()
        with self.assertRaises(RuntimeError):
            self.start_without_network()


class ReadinessTests(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.start_without_network()

    def test_ready_only_after_all_subscriptions_acknowledged(self):
        self.fake.connack()
        self.assertEqual(self.adapter.connection_epoch(), 1)
        self.assertFalse(self.adapter.is_ready())
        mid, topics = self.fake.subscribe_calls[-1]
        self.assertEqual(topics, [(topic, config.MQTT_QOS) for topic in TOPICS])
        self.fake.suback()
        self.assertTrue(self.adapter.is_ready())

    def test_rejected_subscription_keeps_unready_and_disconnects(self):
        self.fake.connack()
        codes = [GRANTED] * (len(TOPICS) - 1) + [SUB_FAILED]
        self.fake.suback(codes)
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.fake.disconnect_calls, 1)

    def test_suback_with_wrong_number_of_codes_is_rejected(self):
        self.fake.connack()
        self.fake.suback([GRANTED])
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.fake.disconnect_calls, 1)

    def test_failed_subscribe_request_disconnects(self):
        self.fake.subscribe_result = mqtt.MQTT_ERR_NO_CONN
        self.fake.connack()
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.fake.disconnect_calls, 1)

    def test_stale_suback_from_earlier_connection_is_ignored(self):
        self.fake.connack()
        old_mid = self.fake.subscribe_calls[-1][0]
        self.fake.drop()
        self.fake.connack()
        self.fake.suback(mid=old_mid)
        self.assertFalse(self.adapter.is_ready())
        self.fake.suback()
        self.assertTrue(self.adapter.is_ready())

    def test_refused_connack_does_not_count_as_connection(self):
        self.fake.connack(CONNACK_REFUSED)
        self.assertEqual(self.adapter.connection_epoch(), 0)
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.fake.subscribe_calls, [])

    def test_epoch_increments_on_each_successful_connack(self):
        self.make_ready()
        self.assertEqual(self.adapter.connection_epoch(), 1)
        self.fake.drop()
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.adapter.connection_epoch(), 1)
        self.fake.connack()
        self.assertEqual(self.adapter.connection_epoch(), 2)
        self.assertFalse(self.adapter.is_ready())  # Must resubscribe first.
        self.assertEqual(len(self.fake.subscribe_calls), 2)
        self.fake.suback()
        self.assertTrue(self.adapter.is_ready())


class InboundMessageTests(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.start_without_network()
        self.reading = fixture("sensor_reading")
        self.raw_reading = raw_fixture("sensor_reading")

    def assert_dropped(self, topic, payload, retain=False):
        self.fake.deliver(topic, payload, retain=retain)
        self.assertEqual(self.adapter.drain(), [])

    def test_valid_messages_drained_in_receive_order(self):
        self.make_ready()
        command = fixture("light_command")
        second = dict(self.reading, tick=2)
        self.fake.deliver(NORTH, self.raw_reading)
        self.fake.deliver(config.LIGHT_COMMAND_TOPIC, json.dumps(command).encode())
        self.fake.deliver(NORTH, json.dumps(second).encode())
        self.assertEqual(self.adapter.drain(), [
            (NORTH, self.reading), (config.LIGHT_COMMAND_TOPIC, command), (NORTH, second)])
        self.assertEqual(self.adapter.drain(), [])

    def test_messages_before_readiness_are_discarded(self):
        self.fake.deliver(NORTH, self.raw_reading)  # Not connected.
        self.fake.connack()
        self.fake.deliver(NORTH, self.raw_reading)  # Connected, SUBACK pending.
        self.fake.suback()
        self.assertEqual(self.adapter.drain(), [])

    def test_retained_delivery_is_dropped(self):
        self.make_ready()
        self.assert_dropped(NORTH, self.raw_reading, retain=True)

    def test_malformed_payloads_are_dropped(self):
        self.make_ready()
        text = self.raw_reading.decode()
        bad_payloads = {
            "invalid utf-8": b"\xff\xfe" + self.raw_reading,
            "truncated utf-8": self.raw_reading[:-1] + b"\xc3",
            "utf-8 bom": b"\xef\xbb\xbf" + self.raw_reading,
            "invalid json": b"{not json}",
            "trailing data": self.raw_reading + b" {}",
            "empty": b"",
            "duplicate key": text.replace('"tick":1', '"tick":1,"tick":1').encode(),
            "NaN": text.replace('"queue_length":1', '"queue_length":NaN').encode(),
            "Infinity": text.replace('"queue_length":1', '"queue_length":Infinity').encode(),
            "overflow float": text.replace('"queue_length":1', '"queue_length":1e999').encode(),
            "array": b"[1, 2]",
            "string": b'"reading"',
            "number": b"42",
            "null": b"null",
        }
        for name in ("duplicate key", "NaN", "Infinity", "overflow float"):
            self.assertNotEqual(bad_payloads[name], self.raw_reading, f"{name} edit did not apply")
        for name, payload in bad_payloads.items():
            with self.subTest(name):
                self.assert_dropped(NORTH, payload)
        # A valid reading still gets through afterwards.
        self.fake.deliver(NORTH, self.raw_reading)
        self.assertEqual(self.adapter.drain(), [(NORTH, self.reading)])

    def test_nested_duplicate_key_is_dropped(self):
        self.make_ready()
        status = raw_fixture("light_status").decode()
        nested = status.replace('"north":"green"', '"north":"green","north":"red"')
        self.assertNotEqual(nested, status)
        self.adapter._topics = (config.LIGHT_STATUS_TOPIC,)  # Observer subscription.
        self.fake.deliver(config.LIGHT_STATUS_TOPIC, nested.encode())
        self.assertEqual(self.adapter.drain(), [])
        self.fake.deliver(config.LIGHT_STATUS_TOPIC, status.encode())
        self.assertEqual(self.adapter.drain(), [(config.LIGHT_STATUS_TOPIC, fixture("light_status"))])

    def test_schema_and_topic_mismatches_are_dropped(self):
        self.make_ready()
        self.assert_dropped(config.SENSOR_TOPICS["south"], self.raw_reading)  # North reading.
        self.assert_dropped(NORTH, json.dumps(dict(self.reading, extra=1)).encode())
        self.assert_dropped(NORTH, json.dumps(dict(self.reading, queue_length=True)).encode())
        self.assert_dropped(NORTH, json.dumps(dict(self.reading, queue_length=2**63)).encode())
        self.assert_dropped(config.LIGHT_COMMAND_TOPIC, self.raw_reading)
        self.assert_dropped(config.SYSTEM_STATUS_TOPIC, raw_fixture("system_status"))  # Not subscribed.

    def test_inbox_cleared_on_disconnect_and_new_connection(self):
        self.make_ready()
        self.fake.deliver(NORTH, self.raw_reading)
        self.fake.drop()
        self.assertEqual(self.adapter.drain(), [])
        self.make_ready()
        self.fake.deliver(NORTH, self.raw_reading)
        with self.adapter._lock:  # A late message from the old session, then a new CONNACK.
            self.adapter._inbox.append((NORTH, dict(self.reading)))
        self.fake.connack()
        self.fake.suback()
        self.assertEqual(self.adapter.drain(), [])

    def test_drain_returns_independent_lists(self):
        self.make_ready()
        self.fake.deliver(NORTH, self.raw_reading)
        first = self.adapter.drain()
        first.append("junk")
        self.assertEqual(self.adapter.drain(), [])

    def test_concurrent_delivery_and_drain_preserve_every_message_in_order(self):
        self.make_ready()
        total = 2000
        payloads = [json.dumps(dict(self.reading, tick=i)).encode() for i in range(total)]

        def producer():
            for payload in payloads:
                self.fake.deliver(NORTH, payload)

        thread = threading.Thread(target=producer)
        thread.start()
        received = []
        deadline = time.monotonic() + 10
        while (thread.is_alive() or len(received) < total) and time.monotonic() < deadline:
            received.extend(self.adapter.drain())
        thread.join()
        received.extend(self.adapter.drain())
        self.assertEqual([payload["tick"] for _, payload in received], list(range(total)))


class PublishTests(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.start_without_network()
        self.command = fixture("light_command")

    def test_unready_publish_returns_false_without_sending(self):
        self.assertFalse(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, self.command))
        self.fake.connack()
        self.assertFalse(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, self.command))
        self.assertEqual(self.fake.published, [])

    def test_ready_publish_sends_compact_json_qos0_no_retain(self):
        self.make_ready()
        self.assertTrue(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, self.command))
        topic, payload, qos, retain = self.fake.published[-1]
        self.assertEqual((topic, qos, retain), (config.LIGHT_COMMAND_TOPIC, 0, False))
        self.assertEqual(json.loads(payload), self.command)
        self.assertEqual(payload.encode(), raw_fixture("light_command"))
        self.assertEqual(decode_payload(payload.encode()), self.command)

    def test_accepts_any_mapping_and_nested_dicts(self):
        self.make_ready()
        status = fixture("light_status")
        self.assertTrue(self.adapter.publish(config.LIGHT_STATUS_TOPIC, MappingProxyType(status)))
        self.assertEqual(json.loads(self.fake.published[-1][1]), status)

    def test_rejected_send_returns_false(self):
        self.make_ready()
        self.fake.publish_rc = mqtt.MQTT_ERR_NO_CONN
        self.assertFalse(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, self.command))
        self.fake.publish_rc = mqtt.MQTT_ERR_SUCCESS
        self.fake.publish_error = ValueError("payload too large")
        self.assertFalse(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, self.command))

    def test_publish_after_disconnect_returns_false(self):
        self.make_ready()
        self.fake.drop()
        self.assertFalse(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, self.command))

    def test_invalid_topic_or_payload_raises(self):
        self.make_ready()
        for topic in ("", "traffic/#", "traffic/+/north", None):
            with self.subTest(topic=topic), self.assertRaises(ValueError):
                self.adapter.publish(topic, self.command)
        with self.assertRaises(TypeError):
            self.adapter.publish(config.LIGHT_COMMAND_TOPIC, ["not", "a", "mapping"])
        with self.assertRaises(ValueError):
            self.adapter.publish(config.LIGHT_COMMAND_TOPIC, {"value": float("nan")})
        self.assertEqual(self.fake.published, [])


class StopTests(AdapterTestCase):
    def test_stop_is_idempotent_and_clears_state(self):
        self.start_without_network()
        self.make_ready()
        self.fake.deliver(NORTH, raw_fixture("sensor_reading"))
        self.adapter.stop()
        self.adapter.stop()
        self.assertEqual(self.fake.disconnect_calls, 1)
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.adapter.drain(), [])
        self.assertFalse(self.adapter.publish(config.LIGHT_COMMAND_TOPIC, fixture("light_command")))

    def test_late_callbacks_after_stop_are_ignored(self):
        self.start_without_network()
        self.adapter.stop()
        self.fake.connack()
        self.assertEqual(self.adapter.connection_epoch(), 0)
        self.assertEqual(self.fake.subscribe_calls, [])
        self.assertFalse(self.adapter.is_ready())

    def test_stop_before_start(self):
        self.adapter.stop()
        self.adapter.stop()
        self.assertFalse(self.adapter.is_ready())

    def test_stop_joins_background_thread_promptly(self):
        self.fake.connect_outcomes = [ConnectionRefusedError()] * 100
        self.adapter.start(TOPICS)
        time.sleep(0.05)  # Let the loop fail once and start its backoff wait.
        started = time.monotonic()
        self.adapter.stop()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertFalse(self.adapter._thread.is_alive())


class ReconnectLoopTests(AdapterTestCase):
    """Run the background loop synchronously with scripted outcomes."""

    def run_loop(self, waits):
        self.adapter._topics = TOPICS
        event = RecordingEvent(limit=waits)
        self.adapter._stop_event = event
        self.adapter._run()
        return event.waits

    def test_connection_failures_back_off_exponentially_to_the_maximum(self):
        self.fake.connect_outcomes = [ConnectionRefusedError()] * 8
        waits = self.run_loop(8)
        self.assertEqual(waits, [1, 2, 4, 8, 16, 30, 30, 30])
        self.assertEqual(self.fake.connect_calls[0], ("localhost", 1883, mqtt_client.KEEPALIVE_S))

    def test_backoff_resets_after_a_ready_connection(self):
        def ready_then_lost(fake):
            fake.connack()
            fake.suback()
            self.assertTrue(self.adapter.is_ready())
            fake.drop()

        self.fake.connect_outcomes = [OSError(), OSError(), None, OSError()]
        self.fake.loop_actions = [ready_then_lost]
        waits = self.run_loop(4)
        self.assertEqual(waits, [1, 2, 1, 2])
        self.assertEqual(self.adapter.connection_epoch(), 1)

    def test_rejected_subscription_uses_the_same_backoff(self):
        def rejected(fake):
            fake.connack()
            fake.suback([SUB_FAILED] * len(TOPICS))

        self.fake.connect_outcomes = [None] * 4
        self.fake.loop_actions = [rejected] * 4
        waits = self.run_loop(4)
        self.assertEqual(waits, [1, 2, 4, 8])
        self.assertEqual(self.fake.disconnect_calls, 4)
        self.assertEqual(self.adapter.connection_epoch(), 4)
        self.assertFalse(self.adapter.is_ready())

    def test_connection_state_cleared_when_loop_returns(self):
        def ready_then_socket_closed(fake):
            fake.connack()
            fake.suback()
            fake.deliver(NORTH, raw_fixture("sensor_reading"))
            # Returns without an on_disconnect callback.

        self.fake.loop_actions = [ready_then_socket_closed]
        self.run_loop(1)
        self.assertFalse(self.adapter.is_ready())
        self.assertEqual(self.adapter.drain(), [])

    def test_network_loop_exception_is_survived(self):
        def explode(fake):
            raise OSError("socket error")

        self.fake.connect_outcomes = [None, None]
        self.fake.loop_actions = [explode]
        waits = self.run_loop(2)
        self.assertEqual(waits, [1, 2])
        self.assertEqual(len(self.fake.connect_calls), 2)

    def test_stop_requested_during_connect_disconnects_immediately(self):
        def connect_then_stop(host, port, keepalive):
            self.adapter._stop_event.set()

        self.fake.connect = connect_then_stop
        waits = self.run_loop(5)
        self.assertEqual(waits, [])
        self.assertEqual(self.fake.disconnect_calls, 1)


class DecodePayloadTests(unittest.TestCase):
    def test_decodes_objects_only(self):
        self.assertEqual(decode_payload(b'{"a": {"b": [1, 2.5, null]}}'), {"a": {"b": [1, 2.5, None]}})
        self.assertEqual(decode_payload(bytearray(b"{}")), {})
        for payload in (b"[]", b"1", b"true", b'"x"', "{}", None, b"\x80", b'{"a":1,"a":2}',
                        b'{"a":{"b":1,"b":1}}', b'{"a":NaN}', b'{"a":-Infinity}', b'{"a":-1e999}',
                        b"[" * 100000 + b"]" * 100000):
            with self.subTest(payload=payload[:40] if payload else payload):
                self.assertIsNone(decode_payload(payload))


if __name__ == "__main__":
    unittest.main()
