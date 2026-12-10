# SmartTrafficIoT

[![Tests](https://github.com/saleemaltout24/SmartTrafficIoT/actions/workflows/tests.yml/badge.svg)](https://github.com/saleemaltout24/SmartTrafficIoT/actions/workflows/tests.yml)

SmartTrafficIoT is a local IoT simulation of one four-way intersection, built for COM469. It compares fixed signal timing with a queue-based controller and lets you watch the same traffic model under both policies.

A fixed green gives each direction predictable service, but it cannot respond to changing queues. This project tests whether a simple adjustment to green duration changes throughput, waiting time, and queue length while preserving safe signal sequencing. Seeded arrivals make the comparison repeatable.

## Live dashboard

The Streamlit dashboard refreshes every second. It draws the intersection with queued vehicles, live signal colors, the active phase and its countdown, and per-approach arrivals and departures. KPI cards summarize the run, and an interactive Plotly chart shows the last 60 ticks of queue history. The dashboard also identifies stale data and finished runs.

![Live intersection with North–South green, a phase countdown, and four approach cards](assets/screenshots/live-intersection.png)

![Performance cards and a Plotly chart showing per-approach queues over time](assets/screenshots/metrics-and-queue-history.png)

## Architecture

Python runs the simulation, controller, and virtual lights in one application process. Paho MQTT carries versioned JSON through a local Eclipse Mosquitto broker. The application writes complete tick snapshots to SQLite, which Streamlit reads independently in read-only mode. The offline evaluator uses the same stored data.

```mermaid
flowchart LR
    subgraph App["Python application"]
        Sim["Traffic simulation"] --> Sensors["Virtual sensors"]
        Controller["Traffic controller"]
        Lights["Virtual lights"] -->|Applied signal state| Sim
        Sim -->|Traffic samples| Main["Tick orchestration"]
        Lights -->|Applied signal state| Main
        Lights -->|Readiness and next group| Controller
    end
    Sensors -->|Sensor readings| Broker["Local Mosquitto"]
    Broker -->|Sensor readings| Controller
    Controller -->|Timing commands| Broker
    Broker -->|Timing commands| Lights
    Main -->|Light status and heartbeat| Broker
    Main -->|Atomic tick snapshots| DB[("SQLite")]
    DB --> Dashboard["Streamlit + Plotly"]
    DB --> Evaluation["Offline evaluator"]
```

Each one-second tick draws seeded arrivals for North, South, East, and West. Each approach has a FIFO queue and can discharge one vehicle per green tick. Virtual sensors publish vehicle counts and queue lengths to `traffic/sensors/<road>`. The controller publishes timing commands to `traffic/lights/command`. Applied light status and system health are available on `traffic/lights/status` and `traffic/system/status`. The loopback broker uses MQTT 3.1.1 with QoS 0 and non-retained messages. [Integration contract](CONTRACT.md)

## Signal control

| Mode | Green timing |
| --- | --- |
| Fixed | 30 seconds for each group. |
| Adaptive | `min(40, 10 + 2 × combined queue)` seconds for the next group's two approaches, using fresh MQTT readings from all four approaches. |

Both modes alternate North–South and East–West, with 3 seconds of yellow and at least 2 seconds of all-red between greens. The actuator checks run identity, command age, and the current readiness window before applying a green. A broker outage forces all-red when detected. If adaptive readings become stale, the current timing plan runs through clearance and the intersection waits at all-red for fresh data.

## Run locally

Install Python 3.10+, Git, and Mosquitto 2.x. On macOS and Linux, use the setup and startup scripts from the repository root.

```sh
git clone https://github.com/saleemaltout24/SmartTrafficIoT.git
cd SmartTrafficIoT
./scripts/setup.sh
./scripts/start.sh
```

Setup creates or reuses `.venv` and installs the pinned Python dependencies. The launcher starts the adaptive simulation with seed 42 and balanced traffic, and serves the dashboard at <http://127.0.0.1:8501>. The launcher reuses a local broker on port 1883 if it accepts unauthenticated MQTT connections, and it needs port 8501 free. Press Ctrl+C to stop the simulation and the services the launcher started.

Pass any simulation option to the launcher. Run `./scripts/start.sh --help` to see the options. The dashboard uses the same database as the simulation, and a run with `--ticks` stops the launcher when the simulation finishes.

```sh
./scripts/start.sh --mode fixed --seed 7 --db demo.sqlite3 --arrivals 0.80 0.80 0.20 0.20
```

### Manual setup and startup

From the repository root, create a virtual environment and install dependencies.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

In PowerShell, use `py -3 -m venv .venv` and `.\.venv\Scripts\Activate.ps1` to create and activate the virtual environment.

Run these in three terminals from the repository root. Activate the virtual environment in the application and dashboard terminals.

| Terminal | Command |
| --- | --- |
| Broker | `mosquitto -c mosquitto.conf` |
| Simulation | `python main.py --mode adaptive --seed 42 --wait-for-mqtt` |
| Dashboard | `python -m streamlit run dashboard.py --server.address 127.0.0.1` |

Open <http://localhost:8501>. The app uses `traffic.sqlite3` by default. For a different database, pass `--db PATH` to the simulation and set `SMARTTRAFFIC_DB_PATH` to that path in the dashboard terminal. Press Ctrl+C in the simulation terminal to end the run, then stop the dashboard and broker.

### Traffic scenarios

Pass four arrival probabilities in North, South, East, West order. Values range from 0 to 1. The balanced default is 0.30 on each approach. Here is a bounded heavy North–South run.

```sh
python main.py --mode adaptive --seed 42 --ticks 180 --wait-for-mqtt --arrivals 0.80 0.80 0.20 0.20
```

Use `--mode fixed` with the same seed and probabilities to compare policies. Omit `--ticks` to keep the simulation running until interrupted.

## Testing and reliability

The completed integration regression recorded **281 passes, zero failures, and zero skips**. The GitHub Actions workflow runs these same suites on Ubuntu for pushes to `main` and pull requests targeting it. The suites cover message validation, deterministic arrivals and FIFO service, phase safety, stale sensor data, broker recovery, SQLite transactions, dashboard states, and clean shutdown.

Run the standard-library `unittest` suites from the repository root. The live MQTT checks start their own brokers and need Mosquitto on your PATH and port 1883 free. These commands use a POSIX shell.

```sh
python -m unittest discover -s tests -p test_contracts.py -v
for wp in wp01 wp02 wp03 wp04 wp05; do
  SMARTTRAFFIC_BROKER_SMOKE=1 python -m unittest discover -s "tests/unit/$wp" -v
done
SMARTTRAFFIC_E2E=1 python -m unittest discover -s tests/integration -v
```

## Performance

With seed 42 and 180 ticks per run, adaptive timing served **205 vs. 200** vehicles under balanced demand and ended with **26 vs. 31** vehicles queued. Fixed timing gave served vehicles shorter mean waits (**17.07 vs. 19.21 seconds**) and kept the mean queue smaller. Under heavy North–South demand, fixed timing served **227 vs. 219** vehicles and had lower waits and queues. [Methods, full results, and charts](docs/performance-results.md)

## Limitations and future work

The model covers one isolated intersection with straight-through vehicle traffic and simple per-tick arrivals and service. Turning movements, pedestrians, and coordination with nearby intersections would require a richer model. Longer runs across multiple seeds and demand patterns would help assess whether the observed results hold beyond these two comparisons.

## Team contributions

| Work package | Contributor | Delivered |
| --- | --- | --- |
| WP-01 | Saleem Altout | Controller and system integration |
| WP-02 | Mohammed Aboalnaaj | Traffic simulation and virtual sensors |
| WP-03 | `darkrealmd` | MQTT communication and virtual actuators |
| WP-04 | Yahya Sayidoğlu | Streamlit dashboard and visualization |
| WP-05 | `Emran Rahil` | SQLite storage, integration testing, and performance evaluation |
