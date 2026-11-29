# Development plan

Check an item when its result has been verified.

## Phase 1 — Project setup

- [x] Read the proposal and record the project requirements.
- [x] Add project instructions, the development plan, the README, and Git ignore rules.
- [x] Check Python, Git, and Mosquitto availability.
- [x] Verify that the workspace is a local Git repository.

## Phase 2 — MQTT and virtual sensors

- [ ] Start Mosquitto locally and confirm a test message travels from publisher to subscriber.
- [ ] Define MQTT topics and JSON messages for sensor readings and signal commands.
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
