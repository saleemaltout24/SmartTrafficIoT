# SmartTrafficIoT integration contract

Shared development foundation. All five work packages are unassigned. This document defines the interfaces for the software-only COM469 project. It uses the project proposal, AGENTS.md, REQUIREMENTS.md, PLANS.md, and README.md as its scope. Python 3.10+, Paho MQTT, Mosquitto, Streamlit, SQLite, Plotly, and standard-library unittest are the agreed stack. The intersection has four approaches and straight-through traffic only. There is no physical equipment, machine learning, blockchain, fuzzy logic, SUMO, or Docker.

## 1. Architecture and work packages

Run one application process (`python main.py`), one local Mosquitto broker, and an optional independent dashboard process (`streamlit run dashboard.py`). Main wires components together and serializes tick work onto one thread. Paho's background callbacks enqueue events for main. The dashboard opens SQLite read-only. Only main writes the live database.

```text
Simulator → virtual sensors → MQTT broker → controller
Controller → MQTT broker → virtual lights → MQTT status
Virtual lights → applied state → simulator
Main → tick snapshots → SQLite → Streamlit / evaluation
Main → system heartbeat → MQTT broker
```

Controller decisions consume MQTT-delivered readings. The lights consume MQTT-delivered commands and publish their applied state. Main reads that same applied state directly from the in-process actuator for simulation and persistence so neither depends on the arrival time of a status echo. SQLite stores locally generated sensor samples even during broker downtime. MQTT status topics also support command-line observers.

| Package | Branch and ownership | Inputs and outputs | Dependencies and completion |
| --- | --- | --- | --- |
| WP-01 Traffic Controller and System Integration | `feature/controller` · `controller.py`, `main.py` | Valid sensor messages, applied snapshots, config, and broker events in. Safe group commands, run orchestration, heartbeat, and stored tick bundles out. | Develop controller with message fixtures and main with fakes for WP-02, WP-03, and WP-05. Complete when timing decisions, alternating requests, degraded operation, and lifecycle checks pass. |
| WP-02 Traffic Simulation and Virtual IoT Sensors | `feature/simulation` · `simulation.py`, `sensors.py` | Seed, arrival probabilities, tick, and applied lights in. FIFO queue changes, vehicle departures, and four sensor messages out. | Accept plain dictionaries and fake publisher at the integration boundary. Complete when deterministic arrivals, FIFO service, counts, and payloads pass independently. |
| WP-03 MQTT Communication and Virtual Actuators | `feature/mqtt` · `mqtt_client.py`, `traffic_lights.py`, `mosquitto.conf` | Host, port, topics, ticks, and decoded commands in. Connection state, incoming messages, and authoritative applied snapshots out. | Use a fake Paho client and direct command fixtures. Complete when adapter, state machine, fail-safe and local broker round-trip checks pass. |
| WP-04 Streamlit Dashboard and Visualization | `feature/dashboard` · `dashboard.py`, `assets/` | SQLite path and read-model rows in. Live intersection view, queue chart, performance and health displays out. | Develop with a fake read interface or fixture database built from this schema. Complete when empty, running, stale, and finished views render correctly and refresh independently. |
| WP-05 SQLite Database, Testing and Performance Analysis | `feature/database` · `database.py`, `evaluation.py`, `tests/integration/` | Tick bundles and run metadata in. Transactional storage, read snapshots, and reproducible run comparisons out. | Develop with temporary SQLite files and generated rows. Complete when storage and metric tests pass independently and the integrated acceptance suite passes once the components are assembled. |

Each package owns its unit tests under `tests/unit/wp01/` through `tests/unit/wp05/` respectively. Use `unittest` discovery separately for each directory. WP-05 owns integration tests, with other packages supplying fixtures through their own tests or agreed shared changes.

## 2. Shared configuration and data types

