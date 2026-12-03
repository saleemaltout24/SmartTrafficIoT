# WP-02 — Traffic Simulation and Virtual IoT Sensors

## Starting prompt for a fresh Codex session

```text
I am onboarding to WP-02 (Traffic Simulation and Virtual IoT Sensors), branch feature/simulation. Read AGENTS.md, CONTRACT.md and guides/WP02_SIMULATION.md. Inspect the repository, Git status and current branch. In this first interaction, verify my environment (Python, Git, package prerequisites and the foundation tests), explain my responsibilities and file ownership, report blockers and integration concerns, and stop for my review. Make no edits or branch changes during onboarding.

After I approve a phase, focus exclusively on WP-02. Treat other packages as external dependencies. Check what exists before using it, and use contract-compatible mocks in tests for unfinished dependencies. Never independently change shared interfaces or implement another work package. Explain each step and its purpose, implement one phase at a time, run tests after each phase, and stop for my review before starting the next one. Never push directly to main. Report any blockers or integration concerns after each phase.
```

## Role and boundaries

The simulator creates virtual vehicles, queues them on four roads, and moves them through the intersection when their lights are green. The sensor function reports what happened on each road. These two components supply repeatable traffic data for the controller, dashboard, and performance evaluation.

The designated branch is `feature/simulation`. The package is unassigned until the team agrees who will take it. Owned paths are `simulation.py`, `sensors.py`, and `tests/unit/wp02/`.

Keep changes in those paths. Leave other packages' files and tests, `AGENTS.md`, `CONTRACT.md`, `REQUIREMENTS.md`, `PLANS.md`, `README.md`, `config.py`, `contracts.py`, `requirements.txt`, `.gitignore`, shared fixtures and foundation tests, and onboarding guides outside your feature PR. Raise shared changes separately for team review.

## Public interfaces

These signatures are from [CONTRACT.md §3](../CONTRACT.md#3-exact-python-interfaces). Import shared types from `contracts` and constants from `config`.

```python
# simulation.py
class TrafficSimulation:
    def __init__(self, seed: int, arrival_probabilities: dict[Road, float]) -> None: ...
    def step(self, tick: int, lights: Lights) -> TickResult: ...

# sensors.py
def build_readings(
    run_id: str, tick: int, timestamp: str, result: TickResult
) -> list[SensorReading]: ...
```

### Inputs and outputs

`TrafficSimulation` receives a seed and per-road arrival probabilities, then a consecutive tick and `Lights`. It returns `TickResult` with a `RoadSample` for each road and a list of `Departure` records. `build_readings` converts that result into four `SensorReading` dictionaries in `ROADS` order using the supplied run ID, tick, and timestamp. Main publishes them.

### Dependencies and test doubles

WP-03 owns applied lights and WP-01 owns the ticks and publishes readings. Feed your component plain maps of the four colors, such as `light_status.json`’s `lights` field or all-red. Use explicit tick numbers and probabilities of 0 or 1 for examples with known outcomes. Use `sensor_reading.json` to compare field names and validate your output using `validate_sensor_reading`. If testing topic routing around your output, use a test-only recording callable and `SENSOR_TOPICS` without adding a parameter to `build_readings`.

## Development phases

Start from [START_HERE.md](START_HERE.md). After the environment check, paste one phase prompt at a time. Expect the package suite to have zero tests until you add the first test file. Review the diff and test result after each phase.

### Phase 1 — Seeded arrivals

```text
Work on WP-02 phase 1 only. Read the contract and this guide. Implement the TrafficSimulation constructor and arrivals-only all-red cases. Validate probabilities and enforce consecutive ticks beginning at zero. Keep a private random.Random and draw once per road in ROADS order, even for probabilities 0 and 1. Add deterministic tests. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — Predictable per-road queue growth and run-local vehicle IDs.

### Phase 2 — FIFO service

```text
Work on WP-02 phase 2 only. Read the contract and this guide. Complete step with applied light validation and FIFO discharge after arrivals. Allow at most one departure per green road per tick and zero on yellow or red. Test ID/arrival tick order and show identical arrival streams for the same seed under different light histories. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — TickResult includes accurate samples and departure records without negative queues.

### Phase 3 — Virtual readings

```text
Work on WP-02 phase 3 only. Read the contract and this guide. Implement build_readings in sensors.py from TickResult using shared types and constants. Test exactly four contract-valid readings in road order, correct counts, and road-to-topic routing using SENSOR_TOPICS in tests. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — Pure sensor conversion usable by main without changing either public signature.

## Tests and troubleshooting

Run both commands from the repository root with the virtual environment active.

```sh
python -m unittest discover -s tests -p test_contracts.py -v
python -m unittest discover -s tests/unit/wp02 -v
```

Cover missing or invalid roads/colors in the input map, probabilities outside [0, 1], first/repeated/skipped ticks, FIFO with an older vehicle waiting, immediate service, green-only discharge, nonnegative queues, and agreement between departure records and counts.

If the same seed produces different arrivals when lights change, check for extra or skipped random draws. If immediate service produces a wrong wait, arrivals occur before service on the same tick. Queue length is measured after service.

## Completion checklist

- [ ] Four roads and deterministic arrival streams are tested.
- [ ] Only green roads discharge, in FIFO order.
- [ ] Sensor records validate and match road order.
- [ ] The package runs independently with supplied light maps.
- [ ] The foundation and package tests ran, and the PR lists checks that still need integration.
- [ ] The diff is confined to the package's paths.

## Commit, push and pull request

After claiming the package, use the branch and update workflow in [START_HERE.md](START_HERE.md). Review `git status --short` and `git diff`. Stage only changed owned files and package tests by explicit path. Review `git diff --cached`, then commit and push from your feature branch.

```sh
git commit -m "Implement WP-02 traffic simulation and virtual iot sensors"
git push -u origin feature/simulation
```

Open a GitHub pull request with base `main` and compare `feature/simulation`. Include the interfaces you implemented, test commands and results, which dependencies were mocked, and any remaining integration checks. Use a draft PR if integration is still pending.

## University presentation

Demonstrate two ticks with deterministic arrivals and a known light map. Show the head of the queue leaving, compare the queue before and after service, and display one sensor record.
