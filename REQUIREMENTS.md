# COM469 V2 acceptance requirements

Status — design for review. The [contract](CONTRACT.md) defines exact behavior. [V1](docs/CONTRACT-v1.md) remains independently runnable at v1.0.0.

| ID | Mandatory behavior | Acceptance evidence |
|---|---|---|
| R1 | One local four-arm SUMO junction, three inbound and three outbound lanes per arm, straight and protected turns | Validate every lane, controlled link, geometry and phase at startup. Replay identical demand and verify one TraCI step per tick. |
| R2 | Virtual detectors through validated MQTT, scoped by run and junction | Reject invalid, stale, future, duplicate and foreign data. Demonstrate reconnect and no command replay. |
| R3 | Fixed, V1-derived and dynamic V2 policies | Show demand-driven extension, early finish, fairness override and blocked-exit exclusion with traces. |
| R4 | Actuator alone authorizes lamps | Test every phase pair, bounds, yellow, all-red, fault stop, recovery and applied-state readback. Zero conflicting greens. |
| R5 | Verified simulated ambulance priority | Demonstrate feasible service, safe clearance, blocked-path handling, stop-line passage and return to ordinary service. |
| R6 | Accident represented by an unavailable lane | Demonstrate physical capacity change, suppressed links, restoration and resumed eligibility. Include simultaneous emergency and closure. |
| R7 | Atomic SQLite history | Reconcile all junctions, measurements, vehicles, events and confirmed lamps per tick. Roll back incomplete writes. Leave V1 data readable by V1. |
| R8 | FastAPI with REST and WebSocket, React and PixiJS | Display map, moving vehicles, signal states, queues, IoT health, incidents and analytics. Match committed run and tick. Test disconnect and resync. Submit events without lamp access. |
| R9 | Reproducible policy comparisons | Five scenarios, paired seeds, unfinished demand and disruption outcomes under identical inputs. Publish coverage, unfavorable results and limitations. |
| R10 | Repeatable local launch and regression | Clean setup, automated tests and scripted demonstration. Preserve V1 commands. |

Optional only after core stability and before freeze — a second coordinated junction on the same clock. Pedestrians and weather are secondary and require reviewed contracts before enabling. No physical deployment, autonomous real-world control, ML, Docker or 3D work. A reduced network requires explicit contract review. Mocks, native simulation and Streamlit are fallback demonstrations and cannot satisfy missing SUMO or browser acceptance.