| Constant | Value |
| --- | --- |
| `ROADS` | `("north", "south", "east", "west")` in this order |
| `GROUPS` | `{"ns": ("north", "south"), "ew": ("east", "west")}` |
| `LIGHT_STATES` | `("red", "yellow", "green")` |
| `SIMULATION_INTERVAL_S`, `SENSOR_INTERVAL_S`, `DASHBOARD_REFRESH_S` | `1` each |
| `MIN_GREEN_S`, `MAX_GREEN_S`, `FIXED_GREEN_S` | `10`, `40`, `30` |
| `YELLOW_S`, `ALL_RED_S` | `3`, `2` |
| `MQTT_HOST`, `MQTT_PORT` | `"localhost"`, `1883` |
| `SENSOR_STALE_TICKS`, `COMMAND_MAX_AGE_TICKS` | `3`, `2` |
| `DASHBOARD_STALE_S`, `DISCHARGE_PER_ROAD_PER_TICK` | `5`, `1` |
| `SCHEMA_VERSION`, `DEFAULT_DB_PATH`, `DEFAULT_SEED` | `1`, `"traffic.sqlite3"`, `42` |
| `DEFAULT_ARRIVAL_PROBABILITIES` | `0.30` for all four roads |
| `ARRIVALS_PER_ROAD_PER_TICK`, `ADAPTIVE_SECONDS_PER_QUEUED_VEHICLE` | `1`, `2` |
| `MQTT_PROTOCOL`, `MQTT_QOS`, `MQTT_CLEAN_SESSION`, `MQTT_RETAIN` | `"3.1.1"`, `0`, `True`, `False` |
| `MQTT_RECONNECT_MIN_S`, `MQTT_RECONNECT_MAX_S`, `MQTT_STARTUP_TIMEOUT_S` | `1`, `30`, `30` |
| `MAX_WIRE_INTEGER`, `WIRE_TIMESTAMP_FORMAT` | `2**63 - 1`, `"%Y-%m-%dT%H:%M:%S.%fZ"` (validate exactly three fractional digits) |
| `SQLITE_BUSY_TIMEOUT_S`, `DASHBOARD_HISTORY_TICKS`, `DASHBOARD_DB_ENV_VAR` | `5`, `60`, `"SMARTTRAFFIC_DB_PATH"` |
| `SENSOR_TOPICS`, `LIGHT_COMMAND_TOPIC`, `LIGHT_STATUS_TOPIC`, `SYSTEM_STATUS_TOPIC` | Exact topics in section 4. `SENSOR_TOPICS` maps roads to topics. |

All five branches start from the same revision containing `config.py`, `contracts.py`, and the shared fixtures. Import constants from `config` and types from `contracts`, and treat configuration dictionaries as read-only defaults. Both modules use the Python standard library and are available before work-package implementation. Use fakes for missing work-package implementations.

- `Road`, `Group`, `Color`, `Mode`, and `RunState` are strings restricted to their documented enum values. Mode is `fixed` or `adaptive`. Run state is `running`, `degraded`, or `stopped`.
- `Phase` and `StatusReason` are string literals for the phase and non-null reason values in section 4. `Lights` is a TypedDict with four required road keys of type `Color`. `SensorReading`, `LightCommand`, `LightStatus`, and `SystemStatus` are dictionaries with exactly the fields in their respective JSON schemas below.
- `MQTTMessage` is the union of the four message TypedDicts. All message and data record fields are required, including nullable fields.
- `RoadSample` is a dictionary with integer fields `arrivals`, `departures`, and `queue_length`. `Departure` is a dictionary with `road: Road`, `vehicle_id: int`, `arrival_tick: int`, and `departure_tick: int`.
- `TickResult` is a dictionary with `roads: dict[Road, RoadSample]` and `departures: list[Departure]`.
- `RunInfo` is a dictionary with `run_id: str`, `mode: Mode`, `seed: int`, `arrival_probabilities: dict[Road, float]`, `started_at: str`, and `ended_at: str | None`.
- `DashboardSnapshot` is a dictionary with `run: RunInfo`, `system: SystemStatus | None`, `lights: LightStatus | None`, `readings: dict[Road, SensorReading]`, `history: list[SensorReading]`, and `metrics: Metrics | None`.
- `Metrics` has `ticks: int`, `arrived: int`, `departed: int`, `remaining: int`, `mean_wait_s: float | None`, `max_wait_s: int | None`, `throughput_vehicles_per_min: float | None`, and `mean_total_queue: float | None`.

