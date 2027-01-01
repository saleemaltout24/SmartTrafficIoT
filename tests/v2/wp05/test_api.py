"""Test the real REST API with fixture snapshots and an isolated SQLite file."""

import copy
import json
import socket
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from tests.v2.foundation import fakes
from v2.backend import Api, Store
from v2.shared import config as c
from v2.shared import types as t
from v2.shared.validation import matches


class ApiTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "v2.sqlite3")
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.info = fakes.fixture("run")
        self.run = self.info["spec"]["run_id"]
        self.running = dict(self.info, state="running", ended_at=None)
        self.network = fakes.fixture("map")
        self.frames = fakes.fixture("frames")
        self.store.start(self.running, self.network)
        self.api = Api()
        self.addCleanup(self.api.close)
        self.client = TestClient(self.api._prepare(self.path, self.run))
        self.addCleanup(self.client.close)
        self.base = f"{c.API_PREFIX}/runs/{self.run}"
        self.request = {
            "event_id": "amb1",
            "junction_id": "J01",
            "kind": "ambulance",
            "at": 4,
            "end": 12,
            "lane_id": "J01.E.in.1",
            "vehicle_id": "em1",
        }

    def assert_problem(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertTrue(matches(response.json(), t.ApiError), response.text)
        self.assertEqual(response.json()["code"], code)

    def add_run(self, run_id, policy="fixed", started=None):
        info = copy.deepcopy(self.running)
        info["spec"].update(run_id=run_id, policy=policy)
        if started:
            info["started_at"] = started
        self.store.start(info, self.network)
        return info

    def test_read_only_routes_and_empty_history(self):
        self.assertEqual(self.client.get(c.API_PREFIX + "/runs").json(), [self.running])
        self.assertEqual(self.client.get(self.base).json(), self.running)
        self.assertEqual(self.client.get(self.base + "/map").json(), self.network)
        self.assertEqual(self.client.get(self.base + "/history").json(), [])
        self.assertEqual(self.client.get(self.base + "/events").json(), [])
        self.assert_problem(
            self.client.get(self.base + "/snapshot"), 404, "missing_tick"
        )
        self.store.write(self.frames[0])
        self.api.committed(self.frames[0])
        self.store.write(self.frames[1])
        self.api.committed(self.frames[1])
        self.assertEqual(
            self.client.get(self.base + "/snapshot").json(), self.frames[1]
        )
        self.assertEqual(
            self.client.get(self.base + "/snapshot?tick=0").json(), self.frames[0]
        )
        self.assertEqual(
            self.client.get(self.base + "/history?from_tick=1&limit=1").json(),
            [self.frames[1]],
        )
        self.assertEqual(self.client.get(self.base + "/history?from_tick=2").json(), [])
        self.assert_problem(
            self.client.get(self.base + "/snapshot?tick=2"), 404, "missing_tick"
        )

    def test_runs_ordered_and_readable_after_finish(self):
        b = self.add_run("12345678-1234-4234-8234-123456789abb")
        a = self.add_run(
            "12345678-1234-4234-8234-123456789aba", started="2027-01-01T00:01:00.000Z"
        )
        self.assertEqual(
            self.client.get(c.API_PREFIX + "/runs").json(), [a, b, self.running]
        )
        self.store.finish(self.info)
        self.assertEqual(self.client.get(self.base).json(), self.info)

    def test_unknown_and_invalid_queries(self):
        stranger = c.API_PREFIX + "/runs/12345678-1234-4234-8234-123456789aad"
        for suffix in ("", "/map", "/events", "/snapshot", "/history"):
            self.assert_problem(self.client.get(stranger + suffix), 404, "unknown_run")
        self.assert_problem(
            self.client.get(c.API_PREFIX + "/runs/invalid"), 422, "invalid_request"
        )
        for suffix in (
            "/snapshot?tick=-1",
            "/snapshot?tick=true",
            "/snapshot?tick=0&tick=1",
            "/snapshot?tick=1.5",
            "/snapshot?bad=1",
            "/history?limit=61",
            "/history?limit=0",
            "/history?from_tick=9007199254740992",
            "/map?tick=0",
        ):
            self.assert_problem(
                self.client.get(self.base + suffix), 422, "invalid_request"
            )

    def test_cors_local_browser_only_and_no_lamp_route(self):
        response = self.client.get(self.base, headers={"Origin": c.UI_ORIGIN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["access-control-allow-origin"], c.UI_ORIGIN)
        self.assert_problem(
            self.client.post(
                self.base + "/events",
                json=self.request,
                headers={"Origin": "https://untrusted.invalid"},
            ),
            422,
            "invalid_request",
        )
        preflight = self.client.options(
            self.base + "/events",
            headers={
                "Origin": c.UI_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        self.assertEqual(preflight.status_code, 200)
        self.assertEqual(
            self.client.post(
                self.base + "/lights", json={"signals": "GGGrrrrrrrrr"}
            ).status_code,
            404,
        )
        self.assertEqual(self.api.drain(), [])

    def test_strict_json_rejects_duplicate_fields_and_wrong_types(self):
        original = json.dumps(self.request)
        raw_inputs = [
            original[:-1] + ',"at":5}',
            original.replace('"at": 4', '"at": true'),
            original.replace('"at": 4', '"at": NaN'),
            original[:-1] + ',"green":true}',
            "{}",
            "[]",
            b"\xff",
        ]
        for raw in raw_inputs:
            with self.subTest(raw=raw):
                self.assert_problem(
                    self.client.post(
                        self.base + "/events",
                        content=raw,
                        headers={"Content-Type": "application/json"},
                    ),
                    422,
                    "invalid_request",
                )
        self.assert_problem(
            self.client.post(
                self.base + "/events",
                content=original,
                headers={"Content-Type": "text/plain"},
            ),
            422,
            "invalid_request",
        )
        self.assertEqual(self.api.drain(), [])

    def test_events_provisional_idempotent_and_conflicting_duplicate(self):
        first = self.client.post(self.base + "/events", json=self.request)
        self.assertEqual(first.status_code, 202)
        expected = {"run_id": self.run, "event_id": "amb1", "state": "queued"}
        self.assertEqual(first.json(), expected)
        self.assertEqual(
            self.client.post(self.base + "/events", json=self.request).json(), expected
        )
        drained = self.api.drain()
        self.assertEqual(drained, [self.request])
        self.assertEqual(self.api.drain(), [])
        drained[0]["at"] = 99
        self.assertEqual(
            self.client.post(self.base + "/events", json=self.request).json(), expected
        )
        self.assertEqual(self.api.drain(), [])
        self.assert_problem(
            self.client.post(self.base + "/events", json=dict(self.request, at=5)),
            409,
            "duplicate_id",
        )
        self.assertEqual(self.client.get(self.base + "/events").json(), [])
        self.assertIsNone(self.store.latest(self.run))

    def test_committed_event_view_and_idempotency_after_api_restart(self):
        self.assertEqual(
            self.client.post(self.base + "/events", json=self.request).status_code, 202
        )
        self.assertEqual(self.api.drain(), [self.request])
        frame = copy.deepcopy(self.frames[0])
        frame["events"] = [
            dict(
                self.request,
                state="scheduled",
                activated=None,
                resolved=None,
                reason=None,
            )
        ]
        self.store.write(frame)
        self.api.committed(frame)
        self.assertEqual(self.client.get(self.base + "/events").json(), frame["events"])
        restarted = Api()
        self.addCleanup(restarted.close)
        client = TestClient(restarted._prepare(self.path, self.run))
        self.addCleanup(client.close)
        self.assertEqual(
            client.post(self.base + "/events", json=self.request).status_code, 202
        )
        self.assertEqual(restarted.drain(), [])
        self.assert_problem(
            client.post(self.base + "/events", json=dict(self.request, at=5)),
            409,
            "duplicate_id",
        )

    def test_event_timing_scope_and_blockage(self):
        self.assert_problem(
            self.client.post(self.base + "/events", json=dict(self.request, at=0)),
            409,
            "late_event",
        )
        self.store.write(self.frames[0])
        self.store.write(self.frames[1])
        self.assert_problem(
            self.client.post(self.base + "/events", json=dict(self.request, at=2)),
            409,
            "late_event",
        )
        for invalid in (
            dict(self.request, junction_id="J02"),
            dict(self.request, lane_id="J01.E.out.1"),
            dict(self.request, end=99),
            dict(self.request, vehicle_id=None),
            dict(self.request, kind="blockage"),
        ):
            self.assert_problem(
                self.client.post(self.base + "/events", json=invalid),
                422,
                "invalid_request",
            )
        blockage = dict(
            self.request,
            event_id="block1",
            kind="blockage",
            vehicle_id=None,
            lane_id="J01.N.in.1",
            at=3,
        )
        self.assertEqual(
            self.client.post(self.base + "/events", json=blockage).status_code, 202
        )
        self.assertEqual(self.api.drain(), [blockage])
        other = self.add_run("12345678-1234-4234-8234-123456789abb")
        self.assert_problem(
            self.client.post(
                c.API_PREFIX + "/runs/" + other["spec"]["run_id"] + "/events",
                json=self.request,
            ),
            409,
            "inactive_run",
        )
        self.store.finish(self.info)
        self.assert_problem(
            self.client.post(self.base + "/events", json=self.request),
            409,
            "inactive_run",
        )

    def test_concurrent_identical_requests_enqueue_only_once(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            receipts = list(
                pool.map(
                    lambda _: self.api._submit(self.path, self.run, self.request),
                    range(12),
                )
            )
        self.assertTrue(all(receipt == receipts[0] for receipt in receipts))
        self.assertEqual(self.api.drain(), [self.request])
        # Mutating the drained record cannot corrupt the duplicate registry.
        x = self.api._submit(self.path, self.run, self.request)
        self.assertEqual(x, receipts[0])
        self.assertEqual(self.api.drain(), [])

    def test_notification_does_not_expose_uncommitted_frame(self):
        self.store.write(self.frames[0])
        self.api.committed(
            self.frames[1]
        )  # Even a premature notification cannot create a DB row.
        self.assertEqual(
            self.client.get(self.base + "/snapshot").json(), self.frames[0]
        )
        self.assert_problem(
            self.client.get(self.base + "/snapshot?tick=1"), 404, "missing_tick"
        )

    def test_comparison_route_rejects_unfinished_and_returns_real_schema(self):
        ids = [r["run_id"] for r in fakes.fixture("comparison")["rows"]]
        for r, policy in zip(ids[:2], ("fixed", "adaptive_v1")):
            self.add_run(r, policy)
        endpoint = c.API_PREFIX + "/comparisons"
        self.assert_problem(
            self.client.post(endpoint, json={"run_ids": ids}), 409, "incompatible_runs"
        )
        sample = fakes.fixture("comparison")
        with patch(
            "v2.backend.api._compute_comparison", return_value=sample
        ) as compare:
            self.assertEqual(
                self.client.post(endpoint, json={"run_ids": ids}).json(), sample
            )
            compare.assert_called_once_with(self.path, ids)
        with patch(
            "v2.backend.api._compute_comparison",
            side_effect=ValueError("mismatched seed"),
        ):
            self.assert_problem(
                self.client.post(endpoint, json={"run_ids": ids}),
                409,
                "incompatible_runs",
            )
        self.assert_problem(
            self.client.post(
                endpoint, json={"run_ids": ["12345678-1234-4234-8234-123456789aad"]}
            ),
            404,
            "unknown_run",
        )
        self.assert_problem(
            self.client.post(endpoint, json={"run_ids": []}), 422, "invalid_request"
        )
        self.assert_problem(
            self.client.post(endpoint, json={"run_ids": [self.run]}),
            409,
            "incompatible_runs",
        )

    def test_storage_failure_uses_approved_error(self):
        with patch(
            "v2.backend.api.read_transaction",
            side_effect=sqlite3.OperationalError("database not accessible"),
        ):
            self.assert_problem(
                self.client.get(self.base + "/snapshot"), 503, "unavailable"
            )


class ApiServerTest(unittest.TestCase):
    def test_real_loopback_server_start_ready_close(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / "v2.sqlite3")
            store = Store(path)
            api = Api()
            try:
                info = fakes.fixture("run")
                run_id = info["spec"]["run_id"]
                store.start(
                    dict(info, state="running", ended_at=None), fakes.fixture("map")
                )
                store.write(fakes.fixture("frames")[0])
                with socket.socket() as sock:
                    sock.bind((c.HOST, 0))
                    port = sock.getsockname()[1]
                with patch.object(c, "API_PORT", port):
                    api.start(path, run_id)
                    self.assertIsNotNone(api._thread)
                    with httpx.Client(timeout=3, trust_env=False) as client:
                        response = client.get(
                            f"http://{c.HOST}:{port}{c.API_PREFIX}/runs/{run_id}/snapshot"
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json(), fakes.fixture("frames")[0])
                    api.close()
                    self.assertIsNone(api._thread)
                    api.close()
            finally:
                api.close()
                store.close()


if __name__ == "__main__":
    unittest.main()
