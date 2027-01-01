# WP-03 — IoT transport and actuation

Unassigned. Follow [onboarding](START_HERE.md) and read the entire [contract](../CONTRACT.md) before implementation. Branch `feature/iot-v2` starts at the CI-verified foundation revision.

## Exclusive paths

v2/iot/ and tests/v2/wp03/.

## Public boundary

Export Bus and Actuator per §§3–5. Consume the shared manifest, validated Command, eligibility and broker health. Produce approved Plan only. WP-02 performs TraCI application. Shared validator edits require foundation review.

## Deliverables

Deliver exact-topic subscriptions, connection fencing, inbox, conflict validation, phase transitions, applied command acknowledgments and recovery. WP-01 owns publish retry timing. Reuse the loopback broker configuration.

## Independent verification

Use commands.json, invalid.json, faults.json and fake Paho. Exhaust phase pairs, masks, duplicate and late requests, deadline boundaries, minimum exceptions, closure, loss and recovery. Verify red at ticks 15–16 after end at 12. Run live Mosquitto alone on free port 1883.

Use the [shared fixtures and checks](START_HERE.md). Report tests, skips, integration assumptions and blockers. Coordinate any interface or setup change before editing shared files.
