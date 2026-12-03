# WP-03 — MQTT Communication and Virtual Actuators

## Starting prompt for a fresh Codex session

```text
I am onboarding to WP-03 (MQTT Communication and Virtual Actuators), branch feature/mqtt. Read AGENTS.md, CONTRACT.md and guides/WP03_MQTT.md. Inspect the repository, Git status and current branch. In this first interaction, verify my environment (Python, Git, package prerequisites and the foundation tests), explain my responsibilities and file ownership, report blockers and integration concerns, and stop for my review. Make no edits or branch changes during onboarding.

After I approve a phase, focus exclusively on WP-03. Treat other packages as external dependencies. Check what exists before using it, and use contract-compatible mocks in tests for unfinished dependencies. Never independently change shared interfaces or implement another work package. Explain each step and its purpose, implement one phase at a time, run tests after each phase, and stop for my review before starting the next one. Never push directly to main. Report any blockers or integration concerns after each phase.
```

## Role and boundaries

The MQTT adapter connects the app to the local Mosquitto broker. The virtual actuator receives a request for a green interval and applies safe colors for the entire intersection. Keeping those responsibilities separate lets the team test the signal state machine without network timing.

The designated branch is `feature/mqtt`. The package is unassigned until the team agrees who will take it. Owned paths are `mqtt_client.py`, `traffic_lights.py`, `mosquitto.conf`, and `tests/unit/wp03/`.

Keep changes in those paths. Leave other packages' files and tests, `AGENTS.md`, `CONTRACT.md`, `REQUIREMENTS.md`, `PLANS.md`, `README.md`, `config.py`, `contracts.py`, `requirements.txt`, `.gitignore`, shared fixtures and foundation tests, and onboarding guides outside your feature PR. Raise shared changes separately for team review.

## Public interfaces

These signatures are from [CONTRACT.md §3](../CONTRACT.md#3-exact-python-interfaces). Import shared types from `contracts` and constants from `config`.

```python
# mqtt_client.py
class MqttClient:
    def __init__(self, host: str, port: int, client_id: str) -> None: ...
    def start(self, topics: tuple[str, ...]) -> None: ...
    def is_ready(self) -> bool: ...
    def connection_epoch(self) -> int: ...
    def drain(self) -> list[tuple[str, dict[str, object]]]: ...
    def publish(self, topic: str, payload: Mapping[str, object]) -> bool: ...
    def stop(self) -> None: ...

# traffic_lights.py
class TrafficLights:
    def __init__(self, run_id: str) -> None: ...
    def advance(self, *, tick: int, enabled: bool) -> None: ...
    def apply(self, command: LightCommand, *, tick: int) -> bool: ...
    def snapshot(self, *, tick: int, timestamp: str) -> LightStatus: ...
```

### Inputs and outputs

`MqttClient` takes host, port, client ID, and exact topic subscriptions, then supplies connection state, epochs, decoded message tuples, and a boolean publish result. `TrafficLights` takes a run ID, tick, enable flag, and validated `LightCommand` and returns a detached `LightStatus`. Main drives ticks and handles fixed/adaptive policy. Use topic constants from `config.py` and the unchanged schemas in contract §4.

### Dependencies and test doubles

WP-01 calls the adapter and actuator and WP-02 supplies readings. Simulate main with direct calls and explicit ticks. Mock the Paho client at the adapter boundary and drive connect, SUBACK, message, disconnect and reconnect callbacks. Start with `light_command.json` (issued at tick 2, NS) and advance through startup clearance before applying it on tick 3. Compare against `light_status.json` with a matching timestamp. Use the sensor fixture for valid decoded input and altered copies or raw bytes for invalid input cases.

## Development phases

Start from [START_HERE.md](START_HERE.md). After the environment check, paste one phase prompt at a time. Expect the package suite to have zero tests until you add the first test file. Review the diff and test result after each phase.

### Phase 1 — Virtual actuator

```text
Work on WP-03 phase 1 only. Read the contract and this guide. Implement TrafficLights with consecutive phase timing, two enabled all-red ticks before readiness, token/age/group/run checks, and atomic light changes. Test the exact green/yellow/red edges, group alternation, detached snapshots, and disabled/re-enabled clearance using explicit ticks. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — An actuator that can be tested without networking.

### Phase 2 — Adapter with fake Paho

```text
Work on WP-03 phase 2 only. Read the contract and this guide. Implement MqttClient with Paho callback API version 2, MQTT 3.1.1, subscription acknowledgment, connection epochs, safe callback queues, strict JSON decoding, readiness-aware publish, reconnect backoff and idempotent stop. Test with fake callbacks, including a rejected subscription and malformed, retained, or early messages. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A unit-tested transport that can tolerate failures without contacting Mosquitto.

### Phase 3 — Local broker verification

```text
Work on WP-03 phase 3 only. Read the contract and this guide. Write mosquitto.conf for the contract’s loopback-only listener on port 1883. Run an opt-in local broker smoke check with the shared topic constants and a fixture. Verify publish/receive, disconnect, resubscription and queue clearing. Record any platform-specific invocation or blocker in the PR. Run the package and foundation test commands below, report the files changed and test results, and stop for my review.
```

Expected result — A broker configuration and documented round-trip/reconnection results if Mosquitto is available.

## Tests and troubleshooting

Run both commands from the repository root with the virtual environment active.

```sh
python -m unittest discover -s tests -p test_contracts.py -v
python -m unittest discover -s tests/unit/wp03 -v
```

Cover malformed UTF-8, invalid/duplicate-key/non-object JSON, retained input, false publish responses, SUBACK readiness and rejection, epoch increments, command duplicates/expiry/wrong token or run, one active group, and two enabled recovery ticks.

If connected but not ready, check all SUBACKs. Once `mosquitto.conf` exists, run `mosquitto -c mosquitto.conf` from the repository root. If the port is busy, stop any broker you started separately before starting the project listener. On Windows, use the full path to the installed `mosquitto.exe` if it is absent from PATH.

## Completion checklist

- [ ] The actuator tests verify every timing boundary and fail-safe all-red.
- [ ] The adapter’s fake tests cover callback, decode, queue and reconnect behavior.
- [ ] Local loopback round-trip and reconnect have been verified or recorded as pending.
- [ ] The foundation and package tests ran, and the PR lists checks that still need integration.
- [ ] The diff is confined to the package's paths.

## Commit, push and pull request

After claiming the package, use the branch and update workflow in [START_HERE.md](START_HERE.md). Review `git status --short` and `git diff`. Stage only changed owned files and package tests by explicit path. Review `git diff --cached`, then commit and push from your feature branch.

```sh
git commit -m "Implement WP-03 mqtt communication and virtual actuators"
git push -u origin feature/mqtt
```

Open a GitHub pull request with base `main` and compare `feature/mqtt`. Include the interfaces you implemented, test commands and results, which dependencies were mocked, and any remaining integration checks. Use a draft PR if integration is still pending.

## University presentation

Show the MQTT message path and a three-phase sequence driven by explicit ticks. Demonstrate how a late or duplicate request leaves the lights unchanged and how a broker disconnect returns the actuator to all-red.