## 3. Exact Python interfaces

Signatures describe the future public API. The application composes instances in main and passes explicit values. Constructors raise `ValueError` for invalid configuration. A rejected MQTT payload causes no message-driven state change. Scheduled tick advancement and connection safety still run.

### WP-01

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

`ingest` returns true for a valid reading newer than the stored sample for its road. Main filters by run and rejects future ticks before calling it. `decide` returns a command only when the reported state is ready, or repeats the same pending command while it is valid and the same readiness window remains open. Main retries after a command expires only by requesting a new decision for the still-current ready state. `reset` clears readings, pending commands, and readiness tracking. `main` supports `--mode {fixed,adaptive}` (default adaptive), `--seed INT`, `--db PATH`, `--ticks N` (positive, omit to keep running), `--arrivals NORTH SOUTH EAST WEST` (four probabilities), and `--wait-for-mqtt` (benchmark startup, section 8). Exit status is 0 for normal completion or Ctrl+C, 2 for invalid CLI arguments, and 1 for fatal runtime errors.

### WP-02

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

`step` starts at tick zero and requires consecutive ticks and a valid light map. `build_readings` emits four messages in road order. Main publishes them via the adapter.

### WP-03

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

`start` connects asynchronously and subscribes to all supplied topics after every successful connection. Use Paho MQTT 2.x callback API version 2 with MQTT 3.1.1. `is_ready` is true only when connected and all requested subscriptions have successful SUBACKs. A rejected subscription keeps readiness false and triggers a reconnect with the same backoff as a network failure. `connection_epoch` starts at zero and increments on each successful CONNACK. Protect connection state and queue operations against concurrent callbacks. Clear the inbound queue on disconnect and on a new connection. Discard messages received before readiness. `drain` removes and returns decoded JSON objects from the ready connection in receive order. `publish` accepts a standard-library `Mapping` so callers can pass any shared TypedDict. It returns false when unready or the client rejects the send, with no application-level offline outbox. `stop` releases network resources and can be called repeatedly.

`advance` updates the actuator for the tick before commands are applied. `apply` requires that tick to have been advanced, returns true only when a new command changes all-red to green, and rejects duplicate or invalid commands. `snapshot` returns a detached copy of the current applied state. Neither controller nor simulator can mutate the actuator via the snapshot.

### WP-04

```python
# dashboard.py
def render_dashboard(db_path: str = "traffic.sqlite3") -> None: ...
```

The Streamlit entry point calls this function with `SMARTTRAFFIC_DB_PATH` if set, otherwise the default. It obtains data through `Database.read_dashboard`, with no MQTT dependency.

### WP-05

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

`initialize` idempotently creates the schema for writers. `start_run` inserts a new run with `ended_at=None`. `write_tick` requires one complete bundle for a new consecutive tick of an open run and commits it atomically. Reject duplicate or inconsistent bundles. `finish_run` sets the end timestamp. `read_dashboard` selects the newest run by `started_at DESC, run_id DESC` if no ID is supplied and returns `None` for missing database or run. History covers the requested positive number of ticks, inclusive of the newest tick, ordered by tick and road order. Read metrics for all committed ticks in the same read transaction as the dashboard snapshot. `read_metrics` raises `KeyError` for unknown runs. `close` releases resources and is safe to repeat. `evaluation.py --db PATH --fixed ID --adaptive ID` prints comparable metrics as JSON. It exits 0 on success, 2 for invalid arguments, and 1 for missing or incompatible runs or database errors.

## 4. MQTT topics and JSON schemas

