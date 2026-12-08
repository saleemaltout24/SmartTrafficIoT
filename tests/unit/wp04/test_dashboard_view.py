"""WP-04 phase 2: four-road view, queue history chart and run metrics."""

import json
import random
import tempfile
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

import config
import dashboard
from wp04_fakes import (
    make_complete_snapshot,
    make_history,
    make_open_run_without_ticks,
    make_reading,
)


class RoadRowTests(unittest.TestCase):
    def test_rows_follow_road_order_with_applied_colors_and_counts(self):
        rows = dashboard.road_rows(make_complete_snapshot())
        self.assertEqual([row.road for row in rows], list(config.ROADS))
        self.assertEqual([row.color for row in rows], ["green", "green", "red", "red"])
        self.assertEqual([row.arrivals for row in rows], [1, 1, 1, 1])
        self.assertEqual([row.departures for row in rows], [0, 0, 0, 0])
        self.assertEqual([row.queue_length for row in rows], [1, 2, 3, 4])

    def test_all_three_colors_are_shown_as_applied(self):
        snapshot = make_complete_snapshot()
        snapshot["lights"]["lights"] = {"north": "yellow", "south": "yellow", "east": "red", "west": "red"}
        colors = [row.color for row in dashboard.road_rows(snapshot)]
        self.assertEqual(colors, ["yellow", "yellow", "red", "red"])
        self.assertEqual(set(dashboard.COLOR_ICONS), set(config.LIGHT_STATES))

    def test_zero_departures_are_zero_not_missing(self):
        rows = dashboard.road_rows(make_complete_snapshot())
        self.assertTrue(all(row.departures == 0 for row in rows))
        self.assertEqual(dashboard._format_number(0), "0")

    def test_missing_lights_and_reading_are_marked_unknown(self):
        snapshot = make_complete_snapshot()
        snapshot["lights"] = None
        del snapshot["readings"]["west"]
        west = dashboard.road_rows(snapshot)[-1]
        self.assertEqual(west.color, dashboard.UNKNOWN_COLOR)
        self.assertIsNone(west.queue_length)


class QueueHistoryTests(unittest.TestCase):
    def test_history_is_split_by_road_in_tick_order(self):
        series = dashboard.queue_history(make_history(0, 4))
        self.assertEqual(list(series), list(config.ROADS))
        self.assertEqual(series["north"], ([0, 1, 2, 3, 4], [0, 1, 2, 3, 4]))
        self.assertEqual(series["west"], ([0, 1, 2, 3, 4], [3, 4, 5, 6, 7]))

    def test_unordered_rows_are_sorted_by_tick(self):
        history = make_history(0, 9)
        random.Random(7).shuffle(history)
        series = dashboard.queue_history(history)
        self.assertEqual(series["east"][0], list(range(10)))
        self.assertEqual(series["east"][1], [tick + 2 for tick in range(10)])

    def test_only_the_newest_60_ticks_are_kept(self):
        series = dashboard.queue_history(make_history(0, 99))
        for road in config.ROADS:
            ticks, queues = series[road]
            self.assertEqual(len(ticks), config.DASHBOARD_HISTORY_TICKS)
            self.assertEqual(ticks, list(range(40, 100)))
            self.assertEqual(len(queues), 60)

    def test_exactly_60_ticks_are_all_kept(self):
        series = dashboard.queue_history(make_history(5, 64))
        self.assertEqual(series["north"][0], list(range(5, 65)))

    def test_empty_history(self):
        series = dashboard.queue_history([])
        self.assertEqual(series, {road: ([], []) for road in config.ROADS})

    def test_figure_has_one_line_per_road(self):
        figure = dashboard.queue_figure(dashboard.queue_history(make_history(0, 2)))
        self.assertEqual([trace.name for trace in figure.data], ["North", "South", "East", "West"])
        self.assertEqual(list(figure.data[1].x), [0, 1, 2])
        self.assertEqual(list(figure.data[1].y), [1, 2, 3])


