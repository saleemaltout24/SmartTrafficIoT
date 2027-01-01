# WP-05 — Backend, analytics and evidence

Unassigned. Follow [onboarding](START_HERE.md) and read the entire [contract](../CONTRACT.md) before implementation. Branch `feature/backend-v2` starts at the CI-verified foundation revision.

## Exclusive paths

v2/backend/, tests/v2/wp05/, tests/v2/integration/, frontend/src/analytics/ including its tests and docs/results/v2/.

## Public boundary

Export Store, Api and compare per §§3 and 7–9. Provide the named Analytics export specified in §8. Consume Frames and submit requests via Api.drain. WP-01 alone schedules and invokes writes. WP-04 owns the browser client and routes.

## Deliverables

Deliver transactions, REST, WS, comparison engine, isolated Analytics view, integration tests and reproducible results. Keep all Analytics styles scoped and tests colocated. Use frontend/shared/types.ts and props only.

## Independent verification

Use temporary databases, synthetic frames, fake coordinator, API test client and comparison.json. Check rollback, coherent readers, duplicate IDs, event races, stream gaps, null metrics and incompatible trios. Render Analytics without the shell. Defer real multi-package tests to integration.

Use the [shared fixtures and checks](START_HERE.md). Report tests, skips, integration assumptions and blockers. Coordinate any interface or setup change before editing shared files.
