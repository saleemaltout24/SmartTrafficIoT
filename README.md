# IoT-Based Smart Traffic Light Control and Monitoring System

A COM469 university project to simulate one four-way intersection on a computer. Python virtual sensors will send vehicle counts and queue lengths through a local Mosquitto MQTT broker. A Python controller will use those readings to adjust green durations with predefined rules. SQLite will record readings and signal changes, and Streamlit will display live traffic conditions.

## Project status

Phase 1 establishes the project documentation and checks the local tools. The simulation and dashboard are planned for later phases.

## Technology

| Tool | Role |
| --- | --- |
| Python | Virtual sensors, simulated lights, and traffic controller |
| Paho MQTT | Python MQTT client |
| Mosquitto | Local MQTT broker |
| SQLite | Local storage through Python's `sqlite3` module |
| Streamlit | Live monitoring dashboard |

## Getting started

From the project directory, check the local prerequisites.

```sh
python3 --version
git --version
mosquitto -h
```

Mosquitto will be needed when MQTT development starts. Paho MQTT and Streamlit are Python dependencies for later phases.

## Project documents

- [Project proposal](iot_smart_traffic_light_control_-_project_proposal.docx) describes the original scope and architecture.
- [AGENTS.md](AGENTS.md) records standing instructions for development.
- [REQUIREMENTS.md](REQUIREMENTS.md) describes the expected behavior and demo acceptance criteria.
- [PLANS.md](PLANS.md) tracks development phases and completion.
