"""Real backend integrated with shared scripted peers; not native SUMO evidence."""

import json
import os
import socket
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from websockets.exceptions import ConnectionClosedOK
from websockets.sync.client import connect

from tests.v2.foundation import fakes
from v2.backend import Api, Store
from v2.backend.benchmark import collect_report
from v2.shared import config as c


class MockPeerIntegration(unittest.TestCase):
    def test_scripted_peers_to_store_http_and_websocket_end_to_end(self):
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / "integration.sqlite3")
            store, api = Store(path), Api()
            engine, bus = fakes.Engine(), fakes.Bus()
            try:
                info = fakes.fixture("run")
                spec = info["spec"]
                run = spec["run_id"]
                network = engine.reset(spec)
                bus.start(run, network)
                store.start(dict(info, state="running", ended_at=None), network)
                with socket.socket() as sock:
                    sock.bind((c.HOST, 0))
                    port = sock.getsockname()[1]
                with patch.object(c, "API_PORT", port):
                    api.start(path, run)
                    base = f"http://{c.HOST}:{port}{c.API_PREFIX}/runs/{run}"
                    ws_url = f"ws://{c.HOST}:{port}{c.API_PREFIX}/runs/{run}/stream"
                    with (
                        httpx.Client(timeout=5, trust_env=False) as client,
                        connect(
                            ws_url,
                            origin=c.UI_ORIGIN,
                            proxy=None,
                            open_timeout=5,
                            close_timeout=3,
                        ) as ws,
                    ):
                        request = dict(
                            event_id="block_test",
                            junction_id="J01",
                            kind="blockage",
                            at=4,
                            end=6,
                            lane_id="J01.E.in.1",
                            vehicle_id=None,
                        )
                        response = client.post(base + "/events", json=request)
                        self.assertEqual(response.status_code, 202)
                        self.assertEqual(api.drain(), [request])
                        self.assertEqual(api.drain(), [])
                        for fixture in fakes.fixture("frames"):
                            tick = fixture["tick"]
                            # The fixture is a scripted peer trace; do NOT implement a second controller.
                            plans = [s["plan"] for s in fixture["statuses"]]
                            event = dict(
                                request,
                                state="scheduled"
                                if tick < 4
                                else "active"
                                if tick < 6
                                else "cleared",
                                activated=None if tick < 4 else 4,
                                resolved=None if tick < 6 else 6,
                                reason=None,
                            )
                            due = engine.events(tick, [event])
                            result = engine.step(tick, plans)
                            self.assertEqual(result["confirmed"], plans)
                            frame = deepcopy(fixture)
                            frame.update(
                                observations=result["observations"],
                                vehicles=result["vehicles"],
                                outcomes=result["outcomes"],
                                events=due,
                            )
                            for status in frame["statuses"]:
                                bus.publish(
                                    c.topic(run, status["junction_id"], "status"),
                                    status,
                                )
                            for observation in frame["observations"]:
                                bus.publish(
                                    c.topic(run, observation["junction_id"], "sensors"),
                                    observation,
                                )
                            self.assertEqual(len(bus.drain()), 2)
                            store.write(frame)
                            api.committed(frame)
                            while True:
                                message = json.loads(ws.recv(timeout=5))
                                if message["type"] != "heartbeat":
                                    break
                            self.assertEqual(
                                message, {"v": 2, "type": "frame", "data": frame}
                            )
                            snapshot = client.get(base + "/snapshot")
                            self.assertEqual(snapshot.status_code, 200)
                            self.assertEqual(snapshot.json(), frame)
                            self.assertEqual(client.get(base + "/events").json(), due)
                        self.assertEqual(engine.step.call_count, 18)
                        self.assertEqual(
                            len(client.get(base + "/history?limit=60").json()), 18
                        )
                        store.finish(info)
                        api.close()
                        self.assertEqual(
                            json.loads(ws.recv(timeout=5)),
                            {"v": 2, "type": "finished", "data": info},
                        )
                        with self.assertRaises(ConnectionClosedOK) as caught:
                            ws.recv(timeout=5)
                        self.assertEqual(caught.exception.rcvd.code, 1000)
            finally:
                api.close()
                store.close()
                engine.close()
                bus.close()


@unittest.skipUnless(
    os.environ.get("SMARTTRAFFIC_V2_BENCHMARK_PLAN")
    and os.environ.get("SMARTTRAFFIC_V2_BENCHMARK_DB"),
    "await approved integrated SUMO benchmark plan and DB",
)
class IntegratedBenchmarkEvidence(unittest.TestCase):
    def test_completed_live_pilot_or_full_trios(self):
        plan = json.loads(
            Path(os.environ["SMARTTRAFFIC_V2_BENCHMARK_PLAN"]).read_text(
                encoding="utf-8"
            )
        )
        report = collect_report(os.environ["SMARTTRAFFIC_V2_BENCHMARK_DB"], plan)
        self.assertEqual(
            report["paired_runs"],
            report["expected_runs"],
            report["excluded_runs"] + report["incomplete_trios"],
        )
        self.assertEqual(report["complete_trios"], report["expected_trios"])
        self.assertTrue(report["comparisons"])