class MetricsTests(unittest.TestCase):
    def test_metrics_with_zero_departures_show_unavailable_waits(self):
        metrics = make_complete_snapshot()["metrics"]
        items = dict(dashboard.metric_items(metrics))
        self.assertEqual(items["Departed"], "0")
        self.assertEqual(items["Mean wait"], "n/a")
        self.assertEqual(items["Max wait"], "n/a")
        self.assertEqual(items["Throughput (veh/min)"], "0.0")
        self.assertEqual(dashboard.remaining_queue(metrics), "10")

    def test_full_metrics_are_formatted(self):
        metrics = {
            "ticks": 180, "arrived": 210, "departed": 200, "remaining": 10,
            "mean_wait_s": 12.345, "max_wait_s": 41,
            "throughput_vehicles_per_min": 66.667, "mean_total_queue": 8.25,
        }
        items = dict(dashboard.metric_items(metrics))
        self.assertEqual(items["Mean wait"], "12.3 s")
        self.assertEqual(items["Max wait"], "41 s")
        self.assertEqual(items["Throughput (veh/min)"], "66.7")
        self.assertEqual(items["Mean total queue (veh)"], "8.2")

    def test_all_nullable_metrics_null_with_zero_ticks(self):
        metrics = {
            "ticks": 0, "arrived": 0, "departed": 0, "remaining": 0,
            "mean_wait_s": None, "max_wait_s": None,
            "throughput_vehicles_per_min": None, "mean_total_queue": None,
        }
        items = dict(dashboard.metric_items(metrics))
        for label in ("Mean wait", "Max wait", "Throughput (veh/min)", "Mean total queue (veh)"):
            self.assertEqual(items[label], "n/a")
        self.assertEqual(dashboard.remaining_queue(metrics), "0")

    def test_missing_metrics_object(self):
        self.assertTrue(all(value == "n/a" for _, value in dashboard.metric_items(None)))
        self.assertEqual(dashboard.remaining_queue(None), "n/a")


APP_SCRIPT = """
import json
import dashboard
from wp04_fakes import FIXTURE_NOW, FakeDatabase
FakeDatabase.reset(json.loads({snapshot!r}))
dashboard.render_view(dashboard.build_view({db_path!r}, FakeDatabase, now=FIXTURE_NOW))
"""


class RenderedPageTests(unittest.TestCase):
    """Run the real Streamlit page headlessly with a fake database."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "traffic.sqlite3")
        Path(self.db_path).touch()

    def tearDown(self):
        self.temp_dir.cleanup()

    def run_page(self, snapshot):
        script = APP_SCRIPT.format(snapshot=json.dumps(snapshot), db_path=self.db_path)
        app = AppTest.from_string(script, default_timeout=30).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def test_complete_snapshot_renders_roads_chart_and_metrics(self):
        snapshot = make_complete_snapshot()
        snapshot["history"] = make_history(0, 3)
        app = self.run_page(snapshot)
        markdown = " ".join(element.value for element in app.markdown)
        for heading in ("🟢 North", "🟢 South", "🔴 East", "🔴 West"):
            self.assertIn(heading, markdown)
        metrics = {(m.label, m.value) for m in app.metric}
        self.assertIn(("Remaining queue (vehicles)", "10"), metrics)
        self.assertIn(("Mean wait", "n/a"), metrics)
        waiting = [m.value for m in app.metric if m.label == "Waiting queue"]
        self.assertEqual(waiting, ["1", "2", "3", "4"])
        self.assertEqual(len(app.get("plotly_chart")), 1)

    def test_open_run_without_ticks_has_no_road_view(self):
        app = self.run_page(make_open_run_without_ticks())
        self.assertEqual([m.value for m in app.metric if m.label == "Waiting queue"], [])
        self.assertEqual(len(app.get("plotly_chart")), 0)

    def test_empty_history_shows_message_instead_of_chart(self):
        snapshot = make_complete_snapshot()
        snapshot["history"] = []
        app = self.run_page(snapshot)
        self.assertIn("No queue history yet.", [info.value for info in app.info])
        self.assertEqual(len(app.get("plotly_chart")), 0)


if __name__ == "__main__":
    unittest.main()
