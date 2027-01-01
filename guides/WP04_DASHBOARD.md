# WP-04 — React and PixiJS browser

Unassigned. Follow [onboarding](START_HERE.md) and read the entire [contract](../CONTRACT.md) before implementation. Branch `feature/frontend-v2` starts at the CI-verified foundation revision.

## Exclusive paths

frontend/src/ except frontend/src/analytics/, frontend/public/, frontend/index.html and frontend/tests/wp04/.

## Public boundary

Consume §8 HTTP and WS via frontend/shared/types.ts. Own navigation, network client, PixiJS projection, event forms, IoT view and Analytics mounting. Import only the named Analytics export and pass comparison, loading and error. Never edit Analytics or its tests.

## Deliverables

Deliver a responsive live map, per-lane telemetry, event acknowledgments and visible stale and terminal states. Use committed lamps and disable requests for inactive runs. Leave V1 Streamlit unchanged.

## Independent verification

Use mock fetch, WebSocket, renderer and Analytics module with map.json, frames.json, ws.json and comparison.json. Check north orientation, aspect ratio, duplicate ticks, gaps, heartbeat-only stalls, reconnect, run change and 409 responses. Build with the actual Analytics export at integration.

Use the [shared fixtures and checks](START_HERE.md). Report tests, skips, integration assumptions and blockers. Coordinate any interface or setup change before editing shared files.

Use @analytics and the shared AnalyticsProps type. Only npm run test:wp04 uses the test stub. Keep npm run build tied to the WP-05 implementation once mounted. The initial src/main.tsx and index.html are scaffolding handed to WP-04. Shared tsconfig, Vite, npm manifests, lockfile and frontend/shared/ require foundation review.
