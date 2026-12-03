# Development plan

Check an item when its result has been verified.

## Phase 1 — Project setup

- [x] Read the proposal and record the project requirements.
- [x] Add project instructions, the development plan, the README, and Git ignore rules.
- [x] Check Python, Git, and Mosquitto availability.
- [x] Verify that the workspace is a local Git repository.

## Shared foundation for parallel development

- [x] Define shared interfaces, timing ownership, failure behavior, and the comparison procedure in CONTRACT.md.
- [x] Add shared constants, types, validators, dependency pins, and JSON fixtures.
- [x] Run the broker-free foundation suite with `python -m unittest discover -s tests -p test_contracts.py -v`.
- [x] Complete the independent technical review and approve the shared foundation for parallel development.
- [x] Complete and approve the six team onboarding and independent development guides.
- [ ] Start all five feature branches from the finalized foundation on `main`.
- [ ] Develop and test each unassigned work package against CONTRACT.md from the same foundation revision.

| Package | Branch |
| --- | --- |
| WP-01 Traffic Controller and System Integration | `feature/controller` |
| WP-02 Traffic Simulation and Virtual IoT Sensors | `feature/simulation` |
| WP-03 MQTT Communication and Virtual Actuators | `feature/mqtt` |
| WP-04 Streamlit Dashboard and Visualization | `feature/dashboard` |
| WP-05 SQLite Database, Testing and Performance Analysis | `feature/database` |

The phases below are integration milestones. Work packages can begin independently using the shared fixtures and test doubles described in CONTRACT.md.

## Phase 2 — MQTT and virtual sensors

- [ ] Start Mosquitto locally and confirm a test message travels from publisher to subscriber.
- [ ] Verify that the MQTT adapter uses the topics and JSON contract from the shared foundation.
- [ ] Implement virtual sensors for all four approaches and verify their readings reach a subscriber.

## Phase 3 — Traffic controller and simulated lights

- [ ] Implement fixed signal sequencing with green, yellow, and red transitions.
- [ ] Add bounded, queue-based green timing and publish controller commands to simulated lights.
- [ ] Verify transitions, timing bounds, and conflicting-green prevention with repeatable scenarios.

## Phase 4 — SQLite and Streamlit

- [ ] Save timestamped sensor readings and signal changes in SQLite.
- [ ] Display vehicle counts, queue lengths, and signal states for all four approaches in Streamlit.
- [ ] Verify dashboard updates and confirm records are persisted.

## Phase 5 — End-to-end demo

- [ ] Run a balanced traffic scenario and a scenario with a busier approach.
- [ ] Verify every requirement in REQUIREMENTS.md and document how to start and stop the demo.