Mosquitto listens on loopback port 1883. Local development uses anonymous access and no TLS, with no external listener. Use MQTT 3.1.1, QoS 0, clean sessions, and `retain=False` on every message. Main uses one client subscribed to the four sensor topics and the command topic. Status observers may subscribe independently. Commands are refreshed within a short validity window and telemetry is published every tick, so a dropped packet does not require durable delivery.

| Topic | Publisher | Subscriber |
| --- | --- | --- |
| `traffic/sensors/north` | Main for north sensor | Main → controller |
| `traffic/sensors/south` | Main for south sensor | Main → controller |
| `traffic/sensors/east` | Main for east sensor | Main → controller |
| `traffic/sensors/west` | Main for west sensor | Main → controller |
| `traffic/lights/command` | Main for controller | Main → virtual lights |
| `traffic/lights/status` | Main for virtual lights | Optional MQTT observers |
| `traffic/system/status` | Main | Optional MQTT observers |

These are closed schemas. Every listed key is required, including nullable keys. Reject unknown keys, wrong types, invalid enum values, mismatched topics and roads, unsupported versions, and wrong run IDs. A JSON integer excludes booleans, fractions, and numeric strings. Integers are nonnegative and fit a signed 64-bit SQLite integer. Wire timestamps use UTC in `YYYY-MM-DDTHH:MM:SS.sssZ` format. Each run has a canonical lowercase UUID string, generated once on startup. All four messages use `version: int` equal to 1, `run_id: str`, and `tick: int`; for commands, `tick` is the issue tick. Timestamp fields are for display and logging. Freshness uses tick numbers.

The adapter drops retained deliveries, malformed UTF-8 or JSON, duplicate keys at any nesting level, nonstandard JSON constants such as NaN, and non-object payloads. Use `validate_mqtt_message(topic: str, payload: object) -> TypeGuard[MQTTMessage]` from `contracts` to check topic/schema agreement after decoding. The four schema helpers take `payload: object` and return a TypeGuard for their message type: `validate_sensor_reading`, `validate_light_command`, `validate_light_status`, and `validate_system_status`. These helpers return false on invalid input and do not mutate it. Main checks connection epoch and run identity. The consumer checks age and live state. Discard bad messages without replacing a valid reading, resetting a freshness timer, acknowledging a command via changed lights, or stopping the run.

**SensorReading** adds `timestamp: str`, `road: Road`, and integer `arrivals`, `departures`, and `queue_length`. Arrivals and departures each range from zero to one. Queue length is measured after service; arrivals counts new vehicles this tick.

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":1,"timestamp":"2026-12-03T12:00:01.000Z","road":"north","arrivals":1,"departures":0,"queue_length":1}
```

**LightCommand** adds `ready_since_tick: int`, `group: Group`, and `green_s: int` in the inclusive range 10–40. The ready tick identifies exactly one permission to start a cycle. `ready_since_tick <= tick` is required.

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":2,"ready_since_tick":2,"group":"ns","green_s":12}
```

