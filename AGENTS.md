# Project instructions

- Build a software-only simulation of one four-way intersection for the COM469 university project. Use Python, virtual IoT sensors, MQTT with Paho MQTT, a local Mosquitto broker, SQLite, and Streamlit.
- Follow the scope in REQUIREMENTS.md and the phase checklist in PLANS.md. Implement one phase at a time and update the checklist when its completion criteria are verified. Phase 1 covers documentation and workspace setup.
- Keep sensor simulation, traffic control, storage, and dashboard responsibilities separate. Prefer small functions, descriptive names, the Python standard library where practical, and clear local setup instructions.
- Use simple, deterministic rules for green timing. Keep green durations bounded, enforce green-to-yellow-to-red transitions, and prevent conflicting approaches from receiving green simultaneously.
- Treat MQTT input as external data. Validate approach identifiers and nonnegative integer queue counts before using them in control decisions.
- Keep the project local and simulated. Exclude physical controls, machine learning, fuzzy logic, SUMO, Docker, and additional frameworks.
- Verify changes with simple, repeatable checks and document setup or run-command changes in README.md. Keep generated databases, virtual environments, and secrets out of Git.
