"""WP-04 enhancement: graphical intersection, honest status and countdowns."""

import copy
import unittest
from unittest import mock
from xml.etree import ElementTree

import config
import contracts
import dashboard
from wp04_fakes import FakeDatabase, FIXTURE_NOW, make_complete_snapshot, make_history

ENDED_AT = "2026-12-03T12:00:04.000Z"


def set_phase(snapshot, phase, group=None, *, tick=20, started=20, green_s=None, ready=None):
    """Put contract-valid lights for one phase into a snapshot."""
    lights = snapshot["lights"]
    lights.update(
        phase=phase, active_group=group, tick=tick, phase_started_tick=started,
        next_group="ew" if group == "ns" else "ns", green_s=green_s, ready_since_tick=ready,
        lights={road: phase if group and road in config.GROUPS[group] else "red" for road in config.ROADS},
    )
    snapshot["system"]["tick"] = tick
    assert contracts.validate_light_status(lights), lights
    return snapshot


def set_degraded(snapshot):
    snapshot["system"].update(state="degraded", mqtt_ready=False, reason="mqtt_unavailable")
    return set_phase(snapshot, "all_red", started=18)


def set_queues(snapshot, *queues):
    for road, queue in zip(config.ROADS, queues):
        snapshot["readings"][road]["queue_length"] = queue
    return snapshot


def draw(snapshot, state=dashboard.STATE_ACTIVE):
    """Parse the drawing, which also proves the markup is well formed."""
    return ElementTree.fromstring(dashboard.intersection_html(snapshot, state))


def groups(root, name):
    return [g for g in root.iter("g") if g.get("class") == name]


def lit(root):
    """Lit lamp colors per road."""
    return {
        signal.get("data-road"): [c.get("data-color") for c in signal.iter("circle") if c.get("class") == "lamp on"]
        for signal in groups(root, "signal")
    }


def cars(root):
    drawn = [g.get("data-road") for g in groups(root, "vehicle")]
    return [drawn.count(road) for road in config.ROADS]


def text(root):
    return " ".join(root.itertext())


class RoadDrawingTests(unittest.TestCase):
    def test_all_four_roads_have_road_stop_line_signal_and_plate(self):
        root = draw(make_complete_snapshot())
        for name in ("road", "signal", "plate"):
            self.assertEqual([g.get("data-road") for g in groups(root, name)], list(config.ROADS))
        self.assertEqual(len([e for e in root.iter("line") if e.get("class") == "stop-line"]), 4)
        for road in config.ROADS:
            self.assertIn(road.upper(), text(root))

    def test_drawing_is_deterministic_and_leaves_the_snapshot_alone(self):
        snapshot = make_complete_snapshot()
        before = copy.deepcopy(snapshot)
        self.assertEqual(dashboard.intersection_html(snapshot, dashboard.STATE_ACTIVE),
                         dashboard.intersection_html(snapshot, dashboard.STATE_ACTIVE))
        self.assertEqual(snapshot, before)

    def test_only_signal_heads_use_signal_colors(self):
        self.assertFalse(set(dashboard.ROAD_COLORS.values()) & set(dashboard.SIGNAL_COLORS.values()))


class SignalTests(unittest.TestCase):
    def test_active_groups_light_the_applied_colors(self):
        for group, phase in (("ns", "green"), ("ns", "yellow"), ("ew", "green"), ("ew", "yellow")):
            with self.subTest(group=group, phase=phase):
                snapshot = set_phase(make_complete_snapshot(), phase, group, green_s=12)
                root = draw(snapshot)
                expected = {r: [phase if r in config.GROUPS[group] else "red"] for r in config.ROADS}
                self.assertEqual(lit(root), expected)
                self.assertIn(dashboard.GROUP_LABELS[group], text(root))
                items = dict(dashboard.phase_items(snapshot, dashboard.STATE_ACTIVE))
                self.assertEqual(items["Active group"], dashboard.GROUP_LABELS[group])
                self.assertEqual(items["Next group"], dashboard.GROUP_LABELS["ew" if group == "ns" else "ns"])

    def test_all_red(self):
        snapshot = set_phase(make_complete_snapshot(), "all_red")
        root = draw(snapshot)
        self.assertEqual(lit(root), {road: ["red"] for road in config.ROADS})
        self.assertIn("ALL RED", text(root))
        self.assertEqual(dict(dashboard.phase_items(snapshot, dashboard.STATE_ACTIVE))["Active group"], "None")

    def test_missing_lights_leave_every_lamp_off(self):
        snapshot = make_complete_snapshot()
        snapshot["lights"] = None
        root = draw(snapshot)
        self.assertEqual(lit(root), {road: [] for road in config.ROADS})
        self.assertIn("NO SIGNAL", text(root))
        self.assertEqual(dashboard.phase_items(snapshot, dashboard.STATE_ACTIVE), [])


class VehicleTests(unittest.TestCase):
    def test_one_car_per_waiting_vehicle(self):
        self.assertEqual(cars(draw(set_queues(make_complete_snapshot(), 0, 1, 5, 8))), [0, 1, 5, 8])

    def test_large_queues_are_capped_with_the_full_count_shown(self):
        root = draw(set_queues(make_complete_snapshot(), 9, 137, 0, 0))
        cap = dashboard.MAX_VISIBLE_VEHICLES
        self.assertEqual(cars(root), [cap, cap, 0, 0])
        self.assertEqual([g.get("data-queue") for g in groups(root, "plate")], ["9", "137", "0", "0"])
        self.assertIn("137", text(root))
        self.assertIn(f"+{137 - cap} not drawn", text(root))

    def test_missing_reading_is_unavailable_not_zero(self):
        snapshot = make_complete_snapshot()
        del snapshot["readings"]["west"]
        root = draw(snapshot)
        self.assertEqual(cars(root)[-1], 0)
        self.assertEqual(groups(root, "plate")[-1].get("data-queue"), "n/a")

    def test_every_car_stays_inside_the_drawing(self):
        vertical_room = dashboard.STOP_Y - dashboard.CAR_PITCH * dashboard.MAX_VISIBLE_VEHICLES
        self.assertGreaterEqual(vertical_room, 0)


