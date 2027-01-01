# Five-day delivery plan

Five unassigned packages. Project phases are approval checkpoints within the five days. [Requirements](REQUIREMENTS.md) define acceptance. [Contract](CONTRACT.md) controls paths and handoffs.

| Phase | Status | Exit evidence |
|---|---|---|
| 1. Baseline | Approved | V1 baseline 3cf1ac3, 281 V1 tests passed including live checks |
| 2. Shared design | Approved | Documentation, interface decisions, dependencies, independent test plans |
| 3. Executable foundation | Approved | Shared review of shared types, validation, fixtures, mocks, pinned dependencies, build and CI checks. All five consumers review together. |
| 4. Foundation publication | Gated on hosted CI | Publish develop-v2 and v1.0.0, verify both jobs and create the five branches at the same commit |
| 5. Parallel development and release | Pending | Daily demonstrations, evidence, clean setup and explicit release approval |

## Daily gates

1. Day 1. Target the first 2–3 hours for contract review and executable shared examples. Verify SUMO installation immediately. Prove a safe command through MQTT into SUMO, one committed tick and browser/API skeletons. If blocked, use fixtures and report the missing gate.
2. Day 2. Real sensor → MQTT → controller → actuator → SUMO → SQLite → browser. Show early end and bounded extension. Resolve SUMO setup by this gate. Streamlit and native V1 remain fallback demonstrations.
3. Day 3. Verify ambulance passage, blocked lane, restored capacity and combined event behavior. **Freeze features at the end of Day 3.** Consider J02 only after mandatory scope is stable. Pedestrians and weather remain secondary and require shared review.
4. Day 4. Defects and verification only. Fault injection, recovery, browser consistency and 45 paired runs. Allow at least 135 minutes at 1× plus retries. Report missing evidence.
5. Day 5. Regressions, clean setup, results, known limitations and rehearsal. Show normal → uneven → ambulance → closure and restoration → comparisons. Release decisions require separate approval.

## Phase 3 review checklist

- Confirm protected phase geometry, SUMO controlled-link ordering, closure enforcement, telemetry units and vehicle crossing detection on a minimal network.
- Freeze Python protocols, TypeScript records, JSON validation and the [fixture inventory](guides/START_HERE.md). Prove each package imports only shared inputs when peers are mocked.
- Select one tested SUMO release and matching bindings. Lock Python and browser dependencies, local setup, generated-file exclusions and sequential live test ports. Add develop-v2 CI and retain V1 checks.
- Review shared changes as one foundation. Start feature branches at the same approved revision. Report progress, test counts, skipped checks and blockers in package PRs. No automatic merges or release actions.