**LightStatus** adds `timestamp: str`, `phase: str` (`all_red`, `green`, or `yellow`), `phase_started_tick: int`, `active_group: Group | None`, `next_group: Group`, `ready_since_tick: int | None`, `green_s: int | None`, and `lights: Lights`. All-red has null active group and green duration. Green and yellow carry the applied plan's group and duration, with the other group red. Ready is non-null only in enabled all-red after clearance and remains constant until accepted or invalidated. The next group starts as `ns` and changes to the other group when green is applied. Phase-start and ready ticks cannot be in the future. A non-null ready tick is at least `ALL_RED_S` after the reported phase start. On re-enable, reset the reported all-red phase start to the new clearance start. During green or yellow the next group must differ from the active group, the ready token is null, and the phase age is less than the corresponding green or yellow duration.

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":3,"timestamp":"2026-12-03T12:00:03.000Z","phase":"green","phase_started_tick":3,"active_group":"ns","next_group":"ew","ready_since_tick":null,"green_s":12,"lights":{"north":"green","south":"green","east":"red","west":"red"}}
```

**SystemStatus** adds `timestamp: str`, `mode: Mode`, `state: RunState`, `mqtt_ready: bool`, and `reason: str | None`.

Apply the following rules in order for either mode. Determine readiness and freshness after the tick's inbox has been drained and validated.

| Condition | State | Reason | Signal behavior |
| --- | --- | --- | --- |
| Shutdown heartbeat | `stopped` | `completed`, `interrupted`, or `error` | Force all-red. `mqtt_ready` may be either boolean. |
| MQTT unavailable to this tick | `degraded` | `mqtt_unavailable` | Set `mqtt_ready=false` and force all-red. |
| MQTT ready and any road missing or stale | `degraded` | `sensor_stale` | Set `mqtt_ready=true`. Fixed mode still issues and applies 30-second commands. Adaptive mode finishes any active plan through clearance and waits all-red. |
| MQTT ready and all four roads fresh | `running` | null | Set `mqtt_ready=true`. Both modes operate normally, including scheduled all-red. |

Health describes data availability independently of the current signal phase. A sample is fresh at age zero through `SENSOR_STALE_TICKS` inclusive.

 The local dashboard infers completion from the run end time even when the final MQTT heartbeat is unavailable.

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":3,"timestamp":"2026-12-03T12:00:03.000Z","mode":"adaptive","state":"running","mqtt_ready":true,"reason":null}
```

## 5. Simulation, controller timing, and safety

- Start with empty FIFO queues. For every tick, use a private `random.Random(seed)` and consume one `random()` draw per road in road order. Add one vehicle if the draw is strictly below that road's probability, which must be in [0, 1]. Assign run-local vehicle IDs from 1 in arrival order. After arrivals, discharge up to one vehicle per green road from the head of its queue. Yellow and red serve zero. Apply the same applied light snapshot to all roads in a tick.
- Each opposing straight-through pair is one signal group. Normal order is NS, then EW, alternating even at zero demand. Fixed mode chooses 30 seconds. Adaptive mode chooses `min(40, 10 + 2 * (queue_a + queue_b))` for the next group's two approaches using the latest accepted fresh readings. The chosen duration is held through that green and its yellow. The controller can use queue data from different recent ticks within the freshness limit.
- The controller owns the duration decision. The actuator owns the applied phase, phase-start tick, group alternation, readiness, and every light color. A command cannot supply individual colors. A green applied at tick `g` with duration `d` is active for ticks `g` through `g+d-1`; yellow starts at `g+d` and lasts three ticks. All-red begins at `g+d+3` and lasts at least two ticks. The next green may start only after those two ticks and receipt of a valid command. Startup and recovery also require at least two enabled all-red ticks.
- The actuator accepts only the expected group for its current ready window and only if `0 <= current_tick - command.tick <= COMMAND_MAX_AGE_TICKS`. The ready token must match exactly, and the command issue tick must be at least that token. Main requires the same run, validates the topic and schema, requires `green_s == FIXED_GREEN_S` in fixed mode, and gates adaptive application on fresh readings before calling the actuator. The actuator independently validates the command schema and its run, tick, group, and token before applying it. A valid retry of a previously unaccepted command can apply while its token is still open and the command is unexpired. The first accepted command atomically replaces the entire light map and consumes the token. Expired, malformed, or already-consumed commands cannot extend green, skip yellow, or release a conflicting group. A forced all-red for a broker outage or shutdown may interrupt a normal phase immediately. A subsequent green still requires the full clearance window.

## 6. Tick ownership, failure handling, and lifecycle

Main owns the tick clock. Use a monotonic clock and start ticks at least one second apart, so a slow tick stretches wall time instead of replaying missed ticks in a burst. Tick zero is the first simulation step. Durations and evaluation use logical seconds. Use one UTC timestamp for all rows of a completed tick.

