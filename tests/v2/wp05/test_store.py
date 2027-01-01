from contextlib import closing
"""Real SQLite tests independent of WP-01/02/03/04 implementations."""

import copy
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from tests.v2.foundation import fakes
from v2.backend import Store
from v2.backend.store import read_frame, read_run, read_transaction


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = str(Path(self.folder.name) / "traffic-v2.sqlite3")
        self.info = fakes.fixture("run")
        self.running = dict(self.info, state="running", ended_at=None)
        self.manifest = fakes.fixture("map")
        self.frames = fakes.fixture("frames")
        self.run = self.info["spec"]["run_id"]
        self.store = Store(self.path)
        self.addCleanup(self.store.close)

    def start(self):
        self.store.start(self.running, self.manifest)

    def counts(self):
        with read_transaction(self.path) as db:
            return {
                name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                for name in (
                    "runs",
                    "ticks",
                    "junctions",
                    "vehicles",
                    "outcomes",
                    "events",
                )
            }

    def test_all_fixture_frames_round_trip_and_reopen(self):
        self.assertIsNone(self.store.latest(self.run))
        self.start()
        self.assertIsNone(self.store.latest(self.run))
        for frame in self.frames:
            self.store.write(frame)
            self.assertEqual(self.store.latest(self.run), frame)
        self.store.finish(self.info)
        self.store.close()
        reopened = Store(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.latest(self.run), self.frames[-1])
        with read_transaction(self.path) as db:
            self.assertEqual(read_run(db, self.run), (self.info, self.manifest))
            for frame in self.frames:
                self.assertEqual(read_frame(db, self.run, frame["tick"]), frame)
        counts = self.counts()
        self.assertEqual(counts["ticks"], 18)
        self.assertEqual(counts["junctions"], 18)
        self.assertEqual(
            counts["outcomes"], sum(len(f["outcomes"]) for f in self.frames)
        )

    def test_schema_version_wal_foreign_keys_and_exact_tables(self):
        self.start()
        writer = self.store._connection
        self.assertEqual(writer.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(writer.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertEqual(writer.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(writer.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        self.assertEqual(
            set(self.counts()),
            {"runs", "ticks", "junctions", "vehicles", "outcomes", "events"},
        )
        with self.assertRaises(sqlite3.IntegrityError):
            writer.execute(
                "INSERT INTO vehicles VALUES (?,?,?,?)", (self.run, 99, "x", "{}")
            )
        with read_transaction(self.path) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM runs")

    def test_rejects_v1_and_unknown_files_without_modifying_them(self):
        for filename, setup in (
            ("v1.sqlite3", "CREATE TABLE runs (run_id TEXT, mode TEXT)"),
            ("unknown.sqlite3", "PRAGMA user_version=99"),
            ("spoof.sqlite3", "PRAGMA user_version=2; CREATE TABLE runs (x TEXT)"),
        ):
            path = Path(self.folder.name) / filename
            with closing(sqlite3.connect(path)) as db:
                db.executescript(setup)
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                Store(str(path))
            self.assertEqual(path.read_bytes(), before)
        data = Path(self.folder.name) / "notdb.sqlite3"
        data.write_bytes(b"not SQLite")
        with self.assertRaises(ValueError):
            Store(str(data))
        self.assertEqual(data.read_bytes(), b"not SQLite")

    def test_initialize_existing_blank_file(self):
        Path(self.path).touch()
        self.start()
        self.assertEqual(self.counts()["runs"], 1)

    def test_existing_logically_empty_sqlite_file(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("VACUUM")
        self.store.close()
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.assertIsNone(self.store.latest(self.run))
        self.start()
        self.assertEqual(self.counts()["runs"], 1)

    def test_two_junctions_are_committed_at_one_tick_or_not_at_all(self):
        first_junction = copy.deepcopy(self.manifest["junctions"][0])
        other = json.loads(json.dumps(first_junction).replace("J01", "J02"))
        for lane in other["lanes"]:
            for point in lane["shape"]:
                point[0] += 250
        network = copy.deepcopy(self.manifest)
        network["bounds"][2] += 250
        network["junctions"].append(other)
        self.store.start(self.running, network)
        frame = copy.deepcopy(self.frames[0])
        with self.assertRaises(RuntimeError):
            self.store.write(frame)
        self.assertEqual(self.counts()["ticks"], 0)
        status = json.loads(json.dumps(frame["statuses"][0]).replace("J01", "J02"))
        obs = json.loads(json.dumps(frame["observations"][0]).replace("J01", "J02"))
        for sample in obs["samples"]:
            sample.update(queue=0, count=0, speed_mps=0, wait_s=0)
        frame["statuses"].append(status)
        frame["observations"].append(obs)
        self.store.write(frame)
        self.assertEqual(self.counts()["junctions"], 2)
        self.assertEqual(self.store.latest(self.run), frame)

    def test_rejects_invalid_map_and_metadata_before_any_write(self):
        for change in (
            "missing_lane",
            "duplicate_link",
            "bad_bounds",
            "unsafe_conflict",
        ):
            m = copy.deepcopy(self.manifest)
            if change == "missing_lane":
                m["junctions"][0]["lanes"].pop()
            if change == "duplicate_link":
                m["junctions"][0]["links"][1] = m["junctions"][0]["links"][0]
            if change == "bad_bounds":
                m["bounds"][2] = m["bounds"][0]
            if change == "unsafe_conflict":
                m["junctions"][0]["conflicts"][0][3] = False
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.start(self.running, m)
        invalid = copy.deepcopy(self.running)
        invalid["input_hash"] = "not-a-hash"
        with self.assertRaises(ValueError):
            self.store.start(invalid, self.manifest)
        self.assertFalse(Path(self.path).exists())

    def test_duplicate_gap_wrong_scope_and_inactive_run_roll_back(self):
        self.start()
        baseline = self.counts()
        with self.assertRaises(RuntimeError):
            self.store.write(self.frames[1])
        self.assertEqual(self.counts(), baseline)
        self.store.write(self.frames[0])
        baseline = self.counts()
        for frame in (self.frames[0], self.frames[2]):
            with self.assertRaises(RuntimeError):
                self.store.write(frame)
        wrong = copy.deepcopy(self.frames[1])
        wrong["run_id"] = "12345678-1234-4234-8234-123456789abb"
        with self.assertRaises(RuntimeError):
            self.store.write(wrong)
        self.assertEqual(self.counts(), baseline)
        self.store.finish(dict(self.info, state="failed", reason="interrupted"))
        with self.assertRaises(RuntimeError):
            self.store.write(self.frames[1])
        self.assertEqual(self.counts(), baseline)

    def test_rejects_invalid_frame_children_without_partial_rows(self):
        self.start()
        original = self.frames[0]
        mutations = {
            "no_status": lambda f: f["statuses"].clear(),
            "wrong_tick": lambda f: f["observations"][0].update(tick=1),
            "duplicate_vehicle": lambda f: f["vehicles"].append(f["vehicles"][0]),
            "unknown_lane": lambda f: f["vehicles"][0].update(lane_id="J02.N.in.1"),
            "bad_queue": lambda f: f["observations"][0]["samples"][0].update(queue=99),
            "missing_outcome": lambda f: f["outcomes"].clear(),
            "invalid_time": lambda f: f.update(time_s=2),
            "unknown_field": lambda f: f.update(unapproved=1),
            "invalid_wait": lambda f: f["vehicles"][0].update(wait_s=-1),
            "unsafe_plan": lambda f: f["statuses"][0]["plan"].update(
                signals="GGGGGGrrrrrr"
            ),
            "exit_space": lambda f: f["observations"][0]["samples"][0].update(
                exit_free_m=9999
            ),
        }
        baseline = self.counts()
        for name, mutate in mutations.items():
            frame = copy.deepcopy(original)
            mutate(frame)
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                self.store.write(frame)
            self.assertEqual(self.counts(), baseline)
        self.store.write(original)
        self.assertEqual(self.store.latest(self.run), original)

    def test_cumulative_outcome_cannot_disappear_or_rewrite_times(self):
        self.start()
        self.store.write(self.frames[0])
        f = copy.deepcopy(self.frames[1])
        f["vehicles"] = []
        f["outcomes"] = []
        with self.assertRaises(RuntimeError):
            self.store.write(f)
        f = copy.deepcopy(self.frames[1])
        f["outcomes"][0]["entered"] = 1
        with self.assertRaises(RuntimeError):
            self.store.write(f)
        self.store.write(self.frames[1])
        self.assertEqual(self.store.latest(self.run), self.frames[1])

    def test_late_child_insert_failure_rolls_back_all_tables_then_retry(self):
        self.start()
        self.store.write(self.frames[0])
        baseline = self.counts()
        writer = self.store._connection
        writer.execute(
            "CREATE TRIGGER fail_child BEFORE INSERT ON outcomes WHEN NEW.tick=1 BEGIN SELECT RAISE(ABORT,'injected child failure'); END"
        )
        with self.assertRaisesRegex(RuntimeError, "injected child failure"):
            self.store.write(self.frames[1])
        self.assertEqual(self.counts(), baseline)
        self.assertEqual(self.store.latest(self.run), self.frames[0])
        writer.execute("DROP TRIGGER fail_child")
        self.store.write(self.frames[1])
        self.assertEqual(self.store.latest(self.run), self.frames[1])

    def test_reader_pins_snapshot_during_writer_commit(self):
        self.start()
        self.store.write(self.frames[0])
        with read_transaction(self.path) as db:
            self.assertEqual(read_frame(db, self.run), self.frames[0])
            self.store.write(self.frames[1])
            self.assertEqual(read_frame(db, self.run), self.frames[0])
            self.assertIsNone(read_frame(db, self.run, 1))
        self.assertEqual(self.store.latest(self.run), self.frames[1])

    def test_writer_lazily_opens_in_coordinator_thread(self):
        failures = []

        def coordinator():
            try:
                self.start()
                self.store.write(self.frames[0])
                self.store.close()
            except Exception as exc:
                failures.append(exc)

        task = Thread(target=coordinator)
        task.start()
        task.join(timeout=5)
        self.assertFalse(task.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(self.store.latest(self.run), self.frames[0])

    def test_terminal_metadata_immutable_and_failure_reason(self):
        self.start()
        self.store.write(self.frames[0])
        invalid = dict(self.info, state="failed", reason=None)
        with self.assertRaises(RuntimeError):
            self.store.finish(invalid)
        invalid = copy.deepcopy(self.info)
        invalid["spec"]["seed"] = 99
        with self.assertRaises(RuntimeError):
            self.store.finish(invalid)
        self.store.finish(self.info)
        self.store.finish(self.info)
        with self.assertRaises(RuntimeError):
            self.store.finish(dict(self.info, state="failed", reason="changed"))
        with read_transaction(self.path) as db:
            self.assertEqual(read_run(db, self.run)[0], self.info)

    def test_scheduled_and_terminal_event_snapshots_persist(self):
        e = fakes.fixture("events")[4]
        request = {
            k: e[k]
            for k in (
                "event_id",
                "junction_id",
                "kind",
                "at",
                "end",
                "lane_id",
                "vehicle_id",
            )
        }
        request.update(at=0, end=2)
        info = copy.deepcopy(self.running)
        info["spec"]["schedule"] = [request]
        self.store.start(info, self.manifest)
        first = copy.deepcopy(self.frames[0])
        first["events"] = [
            dict(request, state="active", activated=0, resolved=None, reason=None)
        ]
        second = copy.deepcopy(self.frames[1])
        second["events"] = [
            dict(request, state="cleared", activated=0, resolved=2, reason=None)
        ]
        self.store.write(first)
        self.store.write(second)
        self.assertEqual(self.store.latest(self.run)["events"], second["events"])
        third = copy.deepcopy(self.frames[2])
        with self.assertRaises(RuntimeError):
            self.store.write(third)
        third["events"] = second["events"]
        self.store.write(third)
        self.assertEqual(self.counts()["events"], 3)


if __name__ == "__main__":
    unittest.main()
