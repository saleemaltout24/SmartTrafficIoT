"""MQTT adapter between the application and the local Mosquitto broker (WP-03).

``MqttClient`` wraps Paho MQTT 2.x (callback API version 2, MQTT 3.1.1, clean
sessions, QoS 0, no retain). It connects in the background, subscribes to the
requested topics after every successful connection and reports readiness only
when every subscription has been acknowledged.

Paho callbacks run on the adapter's background thread. They only update
connection state and an inbound queue under a lock; main reads that state with
``is_ready``, ``connection_epoch`` and ``drain`` on its own thread.

The adapter owns reconnection. Paho runs with ``reconnect_on_failure=False``
so that a network failure and a rejected subscription share one exponential
backoff from ``MQTT_RECONNECT_MIN_S`` to ``MQTT_RECONNECT_MAX_S``. The backoff
resets only after a connection becomes ready.
"""

import json
import logging
import threading
from collections import deque
from collections.abc import Mapping

import paho.mqtt.client as mqtt

import config
from contracts import validate_mqtt_message

LOGGER = logging.getLogger(__name__)

KEEPALIVE_S = 10
STOP_JOIN_TIMEOUT_S = 10.0
_WILDCARDS = ("+", "#", "\x00")


class _InvalidJson(ValueError):
    pass


def _object_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidJson(f"duplicate key {key!r}")
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise _InvalidJson(f"nonstandard JSON constant {name}")


