# Start a V2 work package

Use a fresh checkout after the five branches are published. Substitute the branch from the table for the controller example. Git checkout tracks the matching remote branch in a fresh clone.

```sh
git clone --branch develop-v2 https://github.com/saleemaltout24/SmartTrafficIoT.git
cd SmartTrafficIoT
git checkout feature/controller-v2
git status -sb
git branch -vv
```

Read [AGENTS](../AGENTS.md), [CONTRACT](../CONTRACT.md), [architecture](../ARCHITECTURE.md), [requirements](../REQUIREMENTS.md) and [plan](../PLANS.md). Use only the paths in contract §1. All packages remain unassigned.

## Install from the repository root

Use Python 3.12 for Python packages and Node 22.12+ on the 22.x line for browser work. [Full platform instructions and test status](../README.md#v2-setup-and-checks) include Windows PowerShell commands and the real simulator. For isolated Python tests on macOS or Linux use the following commands. WP-02 needs SUMO for the additional smoke test.

```sh
python3.12 -m venv .venv-v2
source .venv-v2/bin/activate
python -m pip install -r requirements-v2.txt
python -m unittest discover -s tests/v2/foundation -v
```

For WP-04 and WP-05 run `npm ci --prefix frontend`. In PowerShell use `npm.cmd` for npm commands. Run the following tests from the repository root, with the V2 environment active for Python.

| Package | Checkout branch | Independent checks |
|---|---|---|
| [WP-01](WP01_CONTROLLER.md) | `feature/controller-v2` | `python -m unittest discover -s tests/v2/wp01 -v` |
| [WP-02](WP02_SIMULATION.md) | `feature/simulation-v2` | `python -m unittest discover -s tests/v2/wp02 -v` and with SUMO installed `python -m tests.v2.foundation.sumo_smoke` |
| [WP-03](WP03_MQTT.md) | `feature/iot-v2` | `python -m unittest discover -s tests/v2/wp03 -v` |
| [WP-04](WP04_DASHBOARD.md) | `feature/frontend-v2` | `npm run test:wp04 --prefix frontend` |
| [WP-05](WP05_DATABASE.md) | `feature/backend-v2` | `python -m unittest discover -s tests/v2/wp05 -v` and `npm run test:analytics --prefix frontend` |

These tests exercise the shared interfaces with doubles. Add implementation tests inside your package. Before a PR to develop-v2 run the affected checks and `python -m unittest discover -s tests -p test_contracts.py -v` in the separate V1 environment. Report skips, blockers and interface assumptions. Coordinate shared changes before editing them.

## Phase 3 fixture inventory

Shared artifacts live under tests/v2/fixtures/. One coherent fixture set uses run 12345678-1234-4234-8234-123456789abc, J01, seed 42 and t=0…17.

- map.json, spec.json, run.json and frames.json cover the north start at tick 2, end at 12 and next possible start at 17. Include the 12-link conflict matrix and all samples. commands.json contains requests that the fake bus echoes unchanged. events.json covers scheduled, activated, resolved and rejected records in separate scenarios.
- invalid.json contains pairs of mutated input and expected rejection reason for wrong scope, age, duplicate ID, shape, signal conflict and enum. faults.json describes connection loss, generation change, stale observation and readback mismatch.
- ws.json includes initial, duplicate, skipped, heartbeat and terminal messages. Advance a mock clock five seconds without progress for staleness. comparison.json covers a full seed trio including null metrics. scenarios.json describes identical demand and expected insertion, passage and completion counts.
- tests/v2/foundation/ validates examples against shared Python and TypeScript records. Import Engine, Controller, Bus, Actuator, Store, Api and fixture from tests.v2.foundation.fakes. Each factory returns an autospecced mock with mock_calls. The controller and actuator replay the 18-tick trace only. Override method side_effect for faults or alternate schedules. Events are separate lifecycle examples with repeated IDs, not a single live event array. Keep sample data accessible to browser tests without a live process.
