# Project requirements

The COM469 project demonstrates how simulated IoT sensors can report traffic demand and let a controller adjust signal timings at one intersection. The proposal is available in [the original project document](iot_smart_traffic_light_control_-_project_proposal.docx).

## Functional requirements

| ID | Requirement |
| --- | --- |
| R1 | Simulate one four-way intersection with north, east, south, and west approaches. Each approach has a simulated red, yellow, and green signal. |
| R2 | Use Python virtual IoT sensors to report each approach's vehicle count and queue length as traffic changes. |
| R3 | Publish sensor readings through MQTT using Paho MQTT and a local Mosquitto broker. The Python controller subscribes to readings and publishes commands for the simulated lights. |
| R4 | Use predefined rules to adjust green duration based on queue demand. Keep green durations within documented minimum and maximum values. |
| R5 | Transition from green through yellow to red before releasing conflicting traffic. Never give conflicting approaches green at the same time. |
| R6 | Store timestamped traffic readings and signal changes in SQLite for monitoring and demonstration. |
| R7 | Show current traffic conditions, per-approach vehicle counts and queues, and signal status in Streamlit. Refresh during a running simulation. |

## Scope and acceptance

- The project runs locally on a laptop or desktop with simulated sensors and signals. Physical traffic equipment, machine learning, fuzzy logic, SUMO, and Docker are outside the project scope.
- The end-to-end demo shows updates for all four approaches, a longer green for a busier approach in a controlled scenario, safe signal transitions, saved SQLite records, and dashboard updates while the simulation runs.
- The proposal leaves timing values, MQTT topics and payload fields, and the dashboard refresh interval open. Define these during implementation and document the selected values.
