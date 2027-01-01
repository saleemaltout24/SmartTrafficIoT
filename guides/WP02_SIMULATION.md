# WP-02 — SUMO and virtual detectors

Unassigned. Follow [onboarding](START_HERE.md) and read the entire [contract](../CONTRACT.md) before implementation. Branch `feature/simulation-v2` starts at the CI-verified foundation revision.

## Exclusive paths

v2/simulation/, scenarios/v2/ and tests/v2/wp02/.

## Public boundary

Export Engine.reset, events, step, red and close per §§2–4 and 6. Consume approved Plan arrays. Return Result including verified signals, lane observations, positions and cumulative outcomes. No independent clock or broker.

## Deliverables

Deliver network, detector and route manifests, demand files, closure and emergency schedules, TraCI and mock engines. Validate TLS link ordering and readback before and after each step. Keep the original native simulator separate.

## Independent verification

Use map.json, events.json and a fake TraCI client. Check turn-to-exit mapping, lane index order, repeated or skipped ticks, deterministic insertion, passage versus arrival, blocked permissions and restoration, ambulance route mismatch and failed readback. Run a separate headless smoke without MQTT.

Use the [shared fixtures and checks](START_HERE.md). Report tests, skips, integration assumptions and blockers. Coordinate any interface or setup change before editing shared files.

## Verified foundation mapping

Run `python -m tests.v2.foundation.sumo_smoke` after V2 setup. Public J01.N.in.1 maps to SUMO J01.N.in_1 via config.sumo_lane. The smoke resolves split internal turns before comparing SUMO request foes with the matrix. Check each real network anew. Preserve getDisallowed and restore with setDisallowed. On 1.20, replaying the empty getAllowed result disabled vehicle insertion. The smoke verifies permissions and passage on the restored lane. Occupied-lane draining and incident lifecycle remain WP-02 tests.
