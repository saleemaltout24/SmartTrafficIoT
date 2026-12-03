# Project instructions

- Build a software-only simulation of one four-way intersection for the COM469 university project. Use Python, virtual IoT sensors, MQTT with Paho MQTT, a local Mosquitto broker, SQLite, and Streamlit.
- Follow CONTRACT.md for interfaces, messages, timing, and package ownership. Use REQUIREMENTS.md for scope and PLANS.md for milestones. The five work packages are unassigned. Develop within package boundaries. Report progress, completed checks, and blockers in your work-package pull request. Coordinate any changes to shared planning documents, including PLANS.md, with the team through a dedicated pull request.
- Keep sensor simulation, traffic control, storage, and dashboard responsibilities separate. Prefer small functions, descriptive names, the Python standard library where practical, and clear local setup instructions.
- Use simple, deterministic rules for green timing. Keep green durations bounded, enforce green-to-yellow-to-red transitions, and prevent conflicting approaches from receiving green simultaneously.
- Import constants from config.py and types and MQTT validators from contracts.py. Validate decoded messages at the MQTT boundary and enforce run identity, freshness, and live command checks in the appropriate component.
- Keep the project local and simulated. Exclude physical controls, machine learning, fuzzy logic, SUMO, Docker, and additional frameworks.
- Verify changes with simple, repeatable checks and document setup or run-command changes in README.md. Keep generated databases, virtual environments, and secrets out of Git.
- Run `python -m unittest discover -s tests -p test_contracts.py -v` from the repository root and run the affected package's tests before opening a pull request.
- Coordinate changes to CONTRACT.md, config.py, contracts.py, requirements.txt, shared fixtures and tests, and setup docs in a dedicated PR. Review changes with the affected packages and update consumers and fixtures together before merging.
