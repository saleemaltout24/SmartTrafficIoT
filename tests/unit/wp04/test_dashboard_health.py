"""WP-04 phase 3: refresh, UTC display, stale and finished runs, read-only reads."""

import importlib
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import config
import dashboard
from wp04_fakes import (
    FIXTURE_NOW,
    STARTED_AT,
    FakeDatabase,
    make_complete_snapshot,
    make_open_run_without_ticks,
)

LAST_TICK_AT = datetime(2026, 12, 3, 12, 0, 3, tzinfo=timezone.utc)  # fixture tick 3
RUN_STARTED_AT = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
STALE_AFTER = timedelta(seconds=config.DASHBOARD_STALE_S)
JUST_OVER = timedelta(milliseconds=1)


class TimestampTests(unittest.TestCase):
    def test_wire_timestamp_is_parsed_as_utc(self):
        parsed = dashboard.parse_wire_timestamp("2026-12-03T12:00:03.000Z")
        self.assertEqual(parsed, LAST_TICK_AT)
        self.assertEqual(parsed.utcoffset(), timedelta(0))

    def test_utc_display_converts_other_zones(self):
        local = LAST_TICK_AT.astimezone(timezone(timedelta(hours=3)))
        self.assertEqual(dashboard.format_utc(local), "2026-12-03 12:00:03 UTC")

    def test_last_update_uses_tick_then_run_start(self):
        self.assertEqual(dashboard.last_update_timestamp(make_complete_snapshot()), "2026-12-03T12:00:03.000Z")
        self.assertEqual(dashboard.last_update_timestamp(make_open_run_without_ticks()), STARTED_AT)

    def test_clock_skew_never_gives_negative_age(self):
        age = dashboard.snapshot_age_s(make_complete_snapshot(), LAST_TICK_AT - timedelta(seconds=2))
        self.assertEqual(age, 0.0)


class StaleBoundaryTests(unittest.TestCase):
    """An open run is stale only when its last update is MORE than 5 s old."""

    def classify(self, snapshot, now):
        return dashboard.classify_snapshot(snapshot, now)

    def test_open_run_with_ticks_boundaries(self):
        snapshot = make_complete_snapshot()
        self.assertEqual(self.classify(snapshot, LAST_TICK_AT), dashboard.STATE_ACTIVE)
        self.assertEqual(self.classify(snapshot, LAST_TICK_AT + STALE_AFTER), dashboard.STATE_ACTIVE)
        self.assertEqual(self.classify(snapshot, LAST_TICK_AT + STALE_AFTER + JUST_OVER), dashboard.STATE_STALE)
        self.assertEqual(self.classify(snapshot, LAST_TICK_AT + timedelta(hours=1)), dashboard.STATE_STALE)

    def test_open_run_without_ticks_uses_start_time(self):
        snapshot = make_open_run_without_ticks()
        at_limit = RUN_STARTED_AT + STALE_AFTER
        self.assertEqual(self.classify(snapshot, at_limit), dashboard.STATE_WAITING_FOR_TICKS)
        self.assertEqual(self.classify(snapshot, at_limit + JUST_OVER), dashboard.STATE_STALE)

    def test_finished_run_is_historical_never_stale(self):
        snapshot = make_complete_snapshot(ended_at="2026-12-03T12:00:04.000Z")
        for now in (LAST_TICK_AT, LAST_TICK_AT + STALE_AFTER + JUST_OVER, LAST_TICK_AT + timedelta(days=3)):
            self.assertEqual(self.classify(snapshot, now), dashboard.STATE_FINISHED)

    def test_finished_run_without_ticks_is_historical(self):
        snapshot = make_open_run_without_ticks()
        snapshot["run"]["ended_at"] = "2026-12-03T12:00:30.000Z"
        self.assertEqual(self.classify(snapshot, RUN_STARTED_AT + timedelta(days=1)), dashboard.STATE_FINISHED)


class ViewMessageTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "traffic.sqlite3")
        Path(self.db_path).touch()

    def tearDown(self):
        self.temp_dir.cleanup()

    def build(self, snapshot, now):
        FakeDatabase.reset(snapshot)
        return dashboard.build_view(self.db_path, FakeDatabase, now=now)

    def test_stale_view_reports_age_and_keeps_last_snapshot(self):
        view = self.build(make_complete_snapshot(), LAST_TICK_AT + timedelta(seconds=12))
        self.assertEqual(view.state, dashboard.STATE_STALE)
        self.assertEqual(view.age_s, 12.0)
        self.assertIn("12 s", view.message)
        self.assertIn("last saved tick", view.message)
        self.assertEqual(view.snapshot["system"]["tick"], 3)

    def test_stale_run_without_ticks_mentions_run_start(self):
        view = self.build(make_open_run_without_ticks(), RUN_STARTED_AT + timedelta(seconds=9))
        self.assertEqual(view.state, dashboard.STATE_STALE)
        self.assertIn("run start", view.message)

    def test_finished_view_names_end_time_as_history(self):
        view = self.build(make_complete_snapshot(ended_at="2026-12-03T12:03:00.000Z"), FIXTURE_NOW)
        self.assertEqual(view.state, dashboard.STATE_FINISHED)
        self.assertIn("2026-12-03T12:03:00.000Z", view.message)
        self.assertIn("history", view.message)

    def test_live_view_has_age(self):
        view = self.build(make_complete_snapshot(), FIXTURE_NOW)
        self.assertEqual(view.state, dashboard.STATE_ACTIVE)
        self.assertEqual(view.age_s, 1.0)

    def test_without_now_the_real_clock_is_used(self):
        FakeDatabase.reset(make_complete_snapshot())
        later = LAST_TICK_AT + timedelta(minutes=1)
        with mock.patch.object(dashboard, "utc_now", return_value=later):
            view = dashboard.build_view(self.db_path, FakeDatabase)
        self.assertEqual(view.state, dashboard.STATE_STALE)


