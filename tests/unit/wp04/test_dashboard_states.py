"""WP-04 phase 1: read model, entry point path and empty states."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import contracts
import dashboard
from wp04_fakes import (
    FIXTURE_NOW,
    FakeDatabase,
    make_complete_snapshot,
    make_open_run_without_ticks,
)


class DbPathTests(unittest.TestCase):
    def test_default_path_when_variable_is_unset(self):
        self.assertEqual(dashboard.resolve_db_path({}), config.DEFAULT_DB_PATH)
        self.assertEqual(dashboard.resolve_db_path({}), "traffic.sqlite3")

    def test_environment_variable_overrides_default(self):
        environ = {config.DASHBOARD_DB_ENV_VAR: "runs/demo.sqlite3"}
        self.assertEqual(dashboard.resolve_db_path(environ), "runs/demo.sqlite3")

    def test_empty_environment_variable_falls_back_to_default(self):
        environ = {config.DASHBOARD_DB_ENV_VAR: ""}
        self.assertEqual(dashboard.resolve_db_path(environ), config.DEFAULT_DB_PATH)

    def test_render_dashboard_default_matches_contract(self):
        default = dashboard.render_dashboard.__defaults__[0]
        self.assertEqual(default, "traffic.sqlite3")


class FixtureSnapshotTests(unittest.TestCase):
    """The fake snapshots must keep the contract's shapes."""

    def test_complete_snapshot_is_contract_shaped(self):
        snapshot = make_complete_snapshot()
        self.assertEqual(set(snapshot), contracts.DashboardSnapshot.__required_keys__)
        self.assertEqual(set(snapshot["run"]), contracts.RunInfo.__required_keys__)
        self.assertEqual(set(snapshot["metrics"]), contracts.Metrics.__required_keys__)
        self.assertTrue(contracts.validate_system_status(snapshot["system"]))
        self.assertTrue(contracts.validate_light_status(snapshot["lights"]))
        self.assertEqual(tuple(snapshot["readings"]), config.ROADS)
        for road, reading in snapshot["readings"].items():
            self.assertTrue(contracts.validate_sensor_reading(reading))
            self.assertEqual(reading["road"], road)
        ticks = {snapshot["system"]["tick"], snapshot["lights"]["tick"]}
        ticks |= {reading["tick"] for reading in snapshot["readings"].values()}
        self.assertEqual(ticks, {3})
        run_ids = {snapshot["run"]["run_id"], snapshot["system"]["run_id"], snapshot["lights"]["run_id"]}
        self.assertEqual(len(run_ids), 1)


class BuildViewTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "traffic.sqlite3")
        Path(self.db_path).touch()

    def tearDown(self):
        self.temp_dir.cleanup()

    def build(self, snapshot=None, error=None, db_path=None):
        FakeDatabase.reset(snapshot, error)
        return dashboard.build_view(db_path or self.db_path, FakeDatabase, now=FIXTURE_NOW)

    def test_missing_database_file_shows_waiting_without_opening(self):
        missing = str(Path(self.temp_dir.name) / "absent.sqlite3")
        view = self.build(db_path=missing)
        self.assertEqual(view.state, dashboard.STATE_NO_DATABASE)
        self.assertIn("Waiting", view.message)
        self.assertEqual(FakeDatabase.instances, [])
        self.assertFalse(Path(missing).exists())

    def test_missing_run_shows_waiting(self):
        view = self.build(snapshot=None)
        self.assertEqual(view.state, dashboard.STATE_NO_RUN)
        self.assertIsNone(view.snapshot)
        self.assertIn("Waiting", view.message)

    def test_open_run_without_ticks(self):
        view = self.build(snapshot=make_open_run_without_ticks())
        self.assertEqual(view.state, dashboard.STATE_WAITING_FOR_TICKS)
        self.assertIsNone(view.snapshot["system"])

    def test_complete_open_snapshot_is_active(self):
        view = self.build(snapshot=make_complete_snapshot())
        self.assertEqual(view.state, dashboard.STATE_ACTIVE)
        self.assertEqual(view.snapshot["system"]["tick"], 3)

    def test_ended_run_is_finished(self):
        view = self.build(snapshot=make_complete_snapshot(ended_at="2026-12-03T12:00:04.000Z"))
        self.assertEqual(view.state, dashboard.STATE_FINISHED)

    def test_ended_run_without_ticks_is_finished(self):
        snapshot = make_open_run_without_ticks()
        snapshot["run"]["ended_at"] = "2026-12-03T12:00:30.000Z"
        self.assertEqual(self.build(snapshot=snapshot).state, dashboard.STATE_FINISHED)

    def test_reader_is_opened_read_only_and_closed(self):
        self.build(snapshot=make_complete_snapshot())
        self.assertEqual(len(FakeDatabase.instances), 1)
        database = FakeDatabase.instances[0]
        self.assertEqual(database.path, self.db_path)
        self.assertTrue(database.read_only)
        self.assertTrue(database.closed)
        self.assertEqual(
            database.read_calls,
            [{"run_id": None, "history_ticks": config.DASHBOARD_HISTORY_TICKS}],
        )

    def test_reader_is_closed_after_sqlite_error(self):
        view = self.build(error=sqlite3.OperationalError("database is locked"))
        self.assertEqual(view.state, dashboard.STATE_READ_ERROR)
        self.assertIn("database is locked", view.message)
        self.assertTrue(FakeDatabase.instances[0].closed)

    def test_missing_wp05_module_does_not_crash(self):
        with mock.patch.dict(sys.modules, {"database": None}):
            view = dashboard.build_view(self.db_path)
        self.assertEqual(view.state, dashboard.STATE_READER_UNAVAILABLE)
        self.assertIn("WP-05", view.message)


class RenderTests(unittest.TestCase):
    """Check which Streamlit element each state uses, with Streamlit mocked."""

    def render(self, view):
        with mock.patch.object(dashboard, "st") as fake_st:
            dashboard.render_view(view)
        return fake_st

    def test_waiting_states_use_info(self):
        for state in (dashboard.STATE_NO_DATABASE, dashboard.STATE_NO_RUN):
            fake_st = self.render(dashboard.DashboardView(state, "Waiting"))
            fake_st.info.assert_called_once_with("Waiting")
            fake_st.columns.assert_not_called()

    def test_open_run_without_ticks_shows_run_summary(self):
        snapshot = make_open_run_without_ticks()
        view = dashboard.DashboardView(dashboard.STATE_WAITING_FOR_TICKS, "Run started", snapshot)
        fake_st = self.render(view)
        fake_st.info.assert_called_once()
        fake_st.columns.assert_called_once_with(5)

    def test_active_snapshot_shows_run_summary(self):
        view = dashboard.DashboardView(dashboard.STATE_ACTIVE, "Live run.", make_complete_snapshot())
        fake_st = self.render(view)
        fake_st.success.assert_called_once_with("Live run.")
        captions = " ".join(call.args[0] for call in fake_st.caption.call_args_list)
        self.assertIn(make_complete_snapshot()["run"]["run_id"], captions)

    def test_errors_use_error(self):
        fake_st = self.render(dashboard.DashboardView(dashboard.STATE_READ_ERROR, "boom"))
        fake_st.error.assert_called_once_with("boom")

    def test_render_dashboard_reads_given_path(self):
        with mock.patch.object(dashboard, "st"), \
                mock.patch.object(dashboard, "_live_view") as live_view:
            dashboard.render_dashboard("custom.sqlite3")
        live_view.assert_called_once_with("custom.sqlite3")


if __name__ == "__main__":
    unittest.main()