1. Sample connection epoch and readiness before draining and again immediately afterward. The tick is MQTT-ready only if both readiness samples are true and both epochs match. If this is a new epoch since the preceding tick, or the readiness samples fail that check, reset controller readings and pending commands, discard the inbox, set effective `mqtt_ready=false`, and disable the actuator for that tick. A connection already ready before tick zero may establish the initial epoch and count as ready immediately. Ignore readings from other runs, future ticks, and ages greater than `SENSOR_STALE_TICKS`. Keep only readings strictly newer than the stored sample for each road.
2. Advance the actuator with the effective readiness from step 1. If disabled, latch all-red immediately, invalidate readiness, and preserve the next expected group. When re-enabled, start a new two-tick clearance even if already red. Apply eligible incoming commands in receive order using the checks above. In adaptive mode skip command application unless all four readings are fresh. In fixed mode sampling health remains visible, while sensor freshness does not gate commands.
3. Read the applied snapshot. If ready and the mode permits operation, have the controller decide and publish its command. Incoming commands can first be applied on a later tick because main drains once per tick. Retry the same valid pending command once per tick while ready. After expiry, recompute a fresh command for the current readiness token. Clear pending state when the token disappears or changes.
4. Step the simulation from the applied snapshot and build four sensor readings. Publish sensor, light, and system snapshots when the tick is MQTT-ready. Persist the same tick locally in one transaction. An outage never replays unsent historical messages. Ignore a false publish return and resample readiness at the next tick. Stop with a runtime error on a failed persistence transaction.

During adaptive sensor staleness, an active plan finishes its timed green, yellow, and clearance, then waits all-red until fresh data is available. During broker loss the next observed disabled tick forces all-red and service stops until a fresh command follows clearance. The simulator continues to generate arrivals and local database snapshots during outages. The adapter reconnects in the background with exponential backoff from `MQTT_RECONNECT_MIN_S` through `MQTT_RECONNECT_MAX_S` and resubscribes before becoming ready. Clear inbound queues on disconnect and reconnect, and use QoS 0 plus run, tick, and ready-token checks as protection against delayed traffic. A stopped MQTT stream is visible to observers as missing heartbeats.

Start Mosquitto using `mosquitto -c mosquitto.conf`. Main parses CLI settings, opens and initializes the database, creates a run, prints its run ID, constructs empty simulation and all-red lights, starts the MQTT adapter, and starts ticks. In ordinary runs, if the broker is initially absent, main records a degraded run and retries through the adapter. With `--wait-for-mqtt`, wait for a ready connection before tick zero as described in section 8. Start the dashboard independently at any time. On tick-limit completion, Ctrl+C, or fatal error, main disables the actuator before further service, attempts a final all-red light status and stopped heartbeat using the next tick number, marks the run ended if storage is available, then closes MQTT and SQLite resources. Shutdown events are outside the measurement window and do not add a simulation tick. A crash that prevents cleanup is represented by stale dashboard data.

## 7. SQLite storage and dashboard read model

Use the standard-library `sqlite3` module, parameterized statements, foreign keys enabled on each connection, WAL for local concurrent reads, and a 5-second busy timeout. Dates are UTC strings in the wire format. The schema uses these columns and keys. All fields are required unless marked nullable.

| Table | Columns and constraints |
| --- | --- |
| `runs` | `run_id TEXT PRIMARY KEY`, `mode TEXT`, `seed INTEGER`, `arrival_probabilities_json TEXT` (object with the four road keys), `started_at TEXT`, `ended_at TEXT NULL` |
| `ticks` | `run_id TEXT`, `tick INTEGER`, `timestamp TEXT`, `system_state TEXT`, `mqtt_ready INTEGER` (0 or 1), `reason TEXT NULL`, `phase TEXT`, `phase_started_tick INTEGER`, `active_group TEXT NULL`, `next_group TEXT`, `ready_since_tick INTEGER NULL`, `green_s INTEGER NULL`, `north TEXT`, `south TEXT`, `east TEXT`, `west TEXT`. Primary key `(run_id, tick)`; run foreign key to `runs`. |
| `sensor_readings` | `run_id TEXT`, `tick INTEGER`, `road TEXT`, `arrivals INTEGER`, `departures INTEGER`, `queue_length INTEGER`. Primary key `(run_id, tick, road)`; tick foreign key to `ticks`. |
| `vehicle_departures` | `run_id TEXT`, `vehicle_id INTEGER`, `road TEXT`, `arrival_tick INTEGER`, `departure_tick INTEGER`. Primary key `(run_id, vehicle_id)`; `(run_id, departure_tick, road)` references `sensor_readings`. |