def _finite_float(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")):
        raise _InvalidJson(f"number out of range: {text}")
    return value


def decode_payload(payload: object) -> dict[str, object] | None:
    """Strictly decode an MQTT payload into a JSON object, or return None.

    Rejects non-bytes payloads, malformed UTF-8, malformed JSON, duplicate keys
    at any depth, NaN/Infinity constants, out-of-range numbers and non-objects.
    """
    if not isinstance(payload, (bytes, bytearray)):
        return None
    try:
        value = json.loads(
            bytes(payload).decode("utf-8"),
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _is_failure(reason_code: object) -> bool:
    is_failure = getattr(reason_code, "is_failure", None)
    if isinstance(is_failure, bool):
        return is_failure
    return not isinstance(reason_code, int) or reason_code >= 0x80


def _valid_topic(topic: object) -> bool:
    return (
        isinstance(topic, str)
        and topic != ""
        and len(topic.encode("utf-8")) <= 65535
        and not any(char in topic for char in _WILDCARDS)
    )


class MqttClient:
    """Thread-safe Paho wrapper with readiness, epochs and a decoded inbox."""

    def __init__(self, host: str, port: int, client_id: str) -> None:
        if not isinstance(host, str) or not host:
            raise ValueError("host must be a non-empty string")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be an integer from 1 to 65535")
        if not isinstance(client_id, str) or not client_id:
            raise ValueError("client_id must be a non-empty string")

        self._host = host
        self._port = port
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._topics: tuple[str, ...] = ()

        # Connection state, guarded by _lock.
        self._started = False
        self._stopped = False
        self._connected = False
        self._ready = False
        self._epoch = 0
        self._pending_mids: set[int] = set()
        self._inbox: deque[tuple[str, dict[str, object]]] = deque()
        self._backoff_s: float | None = None

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            clean_session=config.MQTT_CLEAN_SESSION,
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=False,
        )
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message

    # ------------------------------------------------------------------
    # Public interface (CONTRACT.md section 3)
    # ------------------------------------------------------------------

    def start(self, topics: tuple[str, ...]) -> None:
        """Connect in the background and subscribe to ``topics`` on every connection."""
        if not isinstance(topics, tuple) or not topics:
            raise ValueError("topics must be a non-empty tuple of exact topic names")
        if not all(_valid_topic(topic) for topic in topics) or len(set(topics)) != len(topics):
            raise ValueError("topics must be unique exact names without wildcards")
        with self._lock:
            if self._started or self._stopped:
                raise RuntimeError("MqttClient can only be started once")
            self._started = True
            self._topics = topics
        self._thread = threading.Thread(target=self._run, name="mqtt-adapter", daemon=True)
        self._thread.start()

    def is_ready(self) -> bool:
        with self._lock:
            return self._ready

    def connection_epoch(self) -> int:
        with self._lock:
            return self._epoch

    def drain(self) -> list[tuple[str, dict[str, object]]]:
        """Remove and return decoded messages from the ready connection, oldest first."""
        with self._lock:
            messages = list(self._inbox) if self._ready else []
            self._inbox.clear()
        return messages

    def publish(self, topic: str, payload: Mapping[str, object]) -> bool:
        """Send one JSON message. Returns False if unready or the send is rejected."""
        if not _valid_topic(topic):
            raise ValueError("topic must be an exact topic name without wildcards")
        if not isinstance(payload, Mapping):
            raise TypeError("payload must be a mapping")
        data = json.dumps(dict(payload), allow_nan=False, separators=(",", ":"))
        if not self.is_ready():
            return False
        try:
            info = self._client.publish(
                topic, data, qos=config.MQTT_QOS, retain=config.MQTT_RETAIN
            )
        except (ValueError, OSError):
            return False
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def stop(self) -> None:
        """Disconnect and release network resources. Safe to call repeatedly."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self._clear_connection_locked()
        self._stop_event.set()
        try:
            self._client.disconnect()
        except Exception:  # The socket may already be gone.
            LOGGER.debug("MQTT disconnect during stop failed", exc_info=True)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_JOIN_TIMEOUT_S)

    # ------------------------------------------------------------------
    # Background connection loop
    # ------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._client.connect(self._host, self._port, keepalive=KEEPALIVE_S)
            except Exception as exc:  # Refused, unreachable, timeout or DNS failure.
                LOGGER.info("MQTT connection to %s:%s failed: %s", self._host, self._port, exc)
            else:
                if self._stop_event.is_set():
                    self._client.disconnect()
                try:
                    # Returns when this connection ends (reconnect_on_failure=False).
                    self._client.loop_forever(retry_first_connection=False)
                except Exception:
                    LOGGER.warning("MQTT network loop failed", exc_info=True)
            self._connection_lost()
            if self._stop_event.is_set():
                break
            delay = self._next_backoff()
            LOGGER.info("MQTT reconnecting in %s s", delay)
            if self._stop_event.wait(delay):
                break

    def _next_backoff(self) -> float:
        with self._lock:
            if self._backoff_s is None:
                self._backoff_s = config.MQTT_RECONNECT_MIN_S
            else:
                self._backoff_s = min(self._backoff_s * 2, config.MQTT_RECONNECT_MAX_S)
            return self._backoff_s

    def _connection_lost(self) -> None:
        with self._lock:
            self._clear_connection_locked()

    def _clear_connection_locked(self) -> None:
        self._connected = False
        self._ready = False
        self._pending_mids.clear()
        self._inbox.clear()

    # ------------------------------------------------------------------
    # Paho callbacks (callback API version 2), run on the network thread
    # ------------------------------------------------------------------

    def _on_connect(self, client, userdata, connect_flags, reason_code, properties) -> None:
        if _is_failure(reason_code):
            LOGGER.warning("MQTT connection refused: %s", reason_code)
            self._connection_lost()
            return
        with self._lock:
            if self._stopped:
                return
            self._clear_connection_locked()
            self._connected = True
            self._epoch += 1
            topics = self._topics
        result, mid = client.subscribe([(topic, config.MQTT_QOS) for topic in topics])
        if result != mqtt.MQTT_ERR_SUCCESS or mid is None:
            LOGGER.warning("MQTT subscribe request failed: %s", result)
            client.disconnect()
            return
        with self._lock:
            if self._connected:
                self._pending_mids.add(mid)

    def _on_subscribe(self, client, userdata, mid, reason_code_list, properties) -> None:
        rejected = False
        with self._lock:
            if not self._connected or mid not in self._pending_mids:
                return  # Acknowledgement from an earlier connection.
            if len(reason_code_list) != len(self._topics) or any(
                _is_failure(code) for code in reason_code_list
            ):
                rejected = True
                self._ready = False
            else:
                self._pending_mids.discard(mid)
                if not self._pending_mids:
                    self._ready = True
                    self._backoff_s = None
        if rejected:
            # Treat like a network failure: drop the connection and back off.
            LOGGER.warning("MQTT subscription rejected: %s", reason_code_list)
            client.disconnect()

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties) -> None:
        self._connection_lost()

    def _on_message(self, client, userdata, message) -> None:
        if message.retain:
            return
        topic = message.topic
        decoded = decode_payload(message.payload)
        if decoded is None or not validate_mqtt_message(topic, decoded):
            return
        with self._lock:
            if self._ready and topic in self._topics:
                self._inbox.append((topic, decoded))
