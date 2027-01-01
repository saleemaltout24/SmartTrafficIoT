"""Real committed stream tests, including WP-01's finish/close ordering."""

from __future__ import annotations

import asyncio
import json
import socket
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from websockets.exceptions import ConnectionClosedOK
from websockets.sync.client import connect

from tests.v2.foundation import fakes
from v2.backend import Api, Store
from v2.backend import stream as ws_impl
from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import matches


class StreamTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "v2.sqlite3")
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.info = fakes.fixture("run")
        self.frames = fakes.fixture("frames")
        self.run = self.info["spec"]["run_id"]
        self.store.start(
            dict(self.info, state="running", ended_at=None), fakes.fixture("map")
        )
        self.api = Api()
        self.addCleanup(self.api.close)
        self.client = TestClient(self.api._prepare(self.path, self.run))
        self.addCleanup(self.client.close)
        self.url = c.API_PREFIX + "/runs/" + self.run + "/stream"

    def write(self, tick):
        frame = self.frames[tick]
        self.store.write(frame)
        self.api.committed(frame)

    def test_initial_latest_then_every_newer_frame_and_no_duplicate(self):
        self.write(0)
        self.write(1)
        with self.client.websocket_connect(
            self.url, headers={"Origin": c.UI_ORIGIN}
        ) as socket:
            self.assertEqual(
                socket.receive_json(), {"v": 2, "type": "frame", "data": self.frames[1]}
            )
            self.api.committed(self.frames[1])
            self.write(2)
            self.write(3)
            self.write(4)
            for tick in (2, 3, 4):
                msg = socket.receive_json()
                self.assertTrue(matches(msg, t.StreamMessage))
                self.assertEqual(
                    msg, {"v": 2, "type": "frame", "data": self.frames[tick]}
                )

    def test_idle_heartbeat_without_frame_and_no_tick_advance(self):
        with patch.object(ws_impl, "HEARTBEAT_S", 0.06):
            with self.client.websocket_connect(self.url) as socket:
                self.assertEqual(
                    socket.receive_json(),
                    {
                        "v": 2,
                        "type": "heartbeat",
                        "run_id": self.run,
                        "last_tick": None,
                    },
                )
                self.write(0)
                self.assertEqual(socket.receive_json()["data"]["tick"], 0)
                self.api.committed(self.frames[0])
                self.assertEqual(
                    socket.receive_json(),
                    {"v": 2, "type": "heartbeat", "run_id": self.run, "last_tick": 0},
                )

    def test_notification_before_commit_cannot_leak_data(self):
        self.write(0)
        with patch.object(ws_impl, "HEARTBEAT_S", 0.06):
            with self.client.websocket_connect(self.url) as socket:
                self.assertEqual(socket.receive_json()["data"], self.frames[0])
                self.api.committed(self.frames[1])  # Deliberately premature.
                self.assertEqual(socket.receive_json()["type"], "heartbeat")
                self.store.write(
                    self.frames[1]
                )  # Even missing notification is detected by polling.
                self.assertEqual(socket.receive_json()["data"], self.frames[1])

    def test_unknown_run_closes_4404_and_foreign_origin_is_denied(self):
        url = c.API_PREFIX + "/runs/12345678-1234-4234-8234-123456789aad/stream"
        with self.client.websocket_connect(url) as socket:
            with self.assertRaises(WebSocketDisconnect) as caught:
                socket.receive_json()
        self.assertEqual(caught.exception.code, 4404)
        with self.assertRaises(WebSocketDisconnect) as caught:
            with self.client.websocket_connect(
                self.url, headers={"Origin": "https://untrusted.invalid"}
            ):
                pass
        self.assertEqual(caught.exception.code, 1008)

    def test_client_message_is_rejected_without_control_or_queueing(self):
        self.write(0)
        with self.client.websocket_connect(self.url) as socket:
            socket.receive_json()
            socket.send_json({"signals": "GGGrrrrrrrrr"})
            with self.assertRaises(WebSocketDisconnect) as caught:
                socket.receive_json()
        self.assertEqual(caught.exception.code, 1008)
        self.assertEqual(self.api.drain(), [])
        self.assertEqual(self.store.latest(self.run), self.frames[0])

    def test_finished_after_last_frame_and_normal_close(self):
        self.write(0)
        with self.client.websocket_connect(self.url) as socket:
            self.assertEqual(socket.receive_json()["data"]["tick"], 0)
            self.write(1)
            self.write(2)
            self.store.finish(self.info)
            self.api.close()  # No committed() callback for terminal metadata.
            self.assertEqual(socket.receive_json()["data"], self.frames[1])
            self.assertEqual(socket.receive_json()["data"], self.frames[2])
            self.assertEqual(
                socket.receive_json(), {"v": 2, "type": "finished", "data": self.info}
            )
            with self.assertRaises(WebSocketDisconnect) as caught:
                socket.receive_json()
            self.assertEqual(caught.exception.code, 1000)

    def test_terminal_while_read_pinned_running_snapshot_is_rechecked(self):
        self.write(0)
        original = ws_impl._read_batch
        pinned = Event()
        release = Event()

        def delayed(path, run_id, last):
            result = original(path, run_id, last)
            if last == 0 and not pinned.is_set():
                pinned.set()
                if not release.wait(3):
                    raise RuntimeError("test synchronization failed")
            return result

        # First connect and get tick 0. Freeze the following read, then finish
        # and request close while that read still contains old running metadata.
        with (
            patch.object(ws_impl, "_read_batch", side_effect=delayed),
            patch.object(ws_impl, "HEARTBEAT_S", 0.03),
        ):
            with self.client.websocket_connect(self.url) as socket:
                self.assertEqual(socket.receive_json()["data"]["tick"], 0)
                self.assertTrue(pinned.wait(3))
                self.store.finish(self.info)
                closer = Thread(target=self.api.close)
                closer.start()
                try:
                    deadline = monotonic() + 3
                    while not self.api._streams.closing and monotonic() < deadline:
                        release.wait(0.01)
                    self.assertTrue(self.api._streams.closing)
                finally:
                    release.set()
                    closer.join(5)
                self.assertFalse(closer.is_alive())
                self.assertEqual(
                    socket.receive_json(),
                    {"v": 2, "type": "finished", "data": self.info},
                )
                with self.assertRaises(WebSocketDisconnect) as caught:
                    socket.receive_json()
                self.assertEqual(caught.exception.code, 1000)

    def test_failed_run_is_terminal_and_reconnect_gets_latest(self):
        self.write(0)
        self.write(1)
        with self.client.websocket_connect(self.url) as socket:
            self.assertEqual(socket.receive_json()["data"]["tick"], 1)
        self.write(2)
        failed = dict(self.info, state="failed", reason="simulator failure")
        self.store.finish(failed)
        with self.client.websocket_connect(self.url) as socket:
            self.assertEqual(socket.receive_json()["data"]["tick"], 2)
            self.assertEqual(
                socket.receive_json(), {"v": 2, "type": "finished", "data": failed}
            )
            with self.assertRaises(WebSocketDisconnect) as caught:
                socket.receive_json()
            self.assertEqual(caught.exception.code, 1000)

    def test_backlog_limit_closes_1013_and_reconnect_latest(self):
        self.write(0)
        with patch.object(ws_impl, "MAX_BACKLOG", 1):
            with self.client.websocket_connect(self.url) as socket:
                self.assertEqual(socket.receive_json()["data"]["tick"], 0)
                # Commit without notifications so one poll observes both, then wake it.
                self.store.write(self.frames[1])
                self.store.write(self.frames[2])
                self.api.committed(self.frames[2])
                with self.assertRaises(WebSocketDisconnect) as caught:
                    socket.receive_json()
                self.assertEqual(caught.exception.code, 1013)
            with self.client.websocket_connect(self.url) as socket:
                self.assertEqual(socket.receive_json()["data"]["tick"], 2)


class SlowSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_transport_send_timeout_closes_1013(self):
        class SlowSocket:
            headers = {}
            accepted = False
            close_code = None

            async def accept(self):
                self.accepted = True

            async def send_text(self, text):
                await asyncio.sleep(10)

            async def receive(self):
                await asyncio.sleep(10)

            async def close(self, code):
                self.close_code = code

        with TemporaryDirectory() as folder:
            path = str(Path(folder) / "test.sqlite3")
            store = Store(path)
            try:
                info = fakes.fixture("run")
                run_id = info["spec"]["run_id"]
                store.start(
                    dict(info, state="running", ended_at=None), fakes.fixture("map")
                )
                store.write(fakes.fixture("frames")[0])
                hub = ws_impl.StreamHub()
                socket = SlowSocket()
                with patch.object(ws_impl, "SEND_TIMEOUT_S", 0.03):
                    await ws_impl.serve_stream(socket, path, run_id, hub)
                self.assertTrue(socket.accepted)
                self.assertEqual(socket.close_code, 1013)
                self.assertTrue(hub.wait_empty(0.1))
            finally:
                store.close()


class NativeStreamTest(unittest.TestCase):
    def test_real_websocket_finish_then_api_close_no_1012_race(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / "test.sqlite3")
            store = Store(path)
            api = Api()
            try:
                info = fakes.fixture("run")
                run_id = info["spec"]["run_id"]
                frames = fakes.fixture("frames")
                store.start(
                    dict(info, state="running", ended_at=None), fakes.fixture("map")
                )
                store.write(frames[0])
                with socket.socket() as sock:
                    sock.bind((c.HOST, 0))
                    port = sock.getsockname()[1]
                with patch.object(c, "API_PORT", port):
                    api.start(path, run_id)
                    with connect(
                        f"ws://{c.HOST}:{port}{c.API_PREFIX}/runs/{run_id}/stream",
                        origin=c.UI_ORIGIN,
                        proxy=None,
                        open_timeout=5,
                        close_timeout=3,
                    ) as client:
                        self.assertEqual(
                            json.loads(client.recv(timeout=3))["data"], frames[0]
                        )
                        store.write(frames[1])
                        api.committed(frames[1])
                        store.finish(info)
                        api.close()
                        self.assertEqual(
                            json.loads(client.recv(timeout=3))["data"], frames[1]
                        )
                        self.assertEqual(
                            json.loads(client.recv(timeout=3)),
                            {"v": 2, "type": "finished", "data": info},
                        )
                        with self.assertRaises(ConnectionClosedOK) as caught:
                            client.recv(timeout=3)
                        self.assertEqual(caught.exception.rcvd.code, 1000)
            finally:
                api.close()
                store.close()
