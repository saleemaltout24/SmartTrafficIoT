# IoT-Based Smart Traffic Light Control and Monitoring System

A COM469 university project to simulate one four-way intersection on a computer. Python virtual sensors will send vehicle counts and queue lengths through a local Mosquitto MQTT broker. A Python controller will use those readings to adjust green durations with predefined rules. SQLite will record readings and signal changes, and Streamlit will display live traffic conditions.

**New to the project?** Begin with the [team onboarding guide](guides/START_HERE.md).

## Project status

The shared development foundation has passed independent technical review and is approved for parallel development. [CONTRACT.md](CONTRACT.md) defines the interfaces, integration rules, and five unassigned work packages.

## Technology

| Tool | Role |
| --- | --- |
| Python | Virtual sensors, simulated lights, and traffic controller |
| Paho MQTT | Python MQTT client |
| Mosquitto | Local MQTT broker |
| SQLite | Local storage through Python's `sqlite3` module |
| Streamlit and Plotly | Live monitoring and queue charts |
| unittest | Standard-library testing |

## Getting started

From the project directory, check the local prerequisites.

```sh
python3 --version
git --version
mosquitto -h
```

Use Python 3.10 or newer. Mosquitto will be needed for MQTT development and integration. Install the pinned Python application dependencies in a virtual environment when needed.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Shared foundation and tests

Import settings and topic names from `config` and shared types and message validators from `contracts`.

```python
from config import MQTT_HOST, SENSOR_TOPICS
from contracts import SensorReading, validate_sensor_reading
```

Run the foundation tests from the repository root. They require only Python's standard library.

```sh
python3 -m unittest discover -s tests -p test_contracts.py -v
```

JSON examples are in `tests/fixtures/`. Package tests go in `tests/unit/wp01/` through `tests/unit/wp05/`, and end-to-end tests go in `tests/integration/`. For example, run WP-01 tests with `python3 -m unittest discover -s tests/unit/wp01 -v`.

Start each work-package branch at the same approved foundation revision. Keep package changes in the owned paths in CONTRACT.md. Coordinate changes to shared modules, dependencies, fixtures, tests, and documentation in a dedicated PR reviewed with the affected packages.

## Project documents

- The original project proposal describes the scope and architecture and is distributed privately to team members.
- [AGENTS.md](AGENTS.md) records standing instructions for development.
- [REQUIREMENTS.md](REQUIREMENTS.md) describes the expected behavior and demo acceptance criteria.
- [PLANS.md](PLANS.md) tracks development phases and completion.
