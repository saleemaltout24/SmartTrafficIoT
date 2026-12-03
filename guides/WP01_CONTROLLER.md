# WP-01 — Traffic Controller and System Integration

## Starting prompt for a fresh Codex session

```text
I am onboarding to WP-01 (Traffic Controller and System Integration), branch feature/controller. Read AGENTS.md, CONTRACT.md and guides/WP01_CONTROLLER.md. Inspect the repository, Git status and current branch. In this first interaction, verify my environment (Python, Git, package prerequisites and the foundation tests), explain my responsibilities and file ownership, report blockers and integration concerns, and stop for my review. Make no edits or branch changes during onboarding.

After I approve a phase, focus exclusively on WP-01. Treat other packages as external dependencies. Check what exists before using it, and use contract-compatible mocks in tests for unfinished dependencies. Never independently change shared interfaces or implement another work package. Explain each step and its purpose, implement one phase at a time, run tests after each phase, and stop for my review before starting the next one. Never push directly to main. Report any blockers or integration concerns after each phase.
```

## Role and boundaries

The controller turns queue readings into a request for the next green phase. The system runner (`main.py`) supplies the one-second tick, routes messages, and saves completed ticks. This gives all parts a shared order of operations and keeps the timing decision separate from the actuator that actually applies the lights.

The designated branch is `feature/controller`. The package is unassigned until the team agrees who will take it. Owned paths are `controller.py`, `main.py`, and `tests/unit/wp01/`.

Keep changes in those paths. Leave other packages' files and tests, `AGENTS.md`, `CONTRACT.md`, `REQUIREMENTS.md`, `PLANS.md`, `README.md`, `config.py`, `contracts.py`, `requirements.txt`, `.gitignore`, shared fixtures and foundation tests, and onboarding guides outside your feature PR. Raise shared changes separately for team review.

## Public interfaces

These signatures are from [CONTRACT.md §3](../CONTRACT.md#3-exact-python-interfaces). Import shared types from `contracts` and constants from `config`.

```python
# controller.py
class TrafficController:
    def __init__(self, mode: Mode) -> None: ...
    def ingest(self, reading: SensorReading) -> bool: ...
    def decide(self, status: LightStatus, *, tick: int) -> LightCommand | None: ...
    def reset(self) -> None: ...

# main.py
def main(argv: list[str] | None = None) -> int: ...
```

### Inputs and outputs

`TrafficController` receives valid `SensorReading` records and an applied `LightStatus`. It returns a `LightCommand` or `None`. Main receives MQTT events and `TickResult`, runs the actuator, builds `SystemStatus`, and writes the four `SensorReading` objects and `Departure` rows with the same applied snapshot and timestamp. See contract §§4–6 for routing and shutdown.

### Dependencies and test doubles

WP-02 supplies `TrafficSimulation.step` and `build_readings`, WP-03 supplies `MqttClient` and `TrafficLights`, and WP-05 supplies `Database`. Patch where the runner looks up the dependencies. Script `drain()` as lists of `(topic, payload)` tuples and return successive broker epochs and readiness booleans. Have `snapshot` return valid, detached `LightStatus` dictionaries. Use a fake database to record `start_run`, `write_tick`, `finish_run`, and `close`. Load `sensor_reading.json` and make copies for the four roads at explicit ticks. The green fixture is not ready to accept a command. For a ready status, use all-red, null active group and green duration, and a valid clearance tick. The command fixture models an NS adaptive request of 12 seconds.

## Development phases

Start from [START_HERE.md](START_HERE.md). After the environment check, paste one phase prompt at a time. Expect the package suite to have zero tests until you add the first test file. Review the diff and test result after each phase.

### Phase 1 — Controller decisions

```text
Work on WP-01 phase 1 only. Read the contract and this guide. Implement TrafficController in controller.py with fixed and adaptive duration decisions, valid/newer sample ingestion, ready-token retries and expiration, and reset. Use contract fixtures and explicit ticks. Add unit tests for zero, intermediate and saturated demand, fixed duration, stale and duplicate input, token changes and reset. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A deterministic controller and tests, runnable without a broker.

### Phase 2 — Wire one tick at a time

```text
Work on WP-01 phase 2 only. Read the contract and this guide. Implement main.py composition and the contract’s tick sequence with test-scoped fakes for simulation, sensors, MQTT, lights and storage. Verify validation, epoch fencing, sensor freshness, mode-specific gating, applied snapshot ordering, and one write per completed tick. Keep missing-package imports from blocking isolated tests. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A runner whose fake-driven tests prove the order of events and that outages still produce local ticks.

### Phase 3 — Lifecycle and recovery

```text
Work on WP-01 phase 3 only. Read the contract and this guide. Complete CLI, startup including --wait-for-mqtt, shutdown and failure handling. Test exit codes, startup timeout before any simulation tick, reconnect clearance, persistence errors, and all-red plus cleanup on shutdown. Exercise the real integration only when other packages are available. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A runnable integration entry point once dependencies are available, with deterministic fake tests for lifecycle and failure paths.

## Tests and troubleshooting

Run both commands from the repository root with the virtual environment active.

```sh
python -m unittest discover -s tests -p test_contracts.py -v
python -m unittest discover -s tests/unit/wp01 -v
```

Cover ages three and four, future and wrong-run messages, command expiry and reuse, fixed operation while sensor-stale, adaptive hold after clearance, broker loss versus stale precedence, queue/epoch changes during drain, and completion or interruption without an extra stored tick.

If a command never applies, check readiness token, run ID, issue tick, group, and adaptive freshness. If a published message appears a tick late, main drains once per tick by design. Avoid real sleeps in unit tests by patching the clock where it is used.

## Completion checklist

- [ ] Fixed and adaptive decisions, retries and reset match the contract.
- [ ] Applied timing and light ownership stay in the actuator.
- [ ] Fake-driven integration proves startup, tick ordering, degraded operation, recovery and shutdown.
- [ ] Any real integration checks awaiting other packages are clearly reported.
- [ ] The foundation and package tests ran, and the PR lists checks that still need integration.
- [ ] The diff is confined to the package's paths.

## Commit, push and pull request

After claiming the package, use the branch and update workflow in [START_HERE.md](START_HERE.md). Review `git status --short` and `git diff`. Stage only changed owned files and package tests by explicit path. Review `git diff --cached`, then commit and push from your feature branch.

```sh
git commit -m "Implement WP-01 traffic controller and system integration"
git push -u origin feature/controller
```

Open a GitHub pull request with base `main` and compare `feature/controller`. Include the interfaces you implemented, test commands and results, which dependencies were mocked, and any remaining integration checks. Use a draft PR if integration is still pending.

## University presentation

Trace one sensor reading into a duration calculation, then show the actuator's subsequent applied status. Compare a fixed 30-second request with an adaptive request and demo what happens when broker readiness is lost.
