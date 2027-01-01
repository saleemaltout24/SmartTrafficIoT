# WP-02 simulation handoff

The production entry point is `from v2.simulation import Engine`. It owns one
headless SUMO process for J01. The coordinator owns time and the actuator
owns the approved lamp states.

## Running the checks

Use the repository's V2 environment with SUMO, netconvert, sumolib and TraCI
1.20.0. Run these commands from the repository root.

| Command | Evidence |
| --- | --- |
| `python -m unittest discover -s tests/v2/wp02 -v` | WP-02 tests, including live SUMO with the shared 18-tick actuator trace, mocked peers, and a combined ambulance and closure run |
| `python -m tests.v2.foundation.sumo_smoke` | Independent check of the network geometry, controlled links, permissions and all 12 routes |
| `python -m tests.v2.wp02.verify_scenarios` | All 15 manifest inputs and a second run of ambulance seed 42. Compares every replayed result after removing the changing run UUID |

The scenario check drives the engine directly using the test signal sequence
from `test_incidents.py`. Its scheduled, entered, passed and arrived counts
are diagnostics. Use the team's paced coordinator and paired runs for policy
comparisons.

## Integration details

- Read the demand ID, seed and schedule from [the manifest](../../../scenarios/v2/manifest.json).
  For example, `ambulance_42` contains the vehicle `em1`. WP-01 registers
  the initial schedule through `Engine.events(0, due)`. A standalone SUMO
  configuration holds all lights red and cannot exercise the event logic.
- Each tick, call `events` before deciding on a plan. Use the shared
  `eligible` function with the latest events and previous observation.
  A verified ambulance can request priority only on an eligible movement.
  At tick 0 there is no previous observation.
- Pass the actuator's one J01 plan to `step` exactly once. Use the returned
  confirmed plan, observations, vehicles, outcomes and events together.
  The end of tick 45 is boundary 46. An ambulance inserted during tick 45
  can be verified upstream for the next decision at boundary 46.
- Use the recorded outcome timestamps to distinguish insertion, stop-line
  passage and arrival. Pending vehicles still have a scheduled timestamp.
  A null vehicle lane indicates motion inside the junction. Coordinates
  refer to the front bumper.
- On runtime failure stop the run. Do not retry a partially executed tick.
  Call `red()` and `close()` during shutdown.

## Cross-package evidence

Checked WP-02 at `2841330` with WP-01 at `d778fe2` in isolation. The fixed
policy coordinator completed 18 paced ticks on balanced seed 42 using the
real engine, a scripted actuator and the shared bus, store and API doubles.
All 18 stored frames matched the frames delivered to the API double.

In a separate 180-tick check, WP-01 accepted the combined event and frame
history. Its adaptive controller received the same observations and
confirmed test signals twice, once with the ambulance event and once
without it. At tick 62 it requested east with the event and west without
it. At tick 82 those requests were east and north. After passage, both
requested north at tick 122. These decisions were observed only. The
test signal sequence continued to drive the simulation.

The real MQTT broker, actuator, SQLite store, API, browser and the 45-run
policy comparison still require a combined team checkout.
