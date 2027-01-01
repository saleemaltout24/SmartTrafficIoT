# V2 runtime architecture

Design only. [CONTRACT.md](CONTRACT.md) governs every boundary. See [acceptance](REQUIREMENTS.md) and [delivery gates](PLANS.md).

```mermaid
flowchart LR
  UI[React + PixiJS] -->|event requests| API[FastAPI]
  API -->|queue| Clock[Coordinator]
  Clock -->|due events and approved signals| Engine[SUMO via TraCI]
  Engine -->|lane observations| Broker[Mosquitto]
  Broker -->|validated telemetry| Policy[Policy]
  Policy -->|requests| Broker
  Broker -->|live request| Guard[Actuator per junction]
  Guard -->|approved plan| Clock
  Clock -->|confirmed frame| Store[(SQLite)]
  Store -->|committed views| API
  API -->|REST and WS| UI
```

## Process boundaries

One Python process hosts one coordinator thread and one Uvicorn worker without reload. Only the coordinator touches TraCI, mutates controllers and actuators or writes SQLite. Paho callbacks enqueue immutable messages. API handlers use independent read connections and submit events via a thread-safe queue. Committed notifications wake WebSocket readers. Never stream uncommitted state. SUMO and Mosquitto are separate local processes. Vite serves the browser during development.

At startup validate manifest and conflict coverage, start SUMO in red, verify subscriptions and create the run. On exit finish the current atomic tick if safe, attempt verified red, close TraCI, finalize run status, disconnect MQTT and stop API. A failed readback stops stepping. Record failure without inventing a successful frame.

## Scaling boundary

A single network manifest lists junctions in ID order. A frame contains all junctions at the same tick. Each uses its own sensor cache, actuator epoch, topic prefix and event targets. A shared road between junctions needs explicit link mapping in the network manifest. Optional coordination uses the previous committed downstream capacity as an advisory input through measured exit space. It cannot override local safety. No second step or independent clock.

## Compatibility

Root Python modules, config.py, contracts.py, V1 MQTT topics, traffic.sqlite3 and the Streamlit launcher retain their original meaning. V2 lives under v2/ with separate shared modules and a separate database. Reuse algorithms and transport behavior behind new interfaces. Never feed V2 payloads to V1 validators or use V1 SQL for V2 snapshots. Native V1 remains available for demonstration. Its four-road FIFO model cannot substitute for the SUMO benchmark.