class CountdownTests(unittest.TestCase):
    def timing(self, snapshot, state=dashboard.STATE_ACTIVE):
        return dashboard.phase_timing(snapshot, state)

    def test_green_and_yellow_count_down_from_the_stored_plan(self):
        for phase, length in (("green", 12), ("yellow", config.YELLOW_S)):
            for elapsed in (0, length - 1):
                snapshot = set_phase(make_complete_snapshot(), phase, "ns", tick=20, started=20 - elapsed, green_s=12)
                self.assertEqual(self.timing(snapshot).remaining_s, length - elapsed)

    def test_all_red_never_counts_down_to_green(self):
        snapshot = set_phase(make_complete_snapshot(), "all_red", started=19)
        self.assertEqual(self.timing(snapshot), dashboard.PhaseTiming("At least 1 s"))
        snapshot = set_phase(make_complete_snapshot(), "all_red", started=18, ready=20)
        self.assertEqual(self.timing(snapshot), dashboard.PhaseTiming("Awaiting command"))

    def test_mqtt_outage_is_held_red(self):
        timing = self.timing(set_degraded(make_complete_snapshot()))
        self.assertEqual(timing.text, "Held (no MQTT)")
        self.assertIsNone(timing.remaining_s)

    def test_data_that_is_not_live_has_no_countdown(self):
        snapshot = set_phase(make_complete_snapshot(), "green", "ns", green_s=12)
        for state in (dashboard.STATE_STALE, dashboard.STATE_FINISHED):
            self.assertIsNone(self.timing(snapshot, state).remaining_s)
            self.assertFalse([e for e in draw(snapshot, state).iter("text") if e.get("class") == "countdown"])

    def test_impossible_elapsed_time_is_unavailable(self):
        snapshot = set_phase(make_complete_snapshot(), "green", "ns", green_s=12)
        snapshot["lights"]["tick"] += 50
        self.assertEqual(self.timing(snapshot).text, dashboard.UNAVAILABLE)


class HonestStatusTests(unittest.TestCase):
    def view(self, state, snapshot):
        return dashboard.DashboardView(state, dashboard.state_message(state, snapshot, 9.0), snapshot, 9.0)

    def test_only_a_live_drawing_is_badged_live(self):
        snapshot = make_complete_snapshot()
        self.assertIn("LIVE", text(draw(snapshot)))
        for state, badge in ((dashboard.STATE_STALE, "STALE"), (dashboard.STATE_FINISHED, "FINISHED")):
            root = draw(snapshot, state)
            self.assertIn("not-live", root.get("class"))
            self.assertIn(badge, text(root))
            self.assertNotIn("LIVE", text(root))

    def test_health_and_mqtt_are_never_healthy_when_not_live(self):
        for state in (dashboard.STATE_STALE, dashboard.STATE_FINISHED):
            labels = dashboard.health_labels(self.view(state, make_complete_snapshot()))
            self.assertNotIn("Running", labels)
            self.assertNotIn("Connected", labels)
        live = self.view(dashboard.STATE_ACTIVE, make_complete_snapshot())
        self.assertEqual(dashboard.health_labels(live), ("Running", "Connected"))

    def test_mqtt_disconnection_warns(self):
        snapshot = set_degraded(make_complete_snapshot())
        view = self.view(dashboard.STATE_ACTIVE, snapshot)
        self.assertEqual(dashboard.health_labels(view), ("Degraded", "Disconnected"))
        self.assertIn("DEGRADED", text(draw(snapshot)))
        with mock.patch.object(dashboard, "st") as fake_st:
            dashboard.render_view(view)
        fake_st.success.assert_not_called()
        fake_st.warning.assert_called_once()
        self.assertIn("MQTT unavailable", fake_st.warning.call_args.args[0])

    def test_unreconciled_counts_show_an_error_instead_of_crashing(self):
        FakeDatabase.reset(error=ValueError("Vehicle counts do not reconcile"))
        view = dashboard.build_view(__file__, FakeDatabase, now=FIXTURE_NOW)
        self.assertEqual(view.state, dashboard.STATE_READ_ERROR)
        self.assertTrue(FakeDatabase.instances[0].closed)


class ChartAndMetricTests(unittest.TestCase):
    def test_chart_uses_the_shared_road_colors(self):
        figure = dashboard.queue_figure(dashboard.queue_history(make_history(0, 3)))
        self.assertEqual([t.line.color for t in figure.data], [dashboard.ROAD_COLORS[r] for r in config.ROADS])
        self.assertEqual(len({t.line.dash for t in figure.data}), 4)
        self.assertEqual(figure.layout.yaxis.range[0], 0)

    def test_chart_with_empty_queues_keeps_a_readable_axis(self):
        self.assertEqual(tuple(dashboard.queue_figure(dashboard.queue_history([])).layout.yaxis.range), (0, 5))

    def test_kpi_cards_cover_every_metric(self):
        shown = [label for row in dashboard.KPI_ROWS for label in row]
        expected = [label for label, _ in dashboard.metric_items(None)] + ["Remaining queue (vehicles)"]
        self.assertEqual(sorted(shown), sorted(expected))
        self.assertEqual(len(shown), len(contracts.Metrics.__required_keys__))

    def test_stylesheet_exists(self):
        self.assertTrue(dashboard.STYLESHEET.is_file())


if __name__ == "__main__":
    unittest.main()
