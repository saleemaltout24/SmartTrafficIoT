# SmartTrafficIoT development rules

Every future AI session must read [CONTRACT.md](CONTRACT.md) in full before implementation, then [REQUIREMENTS.md](REQUIREMENTS.md), [ARCHITECTURE.md](ARCHITECTURE.md), [PLANS.md](PLANS.md) and the applicable [guide](guides/START_HERE.md). Verify branch, status and package ownership first. The archived V1 contract applies only to V1.

- This is a local software simulation for COM469. Use Python, SUMO/TraCI, Paho MQTT, loopback Mosquitto, SQLite, FastAPI, React and PixiJS. Preserve V1 and its Streamlit demo. Exclude physical control, ML, fuzzy logic and Docker.
- Five packages remain unassigned. Respect the exclusive paths in CONTRACT.md. No uncoordinated interface changes, including seemingly additive fields. Stop affected implementation on ambiguity. Propose the decision, migration, fixtures and consumer checks in a dedicated foundation PR for affected packages to review together. Coordinate planning, setup, CI, dependencies and shared tests the same way. Never silently edit another package.
- Keep V1 imports and commands compatible. Use shared V2 types, validators and constants after the foundation lands. Validate every boundary. Keep one clock, one writer and one actuator per junction. No direct browser or controller control of lamps.
- Prefer small deterministic functions and standard library tests. Protect run identity, command freshness, conflict checks, clearance and fault recovery. Keep secrets, generated databases, environments and build output out of Git.
- From the repository root run `python -m unittest discover -s tests -p test_contracts.py -v` and affected package checks before a PR. Include progress, tests, skips, blockers and interface assumptions. Document setup changes in README.md through shared review.
- Freeze features after Day 3. No assignments, release actions or changes to main without team authorization.
