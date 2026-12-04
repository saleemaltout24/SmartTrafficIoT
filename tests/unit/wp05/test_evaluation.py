import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from config import ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE, DEFAULT_SEED, FIXED_GREEN_S, MIN_GREEN_S, ROADS
from database import Database
from evaluation import compare_runs, main
from test_database import bundle


FIXED_ID = "00000000-0000-0000-0000-000000000001"
ADAPTIVE_ID = "00000000-0000-0000-0000-000000000002"


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "traffic.sqlite3")
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.reader = Database(self.path, read_only=True)
        self.addCleanup(self.reader.close)

    def write_run(
        self, mode, run_id, *, ticks=19, finished=True, seed=DEFAULT_SEED,
        different_probabilities=False, variant=None,
    ):
        probabilities = dict.fromkeys(ROADS, 0.0) | {"north": 1.0, "east": 1.0}
        if different_probabilities:
            probabilities["south"] = 0.5
        self.db.start_run({
            "run_id": run_id, "mode": mode, "seed": seed, "arrival_probabilities": probabilities,
            "started_at": bundle(0)[0]["timestamp"], "ended_at": None,
        })
        north_queue = 0
        served = 0
        # At readiness on tick 2, the controller uses the tick 1 reading.
        adaptive_duration = MIN_GREEN_S + ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE * 2
        duration = FIXED_GREEN_S if mode == "fixed" else adaptive_duration
        for tick in range(ticks):
            system, lights, readings, departures = bundle(tick)
            system.update(run_id=run_id, mode=mode)
            lights["run_id"] = run_id
            if tick >= 3:
                lights["green_s"] = duration
            if tick >= 3 + duration:
                lights.update(
                    phase="yellow", phase_started_tick=3 + duration,
                    lights=dict.fromkeys(ROADS, "red") | {"north": "yellow", "south": "yellow"},
                )
            if variant == "missed_green" and tick == 3:
                lights.update(
                    phase="all_red", phase_started_tick=0, active_group=None, next_group="ns",
                    ready_since_tick=2, green_s=None, lights=dict.fromkeys(ROADS, "red"),
                )
            if variant == "unready_start" and tick == 0:
                system.update(mqtt_ready=False, reason="mqtt_unavailable")
            if variant == "wrong_start_health" and tick == 0:
                system.update(state="running", reason=None)
            if variant == "later_stale" and tick == 1:
                system.update(state="degraded", reason="sensor_stale")

            north_arrival = int(variant != "different_arrivals" or tick != 0)
            north_queue += north_arrival
            north_departure = int(lights["phase"] == "green" and north_queue > 0)
            if north_departure:
                arrival_tick = served + int(variant == "different_arrivals")
                departures.append({
                    "road": "north", "vehicle_id": 2 * arrival_tick + 1,
                    "arrival_tick": arrival_tick, "departure_tick": tick,
                })
                served += 1
                north_queue -= 1
            for reading in readings:
                reading["run_id"] = run_id
                if reading["road"] == "north":
                    reading.update(
                        arrivals=north_arrival, departures=north_departure, queue_length=north_queue,
                    )
                if reading["road"] == "east":
                    reading.update(arrivals=1, queue_length=tick + 1)
            self.db.write_tick(system, lights, readings, departures)
        if finished:
            self.db.finish_run(run_id, bundle(ticks)[0]["timestamp"])

    def assert_rejected(self, reason, **options):
        self.write_run("adaptive", ADAPTIVE_ID, **options)
        with self.assertRaisesRegex(ValueError, reason):
            compare_runs(self.reader, FIXED_ID, ADAPTIVE_ID)

    def test_eligible_seeded_pair_returns_hand_checked_metrics(self):
        self.write_run("fixed", FIXED_ID)
        self.write_run("adaptive", ADAPTIVE_ID)
        # 19 north and 19 east arrivals. Served north vehicles each wait 3 ticks.
        # East queue sums to 190. North sums to 54 in fixed and 57 in adaptive,
        # whose last two ticks are yellow.
        common = {"ticks": 19, "arrived": 38, "mean_wait_s": 3.0, "max_wait_s": 3}
        self.assertEqual(
            compare_runs(self.reader, FIXED_ID, ADAPTIVE_ID),
            {
                "fixed": common | {
                    "departed": 16, "remaining": 22, "throughput_vehicles_per_min": 960 / 19,
                    "mean_total_queue": 244 / 19,
                },
                "adaptive": common | {
                    "departed": 14, "remaining": 24, "throughput_vehicles_per_min": 840 / 19,
                    "mean_total_queue": 13.0,
                },
            },
        )

    def test_rejects_missing_reversed_and_unfinished_runs(self):
        self.write_run("fixed", FIXED_ID)
        with self.assertRaises(KeyError):
            compare_runs(self.reader, FIXED_ID, ADAPTIVE_ID)
        self.assert_rejected("finished adaptive run", finished=False)
        with self.assertRaisesRegex(ValueError, "finished fixed run"):
            compare_runs(self.reader, ADAPTIVE_ID, FIXED_ID)

    def test_rejects_different_seed(self):
        self.write_run("fixed", FIXED_ID)
        self.assert_rejected("same seed", seed=DEFAULT_SEED + 1)

    def test_rejects_different_probabilities(self):
        self.write_run("fixed", FIXED_ID)
        self.assert_rejected("same seed and arrival probabilities", different_probabilities=True)

    def test_rejects_unequal_tick_counts(self):
        self.write_run("fixed", FIXED_ID)
        self.assert_rejected("same tick count", ticks=4)

    def test_rejects_equal_runs_shorter_than_two_ticks(self):
        self.write_run("fixed", FIXED_ID, ticks=1)
        self.assert_rejected("at least two ticks", ticks=1)

    def test_accepts_ready_token_on_last_observed_tick(self):
        self.write_run("fixed", FIXED_ID, ticks=3)
        self.write_run("adaptive", ADAPTIVE_ID, ticks=3)
        self.assertEqual(compare_runs(self.reader, FIXED_ID, ADAPTIVE_ID)["adaptive"]["ticks"], 3)

    def test_rejects_unready_tick_zero(self):
        self.write_run("fixed", FIXED_ID, ticks=4)
        self.assert_rejected("unexpected health at tick 0", ticks=4, variant="unready_start")

    def test_rejects_tick_zero_without_sensor_staleness(self):
        self.write_run("fixed", FIXED_ID, ticks=4)
        self.assert_rejected("unexpected health at tick 0", ticks=4, variant="wrong_start_health")

    def test_rejects_degraded_tick_after_start(self):
        self.write_run("fixed", FIXED_ID, ticks=4)
        self.assert_rejected("unexpected health at tick 1", ticks=4, variant="later_stale")

    def test_rejects_missed_one_tick_command_delivery(self):
        self.write_run("fixed", FIXED_ID, ticks=4)
        self.assert_rejected("did not start green", ticks=4, variant="missed_green")

    def test_rejects_different_arrivals_on_same_road_and_tick(self):
        self.write_run("fixed", FIXED_ID, ticks=4)
        self.assert_rejected("Arrivals differ at tick 0 on north", ticks=4, variant="different_arrivals")

    def test_cli_exit_codes_and_output_streams(self):
        self.write_run("fixed", FIXED_ID, ticks=4)
        self.write_run("adaptive", ADAPTIVE_ID, ticks=4)
        args = ["--db", self.path, "--fixed", FIXED_ID, "--adaptive", ADAPTIVE_ID]
        for argv, expected in (
            (args, 0),
            (args[:-1] + ["unknown"], 1),
            (args[:-1] + [FIXED_ID], 1),
            (["--db", str(Path(self.path).with_name("missing.sqlite3")), *args[2:]], 1),
            (args[:-2], 2),
        ):
            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(argv=argv), redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(main(argv), expected)
                if expected == 0:
                    metrics = json.loads(stdout.getvalue())
                    self.assertEqual(set(metrics), {"fixed", "adaptive"})
                    self.assertEqual(metrics["fixed"]["remaining"], 7)
                    self.assertEqual(stderr.getvalue(), "")
                else:
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertTrue(stderr.getvalue())
