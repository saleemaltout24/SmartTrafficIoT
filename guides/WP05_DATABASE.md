# WP-05 — SQLite Database, Testing and Performance Analysis

## Starting prompt for a fresh Codex session

```text
I am onboarding to WP-05 (SQLite Database, Testing and Performance Analysis), branch feature/database. Read AGENTS.md, CONTRACT.md and guides/WP05_DATABASE.md. Inspect the repository, Git status and current branch. In this first interaction, verify my environment (Python, Git, package prerequisites and the foundation tests), explain my responsibilities and file ownership, report blockers and integration concerns, and stop for my review. Make no edits or branch changes during onboarding.

After I approve a phase, focus exclusively on WP-05. Treat other packages as external dependencies. Check what exists before using it, and use contract-compatible mocks in tests for unfinished dependencies. Never independently change shared interfaces or implement another work package. Explain each step and its purpose, implement one phase at a time, run tests after each phase, and stop for my review before starting the next one. Never push directly to main. Report any blockers or integration concerns after each phase.
```

## Role and boundaries

SQLite stores a complete snapshot of each committed simulation tick so the dashboard can display it and the team can compare runs later. This package also owns end-to-end tests that show the separate components work together.

The designated branch is `feature/database`. The package is unassigned until the team agrees who will take it. Owned paths are `database.py`, `evaluation.py`, `tests/integration/`, and `tests/unit/wp05/`.

Keep changes in those paths. Leave other packages' files and tests, `AGENTS.md`, `CONTRACT.md`, `REQUIREMENTS.md`, `PLANS.md`, `README.md`, `config.py`, `contracts.py`, `requirements.txt`, `.gitignore`, shared fixtures and foundation tests, and onboarding guides outside your feature PR. Raise shared changes separately for team review.

## Public interfaces

These signatures are from [CONTRACT.md §3](../CONTRACT.md#3-exact-python-interfaces). Import shared types from `contracts` and constants from `config`.

```python
# database.py
class Database:
    def __init__(self, path: str, *, read_only: bool = False) -> None: ...
    def initialize(self) -> None: ...
    def start_run(self, run: RunInfo) -> None: ...
    def write_tick(
        self, system: SystemStatus, lights: LightStatus,
        readings: list[SensorReading], departures: list[Departure]
    ) -> None: ...
    def finish_run(self, run_id: str, ended_at: str) -> None: ...
    def read_dashboard(
        self, run_id: str | None = None, *, history_ticks: int = 60
    ) -> DashboardSnapshot | None: ...
    def read_metrics(self, run_id: str) -> Metrics: ...
    def close(self) -> None: ...

# evaluation.py
def compare_runs(db: Database, fixed_run_id: str, adaptive_run_id: str) -> dict[Mode, Metrics]: ...
def main(argv: list[str] | None = None) -> int: ...
```

### Inputs and outputs

Main supplies `RunInfo` and bundles of `SystemStatus`, `LightStatus`, four `SensorReading` records and `Departure` rows. `Database` returns `DashboardSnapshot | None` and `Metrics`. `compare_runs` returns metrics by `Mode`, and the evaluation CLI prints the JSON result for compatible runs. Follow the schema, transaction rules and eligibility checks in contract §§7–8.

### Dependencies and test doubles

WP-01 is the writer in the assembled app, WP-04 is the dashboard consumer, and WP-02/WP-03 supply traffic data through main. Build valid consecutive bundles in tests using the shared system, light and sensor fixtures as starting points. Match run IDs, UTC timestamps and ticks, include exactly one reading per road, and reconcile counts with departure rows. Use `tempfile.TemporaryDirectory` and a real SQLite file for separate writer/reader connections. Document integration cases while the application is missing, then run them with the real packages and broker.

## Development phases

Start from [START_HERE.md](START_HERE.md). After the environment check, paste one phase prompt at a time. Expect the package suite to have zero tests until you add the first test file. Review the diff and test result after each phase.

### Phase 1 — Schema and atomic storage

```text
Work on WP-05 phase 1 only. Read the contract and this guide. Implement Database initialization, run rows, tick writes, finish and close against the exact contract schema. Add tests for foreign keys, write validation, no partial rows after failure, and duplicate ticks. Use temporary databases. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A writer that commits complete consecutive tick bundles or rolls back the entire write.

### Phase 2 — Read models and metrics

```text
Work on WP-05 phase 2 only. Read the contract and this guide. Implement read_dashboard and read_metrics. Test latest-run ordering, no-run and empty cases, consistent read snapshots during writes, history order, wait arithmetic, throughput, queue totals and zero-tick/null cases. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — Stable outputs matching DashboardSnapshot and Metrics for dashboard and evaluation.

### Phase 3 — Evaluation and acceptance

```text
Work on WP-05 phase 3 only. Read the contract and this guide. Implement compare_runs and evaluation.py CLI using the paired-run preconditions in section 8. Test healthy and rejected seeded pairs with fixtures. Add integration tests under tests/integration/ as dependencies arrive, including loss and restart of the local broker, signal safety, and committed snapshot checks. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — Tested comparison and a reproducible integration suite, with live checks reported separately from isolated tests.

## Tests and troubleshooting

Run both commands from the repository root with the virtual environment active.

```sh
python -m unittest discover -s tests -p test_contracts.py -v
python -m unittest discover -s tests/unit/wp05 -v
```

Cover duplicate and inconsistent bundles, rollback, foreign keys, consistent snapshot reads in WAL mode, zero-tick metrics, immediate service, mean/max waits, conservation of vehicles, benchmark eligibility and all contract §9 end-to-end cases.

If a tick bundle is rejected, check its four roads, consecutive ticks, matching timestamps, and per-road departure counts. Use a temporary file rather than separate `:memory:` connections when checking reader/writer behavior. Report unavailable integration prerequisites and run integration discovery once tests and dependencies exist with `python -m unittest discover -s tests/integration -v`.

## Completion checklist

- [ ] Storage, atomicity and consistent concurrent reads are verified.
- [ ] Metrics match known waits and reconcile arrivals, departures and remaining vehicles.
- [ ] The comparison rejects ineligible runs and the CLI reports documented exit codes.
- [ ] Live integration evidence is recorded once the other packages and local broker are available.
- [ ] The foundation and package tests ran, and the PR lists checks that still need integration.
- [ ] The diff is confined to the package's paths.

## Commit, push and pull request

After claiming the package, use the branch and update workflow in [START_HERE.md](START_HERE.md). Review `git status --short` and `git diff`. Stage only changed owned files and package tests by explicit path. Review `git diff --cached`, then commit and push from your feature branch.

```sh
git commit -m "Implement WP-05 sqlite database, testing and performance analysis"
git push -u origin feature/database
```

Open a GitHub pull request with base `main` and compare `feature/database`. Include the interfaces you implemented, test commands and results, which dependencies were mocked, and any remaining integration checks. Use a draft PR if integration is still pending.

## University presentation

Show one complete tick as stored rows and explain why it commits atomically. Walk through a known wait calculation and compare two eligible runs, including remaining vehicles and any measured trade-offs.
