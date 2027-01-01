import json
import unittest

from tests.v2.foundation import generate, typescript
from tests.v2.foundation.fakes import fixture
from tests.v2.foundation.generate import J, RUN, command
from v2.shared import config as c, types as t
from v2.shared.validation import decode, eligible, fresh_observation, live_command, matches, valid_event, valid_junction, validate


class Contract(unittest.TestCase):
    def test_generated_assets(self):
        self.assertEqual(typescript.TARGET.read_text(), typescript.render())
        for name, data in generate.examples().items():
            self.assertEqual(fixture(name), data, name)

    def test_rest_and_stream(self):
        for name, schema in [("spec", t.Spec), ("run", t.RunInfo), ("frames", list[t.Frame]),
                             ("comparison", t.Comparison), ("ws", list[t.StreamMessage]),
                             ("map", t.Map), ("commands", list[t.Command])]:
            self.assertTrue(matches(fixture(name), schema), name)
        self.assertTrue(matches(fixture("api")["receipt"], t.Receipt))
        self.assertTrue(matches(fixture("api")["error"], t.ApiError))

    def test_geometry(self):
        j = fixture("map")["junctions"][0]
        self.assertEqual(len(j["lanes"]), 24)
        self.assertEqual([x["index"] for x in j["links"]], list(range(12)))
        self.assertEqual([(x["id"], x["from_lane"], x["to_lane"]) for x in j["links"]],
                         list(c.links(J)))
        for i in range(12):
            for k in range(12):
                self.assertEqual(j["conflicts"][i][k], i//3 != k//3)

    def test_unsafe_mapping_rejected(self):
        j = fixture("map")["junctions"][0]
        self.assertFalse(valid_junction(j, set()))
        self.assertFalse(valid_junction(j, {(0, 1)}))
        self.assertTrue(valid_junction(j, {(1, 4)}))
        j["conflicts"][1][4] = False
        self.assertFalse(valid_junction(j, {(1, 4)}))
        j = fixture("map")["junctions"][0]
        j["links"][0]["to_lane"] = j["links"][1]["to_lane"]
        self.assertFalse(valid_junction(j, {(1, 4)}))

    def test_wire(self):
        for i, frame in enumerate(fixture("frames")):
            self.assertEqual((frame["tick"], frame["time_s"]), (i, i+1))
            for suffix, key in [("sensors", "observations"), ("status", "statuses")]:
                msg = frame[key][0]
                self.assertEqual(msg["tick"], i)
                self.assertEqual(decode(c.topic(RUN, J, suffix), json.dumps(msg).encode()), msg)
        for cmd in fixture("commands"):
            self.assertTrue(validate(c.topic(RUN, J, "command"), cmd))

    def test_malformed(self):
        topic = c.topic(RUN, J, "command")
        good = fixture("commands")[0]
        raw = json.dumps(good).encode()
        for bad in [b'{"v":2,'+raw[1:], b'\xff', b'null', b'{', raw.replace(b'10}', b'NaN}')]:
            with self.assertRaises(ValueError):
                decode(topic, bad)
        with self.assertRaises(ValueError):
            decode(topic, raw, retained=True)
        for edit in (dict(v=2.0), dict(tick=True), dict(epoch=2**53), dict(duration_s=9),
                     dict(duration_s=41), dict(action="extend"), dict(epoch=-1)):
            self.assertFalse(validate(topic, dict(good, **edit)))
        for item in fixture("invalid"):
            suffix = "status" if item["reason"] == "conflict" else "command"
            self.assertEqual(validate(c.topic(RUN, J, suffix), item["payload"]), item["reason"] == "expiry")
        self.assertFalse(validate(topic.replace(J, "J02"), good))
        self.assertFalse(validate(topic, dict(good, run_id=RUN[:-1]+"d")))

    def test_clock_and_scope(self):
        observation = fixture("frames")[2]["observations"][0]
        for tick in range(6):
            self.assertEqual(fresh_observation(observation, RUN, J, tick), tick == 3)
        self.assertFalse(fresh_observation(observation, RUN, "J02", 3))
        self.assertFalse(fresh_observation(observation, RUN[:-1]+"d", J, 3))
        self.assertEqual(c.STEP_S, 1)
        self.assertEqual(c.WAIT_PRIORITY_S, 60)
        # A vehicle may remain queued beyond the priority trigger.
        observation["samples"][-1].update(count=1, queue=1, wait_s=61)
        self.assertTrue(fresh_observation(observation, RUN, J, 3))

    def test_sensor_membership(self):
        topic = c.topic(RUN, J, "sensors")
        msg = fixture("frames")[0]["observations"][0]
        for edit in [dict(queue=5), dict(speed_mps=float("inf")), dict(exit_free_m=-1),
                     dict(lane_id="J02.E.in.0"), dict(speed_mps=True)]:
            bad = [dict(msg["samples"][0], **edit)] + msg["samples"][1:]
            self.assertFalse(validate(topic, dict(msg, samples=bad)))
        self.assertFalse(validate(topic, dict(msg, samples=msg["samples"][:1]*12)))
        self.assertFalse(validate(topic, dict(msg, samples=[])))

    def test_events_and_eligibility(self):
        events = fixture("events")
        for event in events:
            self.assertTrue(valid_event(event))
            self.assertTrue(validate(c.topic(RUN, J, "events"), dict(**generate.header(180), events=[event])))
        self.assertFalse(valid_event(dict(events[1], vehicle_id=None)))
        self.assertFalse(valid_event(dict(events[5], state="passed")))
        j = fixture("map")["junctions"][0]
        msg = fixture("frames")[0]["observations"][0]
        self.assertEqual(eligible(j, msg, []), [x[0] for x in c.links(J)])
        self.assertNotIn("J01.N.T", eligible(j, msg, [events[5]]))
        self.assertIn("J01.N.T", eligible(j, msg, [events[6]]))
        self.assertNotIn("J01.N.T", eligible(j, msg, [dict(events[5], lane_id="J01.S.out.1")]))
        msg["samples"][0]["exit_free_m"] = 7.99
        self.assertNotIn("J01.E.R", eligible(j, msg, []))


class Timing(unittest.TestCase):
    def setUp(self):
        self.plans = [f["statuses"][0]["plan"] for f in fixture("frames")]

    def test_early_end_and_expiry(self):
        plan = dict(self.plans[2], until=32)
        self.assertFalse(live_command(command(11, "end", 1), RUN, 11, plan))
        self.assertTrue(live_command(command(12, "end", 1), RUN, 12, plan))
        for tick in (11, 13):
            self.assertFalse(live_command(command(12, "end", 1), RUN, tick, plan))
        for bad in [command(12, "end", 2), command(12, "end", 1, "E"),
                    command(12, "start", 1), command(12, "extend", 1)]:
            self.assertFalse(live_command(bad, RUN, 12, plan))

    def test_bounded_extension(self):
        plan = self.plans[2]
        for tick in range(12, 42):
            self.assertTrue(live_command(command(tick, "extend", 1), RUN, tick, plan))
            plan = dict(plan, until=tick+1)
        self.assertEqual(plan["until"]-plan["since"], 40)
        self.assertFalse(live_command(command(42, "extend", 1), RUN, 42, plan))

    def test_clearance_trace(self):
        self.assertEqual([p["state"] for p in self.plans],
                         ["red"]*2 + ["green"]*10 + ["yellow"]*3 + ["red"]*2 + ["green"])
        for tick in range(12, 17):
            plan = self.plans[tick]
            self.assertFalse(live_command(command(tick, "start", plan["epoch"], "E"), RUN, tick, plan))
        self.assertTrue(live_command(command(17, "start", 3, "E"), RUN, 17, self.plans[16]))
        for p in self.plans[12:15]:
            self.assertEqual(p["signals"], self.plans[11]["signals"].replace("G", "y"))

    def test_recovery_deadline(self):
        fault = dict(self.plans[0], since=4, until=7, epoch=2, cause="fault")
        for tick in range(4, 8):
            self.assertEqual(live_command(command(tick, "start", 2), RUN, tick, fault), tick == 7)
