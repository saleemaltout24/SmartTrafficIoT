"""Loopback MQTT transport (CONTRACT.md section 4).

Paho callbacks run on a background thread and only touch state under a lock.
Duplicates are passed through: the consumer decides whether they conflict.
Publish retries belong to WP-01.
"""
import json
import logging
import threading
from uuid import uuid4

import paho.mqtt.client as mqtt

from v2.shared import config as c
from v2.shared.types import Map
from v2.shared.validation import JUNCTION, RUN, decode, validate

LOGGER = logging.getLogger(__name__)
HOST, KEEPALIVE_S, JOIN_TIMEOUT_S = c.HOST, 10, 10.0


class Bus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._run_id = None
        self._junctions: set[str] = set()
        self._topics: tuple[str, ...] = ()
        self._connected = self._ready = False
        self._generation = 0
        self._mid = None
        self._inbox: list[tuple[str, dict]] = []
        self._attempt = 0
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"stiot-{uuid4().hex[:16]}", clean_session=True,
            protocol=mqtt.MQTTv311, reconnect_on_failure=False)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message

    def start(self, run_id: str, network: Map) -> None:
        """Connect in the background. Poll health() for readiness."""
        junctions = [j["id"] for j in network["junctions"]]
        if (type(run_id) is not str or not RUN.fullmatch(run_id) or not junctions
                or len(set(junctions)) != len(junctions)
                or not all(JUNCTION.fullmatch(j) for j in junctions)):
            raise ValueError("invalid run ID or network")
        if self._run_id is not None or self._stop.is_set():
            raise RuntimeError("Bus can only be started once")
        self._run_id = run_id
        self._junctions = set(junctions)
        self._topics = tuple(c.topic(run_id, j, suffix)
                             for j in junctions for suffix in ("sensors", "command"))
        self._thread = threading.Thread(target=self._run, name="v2-mqtt", daemon=True)
        self._thread.start()

    def health(self) -> tuple[bool, int]:
        with self._lock:
            return self._ready, self._generation

    def publish(self, topic: str, payload: dict) -> None:
        if not validate(topic, payload):
            raise ValueError("invalid V2 MQTT message")
        if payload["run_id"] != self._run_id or payload["junction_id"] not in self._junctions:
            raise ValueError("message outside this run or network")
        data = json.dumps(payload, allow_nan=False, separators=(",", ":"))
        if not self.health()[0]:
            raise RuntimeError("MQTT is not ready")
        info = self._client.publish(topic, data, qos=c.MQTT_QOS, retain=c.MQTT_RETAIN)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT publish failed: {info.rc}")

    def drain(self) -> list[tuple[str, dict]]:
        with self._lock:
            batch, self._inbox = self._inbox, []
        return batch

    def close(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        with self._lock:
            self._ready = False
            self._inbox = []
        self._client.disconnect()
        if self._thread is not None:
            self._thread.join(JOIN_TIMEOUT_S)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._client.connect(HOST, c.MQTT_PORT, keepalive=KEEPALIVE_S)
                if self._stop.is_set():
                    self._client.disconnect()
                # Returns when this connection ends.
                self._client.loop_forever(retry_first_connection=False)
            except Exception as error:
                LOGGER.info("MQTT connection failed: %s", error)
            self._lost()
            with self._lock:
                delay = c.RECONNECT_S[min(self._attempt, len(c.RECONNECT_S) - 1)]
                self._attempt += 1
            if self._stop.wait(delay):
                break

    def _lost(self) -> None:
        with self._lock:
            if self._connected:
                self._generation += 1
            self._connected = self._ready = False
            self._mid = None
            self._inbox = []

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            LOGGER.warning("MQTT connection refused: %s", reason_code)
            return
        with self._lock:
            self._connected = True
            self._ready = False
        # Callbacks share this thread, so SUBACK cannot overtake the assignment.
        result, self._mid = client.subscribe([(t, c.MQTT_QOS) for t in self._topics])
        if result != mqtt.MQTT_ERR_SUCCESS:
            client.disconnect()

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties) -> None:
        with self._lock:
            if not self._connected or mid != self._mid:
                return
            accepted = (len(reason_codes) == len(self._topics)
                        and not any(code.is_failure for code in reason_codes))
            if accepted:
                self._ready = True
                self._attempt = 0
        if not accepted:
            LOGGER.warning("MQTT subscription rejected: %s", reason_codes)
            client.disconnect()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        self._lost()

    def _on_message(self, client, userdata, message) -> None:
        topic = message.topic
        if topic not in self._topics:
            return
        try:
            payload = decode(topic, message.payload, retained=message.retain)
        except ValueError:
            LOGGER.warning("Rejected MQTT message on %s", topic)
            return
        with self._lock:
            if self._ready:
                self._inbox.append((topic, payload))