class RenderHealthTests(unittest.TestCase):
    def render(self, view):
        with mock.patch.object(dashboard, "st") as fake_st:
            dashboard.render_view(view)
        return fake_st

    def status_metric(self, fake_st):
        # Every mocked column is the same object, so find the Status call.
        calls = fake_st.columns.return_value.__getitem__.return_value.metric.call_args_list
        return next(call.args for call in calls if call.args[0] == "Status")

    def test_stale_uses_warning_and_stale_status(self):
        view = dashboard.DashboardView(dashboard.STATE_STALE, "Stale", make_complete_snapshot(), 9.0)
        fake_st = self.render(view)
        fake_st.warning.assert_called_once_with("Stale")
        self.assertEqual(self.status_metric(fake_st), ("Status", "Stale"))

    def test_finished_uses_info_and_historical_status(self):
        snapshot = make_complete_snapshot(ended_at="2026-12-03T12:00:04.000Z")
        fake_st = self.render(dashboard.DashboardView(dashboard.STATE_FINISHED, "Done", snapshot, 1.0))
        fake_st.info.assert_called_once_with("Done")
        self.assertEqual(self.status_metric(fake_st), ("Status", "Finished"))

    def test_live_status(self):
        view = dashboard.DashboardView(dashboard.STATE_ACTIVE, "Live", make_complete_snapshot(), 1.0)
        self.assertEqual(self.status_metric(self.render(view)), ("Status", "Live"))


class RefreshTests(unittest.TestCase):
    def test_live_view_is_a_fragment_rerun_every_refresh_interval(self):
        with mock.patch("streamlit.fragment") as fragment:
            fragment.return_value = lambda function: function
            importlib.reload(dashboard)
        try:
            fragment.assert_called_once_with(run_every=config.DASHBOARD_REFRESH_S)
            self.assertEqual(config.DASHBOARD_REFRESH_S, 1)
        finally:
            importlib.reload(dashboard)

    def test_each_refresh_shows_utc_now_and_rereads(self):
        now = datetime(2026, 12, 3, 12, 0, 4, tzinfo=timezone.utc)
        with mock.patch.object(dashboard, "st") as fake_st, \
                mock.patch.object(dashboard, "utc_now", return_value=now), \
                mock.patch.object(dashboard, "build_view") as build_view:
            build_view.return_value = dashboard.DashboardView(dashboard.STATE_NO_RUN, "Waiting")
            dashboard.refresh_view("traffic.sqlite3")
            dashboard.refresh_view("traffic.sqlite3")
        self.assertEqual(build_view.call_count, 2)
        captions = [call.args[0] for call in fake_st.caption.call_args_list]
        self.assertTrue(all("2026-12-03 12:00:04 UTC" in caption for caption in captions))


FULL_APP_SCRIPT = """
import sys
import types
import dashboard
from wp04_fakes import FakeDatabase, make_complete_snapshot
FakeDatabase.reset(make_complete_snapshot())
sys.modules["database"] = types.SimpleNamespace(Database=FakeDatabase)
try:
    dashboard.render_dashboard({db_path!r})
finally:
    del sys.modules["database"]
"""


class FullPageTests(unittest.TestCase):
    """Run render_dashboard in real Streamlit, with a fake WP-05 module."""

    def test_fragment_renders_old_fixture_run_as_stale(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = str(Path(temp_dir) / "traffic.sqlite3")
            Path(db_path).touch()
            from streamlit.testing.v1 import AppTest
            app = AppTest.from_string(FULL_APP_SCRIPT.format(db_path=db_path), default_timeout=30).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual([title.value for title in app.title], ["SmartTrafficIoT intersection"])
        self.assertTrue(any(caption.value.startswith("Now: ") and caption.value.count("UTC")
                            for caption in app.caption))
        self.assertEqual(len(app.warning), 1)
        self.assertIn("Stale", app.warning[0].value)
        self.assertIn(("Status", "Stale"), {(m.label, m.value) for m in app.metric})


class WriteGuardDatabase(FakeDatabase):
    """Fails the test if the dashboard calls any WP-05 writer method."""

    def _no_writes(self, *args, **kwargs):
        raise AssertionError("dashboard must not write to the database")

    initialize = start_run = write_tick = finish_run = _no_writes


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "traffic.sqlite3")
        connection = sqlite3.connect(self.db_path)
        connection.execute("CREATE TABLE marker (value INTEGER)")
        connection.commit()
        connection.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_repeated_refreshes_only_read(self):
        before = Path(self.db_path).read_bytes()
        files_before = sorted(path.name for path in Path(self.temp_dir.name).iterdir())
        WriteGuardDatabase.reset(make_complete_snapshot())
        with mock.patch("sqlite3.connect", side_effect=AssertionError("dashboard opened SQLite directly")):
            for second in range(10):
                now = LAST_TICK_AT + timedelta(seconds=second)
                dashboard.build_view(self.db_path, WriteGuardDatabase, now=now)
        self.assertEqual(len(WriteGuardDatabase.instances), 10)
        for database in WriteGuardDatabase.instances:
            self.assertTrue(database.read_only)
            self.assertTrue(database.closed)
        self.assertEqual(Path(self.db_path).read_bytes(), before)
        self.assertEqual(sorted(path.name for path in Path(self.temp_dir.name).iterdir()), files_before)


if __name__ == "__main__":
    unittest.main()