A tick transaction stores one system and applied light snapshot, exactly four sensor rows, and one departure row for each served vehicle. Use the contract's enums, numeric ranges, and light rules in writer validation. Run, tick, and timestamps must agree across the bundle, and per-road departures must match the number of departure rows. Each departure satisfies `0 <= arrival_tick <= departure_tick`. Persisted light changes are discoverable through `phase_started_tick` and consecutive snapshots. Reconstruct payload version from the contract, mode from the run, and sensor timestamps from the tick. No synthetic rows are needed on shutdown.

Show the run mode, health state and reason, last update UTC, latest arrivals (vehicle count this tick), departures, and waiting queue for each road, plus all four applied colors. Use Plotly for the queue history by road over the most recent 60 ticks. Show committed-run metrics and remaining queue separately. Refresh every second without writing to the database. Before the first tick or when the database is absent, show a waiting message. If an open run's newest tick is more than five wall-clock seconds old, label the last committed snapshot stale. For an open run with no ticks, use its start time for that check. A run with `ended_at` set displays as finished with its last committed snapshot identified as historical.

## 8. Performance measurements

- For a served vehicle, waiting time in seconds is `departure_tick - arrival_tick`; immediate service is zero. Compute mean and maximum waits over served vehicles only. Report both as null if none have departed. Vehicles still waiting are represented by the remaining queue and are excluded from served-vehicle wait metrics.
- Sum all per-tick arrivals for `arrived` and count departure rows for `departed`. `remaining` is the last total queue, or zero for an empty run. Check `arrived = departed + remaining`. `mean_total_queue` is the mean of the four-road total after service over committed ticks. Throughput is `60 * departed / ticks`. Both are null with zero ticks.
### Reproducible fixed and adaptive comparison

1. Start the local broker and keep it running throughout each pair. Use the same Python, dependencies, seed, arrival probabilities, and tick count for both modes. Run the modes sequentially and keep their IDs.
2. Pass `--wait-for-mqtt` to both runs. Main waits up to `MQTT_STARTUP_TIMEOUT_S` using a monotonic deadline for the first ready connection with all subscriptions acknowledged. During this wait, do not advance ticks, draw arrivals, publish samples, or write tick rows. Tick zero begins from empty queues, so different wall-clock connection delays consume no simulation time. On timeout, exit 1 and close the run with zero ticks. In each successful run, tick zero is broker-ready but sensor-stale because the first readings are published at the end of that tick.
3. Run one pair with balanced defaults and another pair with north and south busier. For example, once the application is implemented:

```sh
python main.py --mode fixed --seed 42 --ticks 180 --wait-for-mqtt
python main.py --mode adaptive --seed 42 --ticks 180 --wait-for-mqtt
python main.py --mode fixed --seed 42 --ticks 180 --wait-for-mqtt --arrivals 0.8 0.8 0.2 0.2
python main.py --mode adaptive --seed 42 --ticks 180 --wait-for-mqtt --arrivals 0.8 0.8 0.2 0.2
python evaluation.py --db traffic.sqlite3 --fixed FIXED_RUN_ID --adaptive ADAPTIVE_RUN_ID
```

