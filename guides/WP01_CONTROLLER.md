# WP-01 — Control and orchestration

Unassigned. Follow [onboarding](START_HERE.md) and read the entire [contract](../CONTRACT.md) before implementation. Branch `feature/controller-v2` starts at the CI-verified foundation revision.

## Exclusive paths

v2/control/ and tests/v2/wp01/.

## Public boundary

Export run and Controller.decide per §§3–5. Consume injected Engine, Bus, Store and Api. Instantiate WP-03 Actuator per J through a replaceable factory. Own startup, the sole clock, inbox selection, schedule and shutdown. Only send requests through MQTT.

## Deliverables

Implement fixed and V1-derived cycle first. Add ranking, clearance-aware emergency requests, age priority and deadline decisions. Deliver the runnable integrated loop with run metadata, tick health and failure cleanup.

## Independent verification

Use frames.json and fake ports. Assert one step per network tick with two junctions, deterministic ties, end at 10, extension through 40, overdue service, no direct echo bypass, late requests, reconnect fencing and no continuation after rollback.

Use the [shared fixtures and checks](START_HERE.md). Report tests, skips, integration assumptions and blockers. Coordinate any interface or setup change before editing shared files.
