# WP-05 V2 benchmark and integration runbook

This is preparation and verification, **not a measured SUMO performance report**. WP-05 storage, REST, WebSocket, evaluation and Analytics are independently testable. Live end-to-end validation awaits the approved integrated WP-01/02/03/04 revision. Do not publish fixture scores as actual results.

## Independent checks (available now)

From the repository root using the existing V2 virtual environment on Windows PowerShell:

```powershell
.\.venv-v2\Scripts\python.exe -m unittest discover -s tests/v2/wp05 -v
.\.venv-v2\Scripts\python.exe -m unittest discover -s tests/v2/integration -v
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark preview
npm.cmd run test:analytics --prefix frontend
```

`preview` regenerates **intended demand counts** with the contract's `random.Random(seed)` and two draws per road/second, and shows the 45-run matrix. No performance metric is produced. The integration suite drives a real local HTTP/WebSocket server and SQLite through the shared mock-peer traces. It intentionally skips the live-evidence check until a real benchmark plan and database are supplied.

## After team integration and explicit approval

1. Use one **clean, approved, integrated** revision. Never merge or commit directly to `main` or `develop-v2`. The WP-01 composition entry point `v2.control.composition.run_scenario(spec)` must be available and confirmed by the team; WP-05 does not instantiate simulation, bus or actuator itself. WP-02 owns all real scenario files. Verify the pinned native SUMO 1.20.0, matching TraCI, and a loopback Mosquitto broker on 1883. Close any previous API on port 8000. Do not run multiple simulations concurrently.
2. Create an initial **pilot** plan for balanced/seed 42, all three policies. It independently verifies ordered vehicle IDs, scheduled departures, origin/exit routes, the expected event schedule, and SHA-256 over the five required input filenames and bytes. The plan records three unique run IDs and the integrated revision. It refuses missing/changed inputs. It does not write WP-02 files.

```powershell
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark plan --pilot --output .venv-v2/benchmark/pilot-plan.json
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark execute --plan .venv-v2/benchmark/pilot-plan.json --logs .venv-v2/benchmark/pilot-logs
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark report --plan .venv-v2/benchmark/pilot-plan.json --db traffic-v2.sqlite3 --output-dir .venv-v2/benchmark/pilot-results
```

The pilot needs at least nine minutes of real simulation time (3 × 180 seconds), plus startup and checks. Use the approved browser launcher to verify live vehicles, confirmed colors, exact run/tick, event statuses, reconnect and Analytics. If a peer integration fails, investigate with that package rather than accepting incomplete results. The runner keeps logs, skips already recorded run IDs on a resume, stops on an exception without deleting runs, and never overwrites existing plan/report/log files. For an explicit retry, preserve the rejected run and its log and record a fresh run ID in a separately saved plan; do not erase or quietly replace excluded evidence.

3. Once the pilot succeeds, create the full plan and execute the 45 runs (5 scenarios × 3 policies × 3 seeds). The full batch needs at least 135 minutes at 1× plus retries. Pilot runs are separate evidence; the full plan generates fresh UUIDs. Keep the input manifest, logs, and database.

```powershell
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark plan --output .venv-v2/benchmark/full-plan.json
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark execute --plan .venv-v2/benchmark/full-plan.json --logs .venv-v2/benchmark/full-logs
.\.venv-v2\Scripts\python.exe -m v2.backend.benchmark report --plan .venv-v2/benchmark/full-plan.json --db traffic-v2.sqlite3 --output-dir .venv-v2/benchmark/full-results
```

The runner requires the clean plan revision and re-verifies hashes before execution. It invokes only WP-01's production composition; no fake clock or model substitution. The `report` step independently checks actual intended demand outcomes, geometry, revision, seeds, schedules, health, consecutive ticks, control safety, and matched input hashes. It writes JSON and Markdown with paired trios, per-seed V2 deltas, actual insertion/unfinished counts, unfavorable metrics, excluded runs, expired emergency events and coverage. Exit status 1 means incomplete coverage or a validation error; read the report or console error. Null metrics are not zero. No assumed winner.

4. Verify real evidence using the opt-in test. For pilot replace `full-plan.json` with `pilot-plan.json`.

```powershell
$env:SMARTTRAFFIC_V2_BENCHMARK_PLAN = "$PWD\.venv-v2\benchmark\full-plan.json"
$env:SMARTTRAFFIC_V2_BENCHMARK_DB = "$PWD\traffic-v2.sqlite3"
.\.venv-v2\Scripts\python.exe -m unittest discover -s tests/v2/integration -v
```

5. After review, archive actual result JSON/Markdown, approved input manifest and logs under WP-05 `docs/results/v2/`. Keep generated SQLite, environments and build output out of Git. Browser rendering, controller policy correctness, actual signal/TraCI safety, and full-system acceptance still require all affected packages' checks. Commit and push only after explicit approval.

## Independent verification record

At foundation revision `079927f`, with the WP-05 patches applied locally (uncommitted), 65 WP-05 Python tests passed, the mock-peer HTTP/SQLite/WebSocket integration passed, and one live benchmark evidence check was explicitly skipped pending team integration. The V2 foundation (13), V1 contract (13), and V1 database/evaluation (32) regressions passed. Analytics had 5 passing tests on Node 22, and the existing WP-04 seam and frontend build passed during Phase 4. No native SUMO benchmark was executed and no production performance outcome is claimed.
