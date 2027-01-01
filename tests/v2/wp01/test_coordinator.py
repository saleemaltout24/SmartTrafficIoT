"""Run the real WP-01 loop against scripted peers without sockets or wall sleeps."""
from copy import deepcopy
import inspect
import json
import unittest
from unittest.mock import Mock, call, patch

from tests.v2.foundation import fakes
from v2.control import coordinator, lifecycle, run
from v2.shared import config as c, ports
from v2.shared.types import Frame, Request, RunInfo
from v2.shared.validation import matches, validate


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def relocate(record, j):
    return json.loads(json.dumps(record).replace("J01", j))


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.spec = dict(fakes.fixture("spec"), policy="fixed", horizon=4)
        self.run_id = self.spec["run_id"]
        self.clock = Clock()
        self.engine = fakes.Engine()
        self.bus = fakes.Bus()
        self.store = fakes.Store(c.DB_PATH)
        self.api = fakes.Api()
        self.trace = fakes.fixture("frames")
        self.actuators = {}
        self.red = self.trace[0]["statuses"][0]["plan"]
        self.log = Mock()
        for name in ("engine", "bus", "store", "api"):
            self.log.attach_mock(getattr(self, name), name)
        self.factory = Mock(side_effect=self.actuator)
        # WP-02 scenario files do not exist in the shared foundation checkout.
        def synthetic(spec):
            return dict(fakes.fixture("run"), spec=spec, state="running", ended_at=None)
        for name, value in [("metadata", synthetic), ("time", self.clock),
                            ("_make_actuator", self.factory)]:
            replacement = patch.object(coordinator, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def actuator(self, junction, run_id):
        j = junction["id"]
        actuator = fakes.Actuator(junction, run_id)
        # Fault tests deliberately refuse every start. No safety logic in the double.
        actuator.advance.side_effect = None
        actuator.advance.return_value = dict(self.red, junction_id=j)
        self.actuators[j] = actuator
        return actuator

    def execute(self):
        return run(self.spec, self.engine, self.bus, self.store, self.api)

    def frames(self):
        return [entry.args[0] for entry in self.store.write.call_args_list]

    def health(self):
        return [f["statuses"][0]["health"] for f in self.frames()]

    def commands(self, j="J01"):
        return [entry.args[-1] for entry in self.actuators[j].advance.call_args_list]

    def intercept(self, transform):
        drain = self.bus.drain.side_effect
        self.bus.drain.side_effect = lambda: transform(drain())

    def test_public_run_and_commit_order(self):
        signature = inspect.signature(ports.Run.__call__)
        self.assertEqual(inspect.signature(run), signature.replace(
            parameters=list(signature.parameters.values())[1:]))
        # The adaptive trace acknowledges an end. Baselines expire naturally.
        baseline = [dict(f["statuses"][0]["plan"]) for f in self.trace]
        for plan in baseline[12:15]:
            plan.update(cause="deadline", ack_id=None)
        self.factory.side_effect = None
        self.factory.return_value = self.actuator(self.engine.reset.return_value["junctions"][0], self.run_id)
        self.factory.return_value.advance.side_effect = baseline
        self.spec.update(policy="adaptive_v1", horizon=18)
        # The recorded actuator uses ten-second starts on both arms. Feed it
        # moving demand (one vehicle, zero stopped) at both baseline decisions.
        replay = self.engine.step.side_effect

        def step(tick, plans):
            result = replay(tick, plans)
            if tick in (1, 16):
                for sample in result["observations"][0]["samples"]:
                    sample.update(queue=0, wait_s=0, speed_mps=3 if sample["count"] else 0)
            return result

        self.engine.step.side_effect = step
        end = self.execute()
        self.assertTrue(matches(end, RunInfo))
        self.assertEqual(end["state"], "finished")
        self.assertEqual(self.clock.now, 18)
        self.assertEqual(self.factory.call_count, 1)
        self.assertEqual(self.engine.step.call_count, 18)
        self.assertEqual(self.api.committed.call_count, 18)
        self.store.finish.assert_called_once_with(end)
        self.assertEqual(self.store.start.call_args.args[0]["state"], "running")
        self.api.start.assert_called_once_with(c.DB_PATH, self.run_id)
        calls = [entry[0] for entry in self.log.mock_calls]
        self.assertLess(calls.index("store.start"), calls.index("api.start"))
        self.assertLess(calls.index("store.finish"), calls.index("api.close"))
        self.assertEqual([n for n in calls if n in ("engine.step", "store.write", "api.committed")],
                         ["engine.step", "store.write", "api.committed"]*18)
        for tick, frame in enumerate(self.frames()):
            self.assertTrue(matches(frame, Frame))
            self.assertEqual((frame["tick"], frame["time_s"]), (tick, tick+1))
            self.assertEqual(self.api.committed.call_args_list[tick], call(frame))
            self.assertEqual(frame["statuses"][0]["plan"], self.engine.step.call_args_list[tick].args[1][0])
        messages = [entry.args for entry in self.bus.publish.call_args_list]
        for topic, payload in messages:
            self.assertTrue(validate(topic, payload))
        for suffix in ("status", "events", "sensors"):
            self.assertEqual([p["tick"] for topic, p in messages if topic.endswith("/"+suffix)],
                             list(range(18)))
        requests = [p for topic, p in messages if topic.endswith("/command")]
        self.assertEqual([(p["tick"], p["phase"], p["duration_s"]) for p in requests],
                         [(2, "J01.PN", 10), (17, "J01.PE", 10)])
        self.assertLess(calls.index("api.committed"), calls.index("bus.publish"))

    def test_adaptive_v2_complete_shared_trace(self):
        self.spec = fakes.fixture("spec")
        self.factory.side_effect = fakes.Actuator
        result = self.execute()
        self.assertEqual((result["state"], result["spec"]["policy"]), ("finished", "adaptive_v2"))
        requests = [p for (topic, p), _ in self.bus.publish.call_args_list if topic.endswith("/command")]
        self.assertEqual(requests, fakes.fixture("commands"))
        self.assertEqual(len(self.frames()), self.spec["horizon"])
        for actual, expected in zip(self.frames(), self.trace):
            self.assertEqual(dict(actual, committed_at=expected["committed_at"]), expected)
        self.assertEqual(self.clock.now, 18)
        self.assert_closed()

    def scripted_extensions(self):
        # Insert two confirmed north extension ticks before the recorded clearance.
        # All signals come from a predeclared trace, independent of actual requests.
        self.spec.update(policy="adaptive_v2", horizon=20)
        plans = []
        for tick in range(20):
            source = tick if tick < 12 else (11 if tick < 14 else tick - 2)
            plan = deepcopy(self.trace[source]["statuses"][0]["plan"])
            if 12 <= tick < 14:
                plan.update(until=tick + 1, ack_id=f"J01_{tick}")
            elif tick >= 14:
                plan.update(since=plan["since"] + 2, until=plan["until"] + 2)
                if plan["ack_id"]:
                    plan["ack_id"] = f"J01_{tick}"
            plans.append(plan)
        actuator = self.actuator(self.engine.reset.return_value["junctions"][0], self.run_id)
        actuator.advance.side_effect = plans
        self.factory.side_effect = None
        self.factory.return_value = actuator

        def step(tick, plans):
            obs = deepcopy(self.trace[1 if tick < 13 else 16]["observations"][0])
            obs["tick"] = tick
            return dict(confirmed=plans, observations=[obs], events=[], vehicles=[], outcomes=[])

        self.engine.step.side_effect = step

    def test_adaptive_v2_extended_run(self):
        self.scripted_extensions()
        result = self.execute()
        self.assertEqual(result["state"], "finished")
        self.assertEqual(self.clock.now, 20)
        self.assertEqual(self.engine.step.call_count, 20)
        self.assertEqual(self.api.committed.call_count, 20)
        self.assertEqual(self.store.write.call_count, 20)
        self.assertEqual([(cmd["tick"], cmd["action"], cmd["phase"])
                          for cmd in self.commands() if cmd], [
            (2, "start", "J01.PN"), (12, "extend", "J01.PN"), (13, "extend", "J01.PN"),
            (14, "end", "J01.PN"), (19, "start", "J01.PE")])
        observed = [f["statuses"][0]["plan"] for f in self.frames()]
        self.assertEqual([p["until"] for p in observed[11:14]], [12, 13, 14])
        self.assertEqual([p["state"] for p in observed],
                         ["red"]*2 + ["green"]*12 + ["yellow"]*3 + ["red"]*2 + ["green"])
        self.assertEqual(self.health(), ["warming"] + ["ok"]*19)
        self.assert_closed()

    def test_extension_must_be_exactly_one_second(self):
        self.scripted_extensions()
        plans = list(self.factory.return_value.advance.side_effect)
        plans[12]["until"] += 1
        self.factory.return_value.advance.side_effect = plans
        with self.assertRaisesRegex(RuntimeError, "Unmatched extension"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 12)

    def test_extension_cannot_change_the_confirmed_signal_mask(self):
        self.scripted_extensions()
        plans = list(self.factory.return_value.advance.side_effect)
        plans[12]["signals"] = "rGGrrrrrrrrr"
        self.factory.return_value.advance.side_effect = plans
        with self.assertRaisesRegex(RuntimeError, "Unmatched continuing green"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 12)

    def test_extension_requires_matching_mqtt_echo(self):
        self.scripted_extensions()
        self.intercept(lambda batch: [(t, p) for t, p in batch if p.get("action") != "extend"])
        with self.assertRaisesRegex(RuntimeError, "Unmatched extension"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 12)
        self.assertEqual(self.store.write.call_count, 12)
        self.assertEqual(self.store.finish.call_args.args[0]["state"], "failed")
        self.assert_closed()

    def test_fixed_bounded_trace_and_clock_overrun(self):
        # Recorded acceptance, then unchanged fixed green through its deadline.
        self.spec["horizon"] = 32
        accepted = self.trace[2]["statuses"][0]["plan"]
        plans = [deepcopy(self.red) for _ in range(2)] + [
            dict(accepted, until=32, ack_id="J01_2" if t == 2 else None)
            for t in range(2, 32)
        ]
        actuator = fakes.Actuator(self.engine.reset.return_value["junctions"][0], self.run_id)
        actuator.advance.side_effect = plans
        self.factory.side_effect = None
        self.factory.return_value = actuator
        started = []

        def step(tick, plans):
            started.append(self.clock.now)
            if tick == 1:
                self.clock.sleep(1.5)
            obs = dict(self.trace[1]["observations"][0], tick=tick)
            return dict(confirmed=plans, observations=[obs], events=[], vehicles=[], outcomes=[])

        self.engine.step.side_effect = step
        self.assertEqual(self.execute()["state"], "finished")
        self.assertEqual(started[:4], [0, 1, 2.5, 3.5])
        self.assertEqual([f["tick"] for f in self.frames()], list(range(32)))
        commands = [item.args[-1] for item in actuator.advance.call_args_list if item.args[-1]]
        self.assertEqual([cmd["duration_s"] for cmd in commands], [30])

    def test_fixed_uses_echo_and_recomputes_when_start_refused(self):
        self.execute()
        self.assertEqual(self.health(), ["warming", "ok", "ok", "ok"])
        self.assertEqual(self.commands()[:2], [None, None])
        self.assertEqual([cmd["duration_s"] for cmd in self.commands()[2:]], [30, 30])
        self.assertEqual([cmd["command_id"] for cmd in self.commands()[2:]], ["J01_2", "J01_3"])

    def test_missing_observation_is_never_replaced_with_local_result(self):
        self.intercept(lambda batch: [(t, p) for t, p in batch
                                      if not (t.endswith("/sensors") and p["tick"] == 1)])
        self.execute()
        self.assertIsNone(self.commands()[2])
        self.assertEqual(self.health()[2], "timeout")
        self.assertFalse(self.actuators["J01"].advance.call_args_list[2].args[2])
        self.assertIsNotNone(self.commands()[3])
        self.assertEqual(len(self.frames()[1]["observations"]), 1)

    def test_retry_only_once_and_same_bytes(self):
        send = self.bus.publish.side_effect
        attempts = []

        def publish(topic, payload):
            if topic.endswith("/command") and payload["tick"] == 2:
                attempts.append((self.clock.now, json.dumps(payload)))
                if len(attempts) == 1:
                    return
            send(topic, payload)

        self.bus.publish.side_effect = publish
        self.execute()
        self.assertEqual([t for t, _ in attempts], [2, 2.125])
        self.assertEqual(attempts[0][1], attempts[1][1])
        self.assertEqual(self.commands()[2]["command_id"], "J01_2")
        self.assertEqual(self.clock.now, 4)

    def test_deadline_rejects_late_echo_and_previous_tick_replay(self):
        expired = []
        advances = []
        replay = self.engine.step.side_effect

        def delayed(batch):
            accepted = []
            for topic, msg in batch:
                if topic.endswith("/command") and msg["tick"] == 2:
                    expired.append((topic, msg))
                else:
                    accepted.append((topic, msg))
            if self.clock.now >= 2.25:
                accepted.extend(expired)
            return accepted

        def step(tick, plans):
            advances.append(self.clock.now)
            return replay(tick, plans)

        self.intercept(delayed)
        self.engine.step.side_effect = step
        self.execute()
        self.assertEqual(len(expired), 2)
        self.assertEqual(advances, [0, 1, 2.25, 3])
        self.assertEqual(self.health()[2], "timeout")
        self.assertIsNone(self.commands()[2])
        self.assertEqual(self.commands()[3]["tick"], 3)

    def test_duplicate_foreign_and_wrong_epoch_messages(self):
        def noisy(batch):
            messages = []
            for topic, msg in batch:
                if topic.endswith("/command"):
                    messages.extend([(topic, dict(msg, epoch=99)), (topic, dict(msg, v=1)),
                                     (topic, dict(msg, run_id=self.run_id[:-1]+"d"))])
                messages.extend([(topic, msg), (topic, deepcopy(msg))])
            return messages

        self.intercept(noisy)
        self.execute()
        self.assertEqual(self.actuators["J01"].advance.call_count, 4)
        self.assertEqual(self.commands()[2]["epoch"], 0)
        self.assertEqual(self.health()[2:], ["ok", "ok"])

    def test_conflicting_duplicate_fences_command(self):
        def conflict(batch):
            return batch + [(t, dict(p, duration_s=10)) for t, p in batch if t.endswith("/command")]

        self.intercept(conflict)
        self.execute()
        self.assertEqual(self.health()[2], "offline")
        self.assertEqual(self.actuators["J01"].advance.call_args_list[2], call(2, False, False, [], None))

    def test_delayed_sensor_arrives_before_retry(self):
        waiting = []

        def delay(batch):
            result = []
            for topic, msg in batch:
                if topic.endswith("/sensors") and msg["tick"] == 1:
                    waiting.append((topic, msg))
                else:
                    result.append((topic, msg))
            if self.clock.now >= 1.08:
                result.extend(waiting)
                waiting.clear()
            return result

        self.intercept(delay)
        self.execute()
        sends = [p for (t, p), _ in self.bus.publish.call_args_list if t.endswith("/sensors")]
        self.assertEqual(len(sends), 4)
        self.assertEqual(self.health()[2], "ok")
        self.assertIsNotNone(self.commands()[2])

    def test_generation_change_during_drain_invalidates_batch(self):
        def reconnect(batch):
            if any(t.endswith("/command") and p["tick"] == 2 for t, p in batch):
                self.bus.health.return_value = (True, 1)
            return batch

        self.intercept(reconnect)
        self.execute()
        self.assertEqual(self.health(), ["warming", "ok", "offline", "ok"])
        self.assertIsNone(self.commands()[2])

    def test_disconnect_and_postcommit_failure(self):
        send = self.bus.publish.side_effect

        def fail(topic, payload):
            if topic.endswith("/status") and payload["tick"] == 1:
                raise RuntimeError("publish failed")
            send(topic, payload)

        self.bus.publish.side_effect = fail
        self.execute()
        self.assertEqual(self.health(), ["warming", "ok", "offline", "ok"])
        self.assertIsNone(self.commands()[2])

    def test_broker_down_then_recovery_needs_new_readings(self):
        self.spec["horizon"] = 6
        self.bus.health.side_effect = lambda: (
            not 2 <= self.clock.now < 4, int(self.clock.now >= 2))
        self.execute()
        self.assertEqual(self.health(), ["warming", "ok", "offline", "offline", "offline", "ok"])
        self.assertEqual(self.commands()[2:5], [None]*3)
        self.assertEqual(self.commands()[5]["tick"], 5)

    def test_two_junctions_share_one_step_and_only_missing_sensor_retries(self):
        network = self.engine.reset.return_value
        network["junctions"].append(relocate(network["junctions"][0], "J02"))
        replay = self.engine.step.side_effect

        def step(tick, plans):
            result = replay(tick, plans)
            result["observations"].append(relocate(result["observations"][0], "J02"))
            return result

        self.engine.step.side_effect = step
        self.intercept(lambda batch: [(t, p) for t, p in batch
                                      if not (t.endswith("J02/sensors") and p["tick"] == 1)])
        with patch.object(coordinator, "Controller", wraps=coordinator.Controller) as factory:
            self.execute()
            self.assertEqual(factory.call_count, 2)
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual(self.engine.step.call_count, 4)
        for frame in self.frames():
            self.assertEqual([s["junction_id"] for s in frame["statuses"]], ["J01", "J02"])
        self.assertEqual(self.commands()[2]["command_id"], "J01_2")
        self.assertIsNone(self.commands("J02")[2])
        self.assertEqual(self.commands("J02")[3]["command_id"], "J02_3")
        actual = [p["junction_id"] for (topic, p), _ in self.bus.publish.call_args_list
                  if topic.endswith("/sensors") and p["tick"] == 1]
        self.assertEqual(actual, ["J01", "J02", "J02"])

    def test_schedule_and_api_idempotency_late_rejection_and_retention(self):
        request = {k: fakes.fixture("events")[4][k] for k in Request.__annotations__}
        request.update(at=2, end=4)
        self.spec["schedule"] = [request]
        late = dict(request, event_id="late", at=1)
        self.api.drain.side_effect = [[], [request, dict(request, at=3)], [late], []]
        seen = {}
        replay = self.engine.step.side_effect

        def events(tick, due):
            seen.update({e["event_id"]: e for e in due})
            if tick == 2:
                seen["block1"] = dict(seen["block1"], state="active", activated=2)
            return list(seen.values())

        def step(tick, plans):
            if tick == 3:
                seen["block1"] = dict(seen["block1"], state="cleared", resolved=4)
            return dict(replay(tick, plans), events=list(seen.values()))

        self.engine.events.side_effect = events
        self.engine.step.side_effect = step
        self.execute()
        batches = [entry.args[1] for entry in self.engine.events.call_args_list]
        self.assertEqual([len(batch) for batch in batches], [1, 0, 1, 0])
        self.assertEqual(batches[0][0]["state"], "scheduled")
        self.assertEqual(batches[2][0]["reason"], "late_event")
        self.assertNotIn("J01.N.T", self.actuators["J01"].advance.call_args_list[2].args[3])
        self.assertEqual(self.frames()[-1]["events"][0]["state"], "cleared")

    def test_persistence_failure_stops_before_api_and_telemetry(self):
        self.store.write.side_effect = [None, RuntimeError("rollback")]
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 2)
        self.assertEqual(self.api.committed.call_count, 1)
        self.assertEqual({entry.args[1]["tick"] for entry in self.bus.publish.call_args_list}, {0})
        self.assertEqual(self.store.finish.call_args.args[0]["state"], "failed")

    def test_mutated_readback_cannot_be_persisted(self):
        replay = self.engine.step.side_effect

        def wrong(tick, plans):
            plans[0]["signals"] = "G"*12
            return replay(tick, plans)

        self.engine.step.side_effect = wrong
        with self.assertRaisesRegex(RuntimeError, "Unconfirmed"):
            self.execute()
        self.store.write.assert_not_called()
        self.api.committed.assert_not_called()
        self.assertEqual(self.engine.red.call_count, 2)

    def test_unrequested_green_cannot_reach_engine(self):
        self.factory.side_effect = fakes.Actuator
        self.intercept(lambda batch: [(t, p) for t, p in batch if not t.endswith("/command")])
        with self.assertRaisesRegex(RuntimeError, "Unmatched green"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 2)
        self.assertEqual(self.store.write.call_count, 2)
        self.assert_closed()

    def test_startup_waits_for_subscription_before_tick_zero(self):
        self.bus.health.side_effect = lambda: (self.clock.now >= 0.1, 1)
        self.execute()
        self.assertAlmostEqual(self.clock.now, 4.1)
        self.assertEqual(self.health()[0], "warming")

    def test_incomplete_result_stops_without_writing(self):
        self.engine.step.side_effect = lambda tick, plans: dict(
            confirmed=plans, observations=[], events=[], vehicles=[], outcomes=[])
        with self.assertRaisesRegex(RuntimeError, "Incomplete simulation observations"):
            self.execute()
        self.store.write.assert_not_called()
        self.api.committed.assert_not_called()
        self.assert_closed()

    def test_metadata_hash_and_running_state(self):
        # Isolate bytes only. No scenario files in WP-01.
        from hashlib import sha256
        from pathlib import Path
        with patch.object(Path, "read_bytes", return_value=b"abc"):
            info = lifecycle.metadata(self.spec)
        expected = sha256()
        for name in ("demand.rou.xml", "detectors.add.xml", "network.net.xml",
                     "run.sumocfg", "timing.json"):
            expected.update(len(name).to_bytes(8, "big") + name.encode() + b"\0"*7 + b"\3abc")
        self.assertEqual(info["input_hash"], expected.hexdigest())
        self.assertTrue(matches(info, RunInfo))
        self.assertEqual(info["state"], "running")

    def test_startup_timeout(self):
        self.bus.health.return_value = (False, 0)
        with self.assertRaisesRegex(RuntimeError, "startup timed out"):
            self.execute()
        self.assertEqual(self.clock.now, 30)
        self.store.start.assert_not_called()
        self.engine.step.assert_not_called()
        self.assert_closed()

    def test_startup_error_and_independent_cleanup(self):
        self.api.start.side_effect = RuntimeError("API unavailable")
        self.engine.close.side_effect = RuntimeError("TraCI error")
        self.bus.close.side_effect = RuntimeError("disconnect failed")
        with self.assertRaisesRegex(RuntimeError, "API unavailable.*TraCI error.*disconnect failed"):
            self.execute()
        self.assertEqual(self.store.finish.call_args.args[0]["state"], "failed")
        self.engine.step.assert_not_called()
        self.assert_closed()

    def test_graceful_interrupt_does_not_report_completed_benchmark(self):
        self.api.drain.side_effect = [[], KeyboardInterrupt()]
        result = self.execute()
        self.assertEqual((result["state"], result["reason"]), ("failed", "interrupted"))
        self.assertEqual(self.store.write.call_count, 1)
        self.store.finish.assert_called_once_with(result)
        self.assert_closed()

    def assert_closed(self):
        for port in (self.bus, self.engine, self.api, self.store):
            port.close.assert_called_once_with()

    def disruption(self, kind, lane, at, end, terminal):
        self.scripted_extensions()
        request = dict(event_id="incident", junction_id="J01", kind=kind, at=at, end=end,
                       lane_id=lane, vehicle_id="em1" if kind == "ambulance" else None)
        self.spec.update(scenario=kind, demand_id=kind+"_42", schedule=[request])

        def snapshot(tick):
            event = dict(request, state="scheduled", activated=None, resolved=None, reason=None)
            if tick >= at:
                event.update(state="active", activated=at)
            if tick >= 14:
                event.update(state=terminal, resolved=14)
            return [event]

        def events(tick, due):
            self.assertEqual(due, snapshot(0) if tick == 0 else [])
            return snapshot(tick)

        def step(tick, plans):
            obs = deepcopy(self.trace[1]["observations"][0])
            obs["tick"] = tick
            for sample in obs["samples"]:
                count = 0
                if sample["lane_id"] == "J01.N.in.1":
                    count = 2
                if sample["lane_id"] == "J01.E.in.1" and tick >= 4:
                    count = 8
                sample.update(queue=count, count=count, wait_s=tick if count else 0,
                              exit_free_m=40, speed_mps=0)
            # Passage is observed at the end of the crossing step.
            after = snapshot(tick + 1 if kind == "ambulance" and tick == 13 else tick)
            vehicles, outcomes = [], []
            if kind == "ambulance" and tick >= at:
                if tick < 15:
                    vehicles.append(dict(id="em1", kind=kind, x=0, y=5*(12-tick), heading_deg=180,
                                         speed_mps=5, lane_id=lane if tick < 13 else None, wait_s=0))
                outcomes.append(dict(id="em1", kind=kind, origin="N", junction_id="J01",
                                     scheduled=at, entered=at, passed=14 if tick >= 13 else None,
                                     arrived=16 if tick >= 15 else None, wait_s=0))
            return dict(confirmed=plans, observations=[obs], events=after,
                        vehicles=vehicles, outcomes=outcomes)

        self.engine.events.side_effect = events
        self.engine.step.side_effect = step

    def assert_recovery(self, terminal, frame):
        self.assertEqual(self.execute()["state"], "finished")
        self.assertEqual(len(self.frames()), 20)
        self.assertEqual(self.api.committed.call_count, 20)
        self.assertEqual(self.engine.step.call_count, 20)
        self.assertEqual(self.frames()[frame-1]["events"][0]["state"], "active")
        self.assertEqual(self.frames()[frame]["events"][0]["state"], terminal)
        self.assertEqual([(cmd["tick"], cmd["action"], cmd["phase"])
                          for cmd in self.commands() if cmd], [
            (2, "start", "J01.PN"), (12, "extend", "J01.PN"), (13, "extend", "J01.PN"),
            (14, "end", "J01.PN"), (19, "start", "J01.PE")])
        self.assertEqual([f["statuses"][0]["plan"]["state"] for f in self.frames()],
                         ["red"]*2 + ["green"]*12 + ["yellow"]*3 + ["red"]*2 + ["green"])
        self.assert_closed()

    def test_ambulance_passage_and_normal_recovery(self):
        self.disruption("ambulance", "J01.N.in.1", 5, 20, "passed")
        self.assert_recovery("passed", 13)
        self.assertEqual(self.frames()[12]["vehicles"][0]["lane_id"], "J01.N.in.1")
        self.assertEqual(self.frames()[13]["outcomes"][0]["passed"], 14)
        self.assertEqual(self.frames()[-1]["outcomes"][0]["arrived"], 16)

    def test_exit_blockage_and_restored_service(self):
        self.disruption("blockage", "J01.W.out.1", 5, 14, "cleared")
        self.assert_recovery("cleared", 14)
        calls = self.actuators["J01"].advance.call_args_list
        for tick in range(1, 20):
            self.assertEqual("J01.E.T" in calls[tick].args[3], not 5 <= tick < 14)

    def test_closure_on_lit_link_rejects_unsafe_actuator_hold_before_minimum(self):
        self.disruption("blockage", "J01.N.in.1", 5, 14, "cleared")
        with self.assertRaisesRegex(RuntimeError, "Ineligible green"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 5)
        self.assertNotIn("J01.N.T", self.actuators["J01"].advance.call_args.args[3])
        self.assert_closed()

    def test_lost_ambulance_extension_cannot_reach_engine(self):
        self.disruption("ambulance", "J01.N.in.1", 5, 20, "passed")
        self.intercept(lambda batch: [(t, p) for t, p in batch if p.get("action") != "extend"])
        # The scripted actuator incorrectly claims a successful extension.
        with self.assertRaisesRegex(RuntimeError, "Unmatched extension"):
            self.execute()
        self.assertIsNone(self.commands()[12])
        self.assertEqual(self.engine.step.call_count, 12)
        self.assert_closed()

    def test_competing_ambulances_during_closure_and_reopening(self):
        self.disruption("blockage", "J01.W.out.1", 5, 14, "cleared")
        block = self.spec["schedule"][0]
        east = dict(block, kind="ambulance", event_id="a", vehicle_id="east",
                    lane_id="J01.E.in.1", end=20)
        north = dict(east, event_id="b", vehicle_id="north", lane_id="J01.N.in.1")
        self.spec["schedule"] = [east, north, block]
        events = self.engine.events.side_effect
        step = self.engine.step.side_effect

        def ambulances(tick):
            return [dict(req, state="scheduled" if tick < 5 else "active",
                         activated=None if tick < 5 else 5, resolved=None, reason=None)
                    for req in (east, north)]

        def before(tick, due):
            return ambulances(tick) + events(tick, due[2:])

        def after(tick, plans):
            result = step(tick, plans)
            pair = ambulances(tick)
            if tick == 19:
                pair[0].update(state="passed", resolved=20)
                pair[1].update(state="expired", resolved=20)
            if tick >= 5:
                result["outcomes"] = [
                    dict(id=vehicle, kind="ambulance", origin=arm, junction_id="J01",
                         scheduled=5, entered=5, passed=20 if tick == 19 and arm == "E" else None,
                         arrived=None, wait_s=0)
                    for vehicle, arm in (("east", "E"), ("north", "N"))]
            result["events"] = pair + result["events"]
            return result

        self.engine.events.side_effect = before
        self.engine.step.side_effect = after

        self.assertEqual(self.execute()["state"], "finished")
        self.assertEqual([cmd["action"] for cmd in self.commands() if cmd],
                         ["start", "extend", "extend", "end", "start"])
        self.assertEqual(self.commands()[19]["phase"], "J01.PE")
        self.assertEqual([e["state"] for e in self.frames()[-1]["events"]],
                         ["passed", "expired", "cleared"])

    def test_outage_during_ambulance_service_requires_red_then_fresh_restart(self):
        self.disruption("ambulance", "J01.N.in.1", 4, 20, "passed")
        self.bus.health.side_effect = lambda: (not 5 <= self.clock.now < 10, int(self.clock.now >= 5))
        plans = list(self.factory.return_value.advance.side_effect)
        for tick in range(5, 13):
            plans[tick] = dict(self.red, epoch=2, cause="fault", since=5, until=min(tick, 10)+3)
        for tick in range(13, 20):
            plans[tick] = dict(plans[2], epoch=3, since=13, until=23,
                               ack_id="J01_13" if tick == 13 else None)
        self.factory.return_value.advance.side_effect = plans
        self.assertEqual(self.execute()["state"], "finished")
        self.assertEqual(self.health()[5:13], ["offline"]*6 + ["ok"]*2)
        self.assertEqual(self.commands()[5:13], [None]*8)
        self.assertEqual(self.commands()[13]["command_id"], "J01_13")
        self.assertEqual(self.commands()[13]["phase"], "J01.PN")

    def test_missing_emergency_observation_recovers_before_deadline(self):
        self.disruption("ambulance", "J01.N.in.1", 5, 20, "passed")
        self.intercept(lambda batch: [(t, p) for t, p in batch
                                      if not (t.endswith("/sensors") and p["tick"] == 6)])
        self.assert_recovery("passed", 13)
        self.assertEqual(self.health()[7:9], ["timeout", "ok"])
        self.assertFalse(self.actuators["J01"].advance.call_args_list[7].args[2])
        self.assertIsNone(self.commands()[7])

    def test_terminal_event_cannot_be_reactivated(self):
        self.disruption("ambulance", "J01.N.in.1", 5, 20, "passed")
        events = self.engine.events.side_effect
        self.engine.events.side_effect = lambda t, due: events(13 if t == 14 else t, due)
        with self.assertRaisesRegex(RuntimeError, "terminal event"):
            self.execute()
        self.assertEqual(len(self.frames()), 14)

    def test_cumulative_outcomes_cannot_disappear(self):
        step = self.engine.step.side_effect
        self.engine.step.side_effect = lambda t, p: (dict(step(t, p), outcomes=[])
                                                      if t == 2 else step(t, p))
        with self.assertRaisesRegex(RuntimeError, "Cumulative outcome"):
            self.execute()
        self.assertEqual(len(self.frames()), 2)

    def test_clearance_must_preserve_the_green_mask(self):
        self.scripted_extensions()
        plans = list(self.factory.return_value.advance.side_effect)
        plans[14]["signals"] = "yrrrrrrrrrrr"
        self.factory.return_value.advance.side_effect = plans
        with self.assertRaisesRegex(RuntimeError, "Invalid yellow"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 14)

    def test_production_wiring_uses_shared_database_and_frozen_constructors(self):
        from v2.control.composition import run_scenario
        peers = {"v2.backend": Mock(Store=Mock(return_value=self.store), Api=Mock(return_value=self.api)),
                 "v2.simulation": Mock(Engine=Mock(return_value=self.engine)),
                 "v2.iot": Mock(Bus=Mock(return_value=self.bus))}
        with patch.dict("sys.modules", peers):
            self.assertEqual(run_scenario(self.spec)["state"], "finished")
        peers["v2.backend"].Store.assert_called_once_with(c.DB_PATH)
        self.api.start.assert_called_once_with(c.DB_PATH, self.run_id)

    def test_end_confirmation_must_have_a_live_echo(self):
        self.scripted_extensions()
        self.intercept(lambda batch: [(t, p) for t, p in batch if p.get("action") != "end"])
        with self.assertRaisesRegex(RuntimeError, "Unmatched end"):
            self.execute()
        self.assertEqual(self.engine.step.call_count, 14)

    def test_repeated_ambulance_runs_match_except_utc(self):
        self.disruption("ambulance", "J01.N.in.1", 5, 20, "passed")
        self.execute()
        self.disruption("ambulance", "J01.N.in.1", 5, 20, "passed")
        self.execute()
        frames = [dict(f, committed_at=None) for f in self.frames()]
        self.assertEqual(len(frames), 40)
        self.assertEqual(frames[:20], frames[20:])