4. For each pair, require finished runs with the expected modes, identical seed and probabilities, and equal tick counts of at least two. Require `sensor_stale` with MQTT ready at tick zero and `running` at every later tick. Compare per-tick arrivals by road across both runs. For any observed tick following an all-red snapshot with a ready token, require green to start on that following tick so command delivery adds the same one-tick delay in each healthy cycle. Reject failed checks and repeat the affected pair on a healthy broker. Do not trim early ticks from an ordinary degraded run because its initial queues and random sequence have already advanced.
5. Report whole-run metrics for each mode, including tick zero. Report remaining queues alongside served-vehicle wait, and compare the balanced and busy scenarios separately. The comparison measures the observed result and does not assume adaptive timing improves it.

## 9. Independent testing and integration acceptance

Use dictionary fixtures for messages and state snapshots, `unittest.mock` or small fakes with the public method signatures, explicit ticks for timing tests, and temporary SQLite files. Keep stubs inside package tests. Swap real dependencies at the composition boundary in main without changing method calls or payload shape. Test packages independently before starting the broker or loading Streamlit where applicable.

| Package | Independent checks |
| --- | --- |
| WP-01 | Zero, intermediate, and saturated demand; fixed duration; duplicate and stale inputs; ready-token retries; fake dependency startup, outage, and shutdown. |
| WP-02 | Same seed gives identical arrivals under different light histories; FIFO; zero yellow/red service; no negative queues; correct four-topic sample construction. |
| WP-03 | Fake Paho connect, subscription acknowledgment, reconnect, and publish failure; rejected malformed or late commands; exact phase boundaries; safe shutdown and all-red recovery. |
| WP-04 | Fixture rows for all dashboard states, readable four-road values, correct history order and counts, and metrics when there are zero departures. |
| WP-05 | Temporary database, transaction rollback, snapshot consistency across reader and writer, exact wait and throughput arithmetic, and comparison preconditions. |

Integration acceptance requires a running local broker and includes these checks.

- Verify each of the four sensor topics reaches the controller and a MQTT command reaches the actuator. Compare applied MQTT status to the committed database snapshot by run and tick.
- Under a healthy broker, verify complete NS/EW cycles, 30-tick fixed greens, bounded adaptive greens, a controlled busier-approach example with longer green, three yellow ticks, and at least two intervening all-red ticks. Assert the valid four-light map at every tick.
- Drop sensor readings, inject invalid and delayed commands, and restart the broker. Verify stale adaptive behavior, immediate all-red on the first tick observing broker loss, resubscription, safe clearance before recovery, and continued persistence.
- Run a bounded paired evaluation, reconcile arrivals with departures and queue totals, and verify dashboard refresh, stale display, and finished-run display.

## 10. Git collaboration

After the team approves the contract, start each listed feature branch from the same agreed default-branch revision containing it. Keep pull requests within package-owned paths. Each PR describes the contract interfaces it implements, tests run, and any integration assumptions. Use fixtures or fakes so review can proceed as individual packages become ready. Integration can be staged on a temporary integration branch before merging to the default branch.

Treat CONTRACT.md, config.py, contracts.py, requirements.txt, shared fixtures, foundation tests, setup docs, and any cross-package refactor as coordinated changes. Propose an interface change in a dedicated PR and review it with the affected packages before consumers diverge. Land a contract revision and update affected fixtures and consumers together or document an agreed migration. The shared foundation belongs to all packages and changes require team review before merging. Keep credentials and generated databases out of version control.

## 11. Foundation revision

- Added shared constants, Python 3.10 types, closed-schema validators, version-pinned dependencies, and broker-free tests with JSON fixtures. Existing message fields and topic names remain the same.
- Specified health precedence, fixed-mode operation with stale readings, reconnect fencing, strict input rejection, and the actuator's live command checks. Tightened the existing light status invariants without adding fields.
- Widened the MQTT publish input annotation to `Mapping[str, object]` so shared TypedDicts are accepted. Added the optional `--wait-for-mqtt` CLI flag to isolate benchmark startup delays without changing normal startup.
- Replaced equal warm-up length matching with a broker-ready tick zero and explicit comparison checks. Kept storage layout, work-package boundaries, and all five assignments open.
