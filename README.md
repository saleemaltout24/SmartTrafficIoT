# SmartTrafficIoT

## V2 development on develop-v2

Phase 3 provides an executable foundation and frontend scaffold. The full application, results and team credits under the V1 heading remain V1. The verified tag v1.0.0 points to 3cf1ac3e6b8ea212687dd12e8e631a468ee27e51. No V2 packages are assigned.

Start with [onboarding](guides/START_HERE.md), [instructions](AGENTS.md), [contract](CONTRACT.md), [architecture](ARCHITECTURE.md), [requirements](REQUIREMENTS.md) and the [five-day plan](PLANS.md). V2 targets one SUMO junction, three signal policies, ambulance priority, accident simulation, MQTT, SQLite, FastAPI and a React/PixiJS dashboard. A second junction is optional. Freeze features after Day 3.

### V2 setup and checks

From the Git root, use Python 3.12, Node 22.12+ on the 22.x line and npm. Keep V1 in a separate environment. **Intel macOS 15.7.9** was tested locally. Apple Silicon remains unverified. For macOS install Xcode command-line tools and CMake (tested with 4.5). The following builds headless SUMO and netconvert from the official 1.20.0 tag and Apache Xerces-C 3.3.0 in the ignored .venv-v2 directory. Allow time and disk space for a local C++ build. No sudo or system packages are installed. The Intel macOS SUMO wheel alone required missing native libraries here.

```sh
bash scripts/setup-v2-macos.sh
source .venv-v2/bin/activate
export SUMO_HOME="$VIRTUAL_ENV/build/sumosrc"
npm ci --prefix frontend
bash scripts/check-v2.sh
```

For subsequent macOS sessions repeat the activation and SUMO_HOME export.

**Linux x86-64** targets Ubuntu 24.04 in GitHub Actions. Dependency resolution was checked from macOS. Verify both jobs for your revision in [Actions](https://github.com/saleemaltout24/SmartTrafficIoT/actions/workflows/tests.yml). A separate Linux workstation has not been tested. Install Python 3.12 with venv support and Node 22.12+ first. On Linux and Windows install SUMO 1.20.0 into a separate tools directory. The Linux binary wheel carries CPython 3.8 metadata. Only its native programs and data are needed. Keep traci and sumolib in the Python 3.12 environment. Restore SUMO_HOME and PATH in each new session.

```sh
python3.12 -m venv .venv-v2
source .venv-v2/bin/activate
python -m pip install -r requirements-v2.txt
python -m pip install --only-binary=:all: --target .venv-v2/native eclipse-sumo==1.20.0
export SUMO_HOME="$VIRTUAL_ENV/native/sumo"
export PATH="$SUMO_HOME/bin:$PATH"
npm ci --prefix frontend
bash scripts/check-v2.sh
```

**Windows x64** wheel availability was checked from macOS. Installation and execution on Windows remain unverified. Use Python 3.12 with the Python launcher and Node 22.12+ on the 22.x line. In PowerShell, from the repository root, use the following commands. The PATH change is for the current shell only. Windows uses the standard asyncio loop. Reapply the PATH line in each new shell.

```powershell
py -3.12 -m venv .venv-v2
$env:Path = "$PWD\.venv-v2\Scripts;$env:Path"
python -m pip install -r requirements-v2.txt
python -m pip install --only-binary=:all: --target .venv-v2/native eclipse-sumo==1.20.0
$env:SUMO_HOME = "$PWD\.venv-v2\native\sumo"
$env:Path = "$env:SUMO_HOME\bin;$env:Path"
python -m pip check
sumo --version
netconvert --version
npm.cmd ci --prefix frontend
foreach ($suite in 'foundation','wp01','wp02','wp03','wp05') {
    python -m unittest discover -s "tests/v2/$suite" -v
    if ($LASTEXITCODE -ne 0) { throw "Failed $suite" }
}
python -m tests.v2.foundation.sumo_smoke
npm.cmd test --prefix frontend
npm.cmd run build --prefix frontend
```

If using [preinstalled SUMO binaries](https://sumo.dlr.de/docs/Installing/), verify both report 1.20.0 and install requirements-v2.txt in a separate Python 3.12 environment. Keep [TraCI and sumolib](https://sumo.dlr.de/daily/userdoc/TraCI/Interfacing_TraCI_from_Python.html) at that release. Avoid a conflicting PYTHONPATH. No SUMO GUI is required.

The check script runs Python package seams, validates regenerated assets, drives the physical model through a local TraCI socket, runs isolated Vitest suites and builds the scaffold. The smoke is also available as `python -m tests.v2.foundation.sumo_smoke`. Only use --write-map during coordinated fixture review. After approved changes use `python -m tests.v2.foundation.generate` for synthetic data and `python -m tests.v2.foundation.typescript` for browser types. No scheduled benchmark or accelerated MQTT mode is provided.

Run `npm run dev --prefix frontend` for the scaffold on http://127.0.0.1:5173. WP-04 can test without Analytics using `npm run test:wp04 --prefix frontend`. WP-05 uses `npm run test:analytics --prefix frontend`. The final integrated build requires the real Analytics component once imported. Keep 127.0.0.1 ports 1883 and 8000 available for future local Mosquitto and FastAPI. The backend packages are installed but no V2 server or controller is implemented yet.

For V1 use a separate shell and the setup below. On Intel Homebrew installations add /usr/local/sbin to PATH if Mosquitto isn't found. The live suites require a free local broker port.

## V1 baseline and runnable demo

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

Each one-second tick draws seeded arrivals for North, South, East, and West. Each approach has a FIFO queue and can discharge one vehicle per green tick. Virtual sensors publish vehicle counts and queue lengths to `traffic/sensors/<road>`. The controller publishes timing commands to `traffic/lights/command`. Applied light status and system health are available on `traffic/lights/status` and `traffic/system/status`. The loopback broker uses MQTT 3.1.1 with QoS 0 and non-retained messages. [Integration contract](docs/CONTRACT-v1.md)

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

## V1 limitations and future work

The model covers one isolated intersection with straight-through vehicle traffic and simple per-tick arrivals and service. Turning movements, pedestrians, and coordination with nearby intersections would require a richer model. Longer runs across multiple seeds and demand patterns would help assess whether the observed results hold beyond these two comparisons.

## V1 team contributions

| Work package | Contributor | Delivered |
| --- | --- | --- |
| WP-01 | Saleem Altout | Controller and system integration |
| WP-02 | Mohammed Aboalnaaj | Traffic simulation and virtual sensors |
| WP-03 | Ahmad Assaf | MQTT communication and virtual actuators |
| WP-04 | Yahya Sayidoğlu | Streamlit dashboard and visualization |
| WP-05 | Emran Rahil | SQLite storage, integration testing, and performance evaluation |
