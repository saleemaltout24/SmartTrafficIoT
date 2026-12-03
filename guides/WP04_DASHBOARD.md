# WP-04 — Streamlit Dashboard and Visualization

## Starting prompt for a fresh Codex session

```text
I am onboarding to WP-04 (Streamlit Dashboard and Visualization), branch feature/dashboard. Read AGENTS.md, CONTRACT.md and guides/WP04_DASHBOARD.md. Inspect the repository, Git status and current branch. In this first interaction, verify my environment (Python, Git, package prerequisites and the foundation tests), explain my responsibilities and file ownership, report blockers and integration concerns, and stop for my review. Make no edits or branch changes during onboarding.

After I approve a phase, focus exclusively on WP-04. Treat other packages as external dependencies. Check what exists before using it, and use contract-compatible mocks in tests for unfinished dependencies. Never independently change shared interfaces or implement another work package. Explain each step and its purpose, implement one phase at a time, run tests after each phase, and stop for my review before starting the next one. Never push directly to main. Report any blockers or integration concerns after each phase.
```

## Role and boundaries

The dashboard turns stored snapshots into a live view of traffic. It shows four roads, their actual signal colors, health, and queue history so the team can explain both what the simulator is doing and when its data was last updated.

The designated branch is `feature/dashboard`. The package is unassigned until the team agrees who will take it. Owned paths are `dashboard.py`, `assets/`, and `tests/unit/wp04/`.

Keep changes in those paths. Leave other packages' files and tests, `AGENTS.md`, `CONTRACT.md`, `REQUIREMENTS.md`, `PLANS.md`, `README.md`, `config.py`, `contracts.py`, `requirements.txt`, `.gitignore`, shared fixtures and foundation tests, and onboarding guides outside your feature PR. Raise shared changes separately for team review.

## Public interfaces

These signatures are from [CONTRACT.md §3](../CONTRACT.md#3-exact-python-interfaces). Import shared types from `contracts` and constants from `config`.

```python
# dashboard.py
def render_dashboard(db_path: str = "traffic.sqlite3") -> None: ...
```

### Inputs and outputs

`render_dashboard` uses the configured DB path and WP-05's read-only `Database.read_dashboard`. Its `DashboardSnapshot` contains `RunInfo`, optional `SystemStatus` and `LightStatus`, per-road `SensorReading` data, history, and optional `Metrics`. It renders Streamlit status and Plotly queue history without writing SQLite or connecting to MQTT.

### Dependencies and test doubles

WP-05 supplies the real reader. In tests, substitute a fake with the same constructor, `read_dashboard`, and `close` signatures as WP-05 in contract §3. The dashboard requests `Database(path, read_only=True)` and the fake returns `DashboardSnapshot | None` from `read_dashboard`. Use shared JSON light, system and sensor fixtures as parts of complete dashboard snapshots, with four road entries and a consistent run ID/tick. Supply synthetic run metadata and metrics. Keep fakes inside your test directory and use temporary files if a database fixture is needed.

## Development phases

Start from [START_HERE.md](START_HERE.md). After the environment check, paste one phase prompt at a time. Expect the package suite to have zero tests until you add the first test file. Review the diff and test result after each phase.

### Phase 1 — Read model and empty states

```text
Work on WP-04 phase 1 only. Read the contract and this guide. Implement render_dashboard and the Streamlit entry point using the contract’s default path and SMARTTRAFFIC_DB_PATH override. Test using a fake read-only database. Cover a missing run, an open run without ticks, and a complete snapshot. Keep missing WP-05 code from preventing isolated tests. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — An entry point and tested waiting/status states with fixture data.

### Phase 2 — Intersection and queue chart

```text
Work on WP-04 phase 2 only. Read the contract and this guide. Render all four applied colors, arrivals, departures and queues. Add Plotly queue history for the most recent 60 ticks plus run metrics and remaining queue. Test ordered histories, zero departures, and nullable metrics. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A clear four-road view and a chart based solely on the read model.

### Phase 3 — Refresh and health

```text
Work on WP-04 phase 3 only. Read the contract and this guide. Add one-second refresh with a Streamlit facility supported by requirements.txt. Show UTC, stale open runs after five seconds and finished runs as historical. Test boundary ages and verify reads remain read-only. Run a manual fixture-based preview. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A live dashboard view that distinguishes active, stale, waiting and finished states.

## Tests and troubleshooting

Run both commands from the repository root with the virtual environment active.

```sh
python -m unittest discover -s tests -p test_contracts.py -v
python -m unittest discover -s tests/unit/wp04 -v
```

Cover missing database/run, open run with no ticks, no departures, all four colors and counts, 60-tick history, stale versus finished, and read-only access. Test timestamps with a controlled clock. Treat `None` wait metrics as unavailable.

If the view stays empty, check the database path and whether the run has committed ticks. Once the reader exists, launch with `python -m streamlit run dashboard.py` from the repository root. For a custom path, use `export SMARTTRAFFIC_DB_PATH=...` on macOS or `$env:SMARTTRAFFIC_DB_PATH = '...'` in PowerShell.

## Completion checklist

- [ ] Waiting, running, degraded/stale and finished states render with fixture data.
- [ ] Every road shows its applied color and current counts.
- [ ] Plotly history and metrics refresh without database writes.
- [ ] No MQTT or other work-package implementations were added.
- [ ] The foundation and package tests ran, and the PR lists checks that still need integration.
- [ ] The diff is confined to the package's paths.

## Commit, push and pull request

After claiming the package, use the branch and update workflow in [START_HERE.md](START_HERE.md). Review `git status --short` and `git diff`. Stage only changed owned files and package tests by explicit path. Review `git diff --cached`, then commit and push from your feature branch.

```sh
git commit -m "Implement WP-04 streamlit dashboard and visualization"
git push -u origin feature/dashboard
```

Open a GitHub pull request with base `main` and compare `feature/dashboard`. Include the interfaces you implemented, test commands and results, which dependencies were mocked, and any remaining integration checks. Use a draft PR if integration is still pending.

## University presentation

Show the intersection view alongside the queue chart. Explain the difference between applied colors and requested lights, then demonstrate how a stale snapshot and a finished run appear.
