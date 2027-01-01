# SmartTrafficIoT V2 shared contract

Approved V2 foundation. Changes require coordinated review. Shared records, protocols, validation and test doubles are executable. Package implementations remain future work. The [original contract](docs/CONTRACT-v1.md) is preserved verbatim for v1.0.0 at 3cf1ac3e6b8ea212687dd12e8e631a468ee27e51. Its ownership rules apply only to legacy maintenance. See [architecture](ARCHITECTURE.md).

## 1. Exclusive ownership

All five packages are unassigned. Paths ending in / include all descendants, subject to the single Analytics exception.

| Package | Branch | Exclusive implementation and test paths | Runtime dependencies |
|---|---|---|---|
| WP-01 control and orchestration | feature/controller-v2 | v2/control/ and tests/v2/wp01/ | WP-02 Engine, WP-03 Bus and Actuator, WP-05 Store and API |
| WP-02 network and detectors | feature/simulation-v2 | v2/simulation/, scenarios/v2/ and tests/v2/wp02/ | SUMO, shared types |
| WP-03 MQTT and safety | feature/iot-v2 | v2/iot/ and tests/v2/wp03/ | Paho, local broker, shared manifest |
| WP-04 browser | feature/frontend-v2 | frontend/src/ except frontend/src/analytics/, frontend/public/, frontend/index.html and frontend/tests/wp04/ | WP-05 HTTP and WS, Analytics component |
| WP-05 backend and evidence | feature/backend-v2 | v2/backend/, tests/v2/wp05/, tests/v2/integration/, frontend/src/analytics/ including its tests, docs/results/v2/ | SQLite, FastAPI, Uvicorn, shared types |

Everything else is coordinated foundation scope. This includes all legacy paths, documentation, dependency manifests and locks, launchers, CI, v2/__init__.py, v2/shared/{config,types,validation,ports}.py, tests/v2/{fixtures,foundation}/, frontend tool configuration and frontend/shared/. No package edits another package or duplicates shared types. Use one dedicated review for interface, consumer migration and fixtures. No start dependency on another feature branch. Place shared interfaces in v2.shared.ports and import concrete peers only in the WP-01 composition entry point. Only the WP-04 test mode resolves @analytics to frontend/shared/AnalyticsStub.tsx. The coordinated foundation owns frontend/tests/analytics/ for the props seam, frontend/shared/analytics.ts for AnalyticsProps, and all tsconfig files. The production @analytics alias resolves to the WP-05 component. The scaffold does not import that component before it exists. Run WP-05 component tests without the shell. Integrated builds must use the real component.

## 2. Wire and domain notation

Records below specify every required key. Colon separates key and type, brackets denote arrays, ? means nullable, pipes denote alternatives. Bare lowercase enum values are literal JSON strings. Python equivalents are TypedDict records with lists and None. Reject extra or missing keys, duplicate JSON keys, invalid UTF-8, booleans as numbers and nonfinite numbers. I is integer 0…9007199254740991, F finite number, N nonnegative F, B boolean, S nonempty string. IDs other than structured IDs match [A-Za-z0-9_-]{1,64} in full. Run is a lowercase canonical UUIDv4 string. UTC is YYYY-MM-DDTHH:mm:ss.sssZ. Arrays of keyed objects are unique and ordered by ID unless specified otherwise.

- J is J01 through J99, mandatory J01 and optional J02 initially. Road R is N, E, S or W, meaning origin arm, in that clockwise order. Road identity is (J,R).
- Lane L is J.R.in.k or J.R.out.k with k in 0,1,2 from right to left in travel direction. Movement M is J.R.turn with turn R,T,L for right, through, left respectively. Incoming index k maps to that turn and the same outgoing index on the destination arm. Public IDs use dots. SUMO generates edge IDs J.R.in and J.R.out with lane suffix _k. Use v2.shared.config.sumo_lane to map, for example, J01.N.in.0 to J01.N.in_0. Translate back through the verified manifest. Internal lanes never enter the 24-lane list. Destination offset from origin in clockwise order is 3,2,1 respectively.
- Phase P is J.PN, J.PE, J.PS or J.PW in that order. One protected origin per phase, three independent lanes. This conservative plan sacrifices parallel opposing flows. For different movements conflict = different origins OR shared incoming lane OR shared exit lane OR crossing internal paths. Same movement never conflicts with itself. Validate symmetric matrix with false diagonal against SUMO foes and reject any unsafe or unmapped phase. Verify actual controlled links and use valid_junction(junction: Junction, foes: set[tuple[int, int]]) -> bool with physical SUMO request pairs translated into TLS link indices, including split internal turns. Missing foe evidence fails closed. Never allow permissive movements. No uncontrolled turns.
- Link index is 3 × road ordinal starting at zero + k. The 12-character signal string uses r,y,G in that order of links. Only the eligible subset of one phase can be green. Example full north green is GGGrrrrrrrrr. Manifest must match actual TraCI controlled links exactly. Reject mismatched networks.
- Point = [F,F] in SUMO metres east,north. Lane = {id:L,shape:[Point],width_m:N,length_m:N}, at least two points and positive dimensions. Link = {index:I,id:M,from_lane:L,to_lane:L}. Junction = {id:J,tls_id:S,lanes:[Lane],links:[Link],conflicts:[[B]]}. Links sorted by index, matrix 12×12 in link order. Map = {network_id:ID,bounds:[F,F,F,F],junctions:[Junction]} with nondegenerate xmin,ymin,xmax,ymax including geometry. Exactly 24 lanes per junction. ID means the generic ID above.

## 3. Runtime ports and observations

Concrete package symbols will be exported by their package __init__.py. Import structural protocols directly from v2.shared.ports (including Run and Compare for the two functions) and records from v2.shared.types. WS uses StreamMessage = FrameMessage | Heartbeat | Finished. TypeScript equivalents are generated in frontend/shared/types.ts. Shared records, aliases and Protocols live in v2/shared/. Arguments are positional or keyword. Constructors take no arguments unless shown. WP-01 creates one Controller and Actuator per junction and injects a Store and Api into run. All calls synchronous except HTTP/WS handlers. Invalid configuration raises ValueError before stepping. Runtime port failure raises RuntimeError and invokes section 5.

```python
# WP-01 v2.control
run(spec: Spec, engine: Engine, bus: Bus, store: Store, api: Api) -> RunInfo
Controller(policy: Policy, junction: Junction)
Controller.decide(tick: int, observation: Observation, status: Status,
                  events: list[Event]) -> Command | None
# WP-02 v2.simulation
Engine.reset(spec: Spec) -> Map
Engine.events(tick: int, due: list[Event]) -> list[Event]
Engine.step(tick: int, plans: list[Plan]) -> Result
Engine.red() -> None
Engine.close() -> None
# WP-03 v2.iot
Bus.start(run_id: str, network: Map) -> None
Bus.health() -> tuple[bool, int]  # subscribed, connection generation
Bus.publish(topic: str, payload: dict) -> None
Bus.drain() -> list[tuple[str, dict]]
Bus.close() -> None
Actuator(junction: Junction, run_id: str)
Actuator.advance(tick: int, enabled: bool, fresh: bool, eligible: list[str],
                 command: Command | None) -> Plan
# WP-05 v2.backend
Store(path: str)
Store.start(info: RunInfo, network: Map) -> None
Store.write(frame: Frame) -> None
Store.finish(info: RunInfo) -> None
Store.latest(run_id: str) -> Frame | None
Store.close() -> None
Api.start(path: str, run_id: str) -> None
Api.drain() -> list[Request]
Api.committed(frame: Frame) -> None
Api.close() -> None
compare(path: str, run_ids: list[str]) -> Comparison
```

Policy = fixed | adaptive_v1 | adaptive_v2. Scenario = low | balanced | uneven | ambulance | blockage.
Spec = {run_id:Run,scenario:Scenario,policy:Policy,seed:I,horizon:I,network_id:ID,demand_id:ID,schedule:[Request]}. Positive horizon in ticks. Resolve IDs via scenarios/v2/ manifest only.
RunInfo = {spec:Spec,state:running|finished|failed,started_at:UTC,ended_at:UTC?,reason:S?,revision:S,sumo_version:S,input_hash:S}. Hash is lowercase SHA-256 hex of canonical sorted relative input filenames and file contents, each prefixed by its byte length as unsigned 8-byte big-endian. Include network, routes, detector definitions, configuration and timing profile. Compare schedules separately ignoring run identity.

- Sample = {lane_id:L,queue:I,count:I,speed_mps:N,wait_s:N,exit_free_m:N}. One per inbound lane. Last-step vehicle count, queue with speed below 0.1 m/s, mean speed (0 if empty), longest current continuous stopped wait (0 if none), free distance from exit start to nearest rear bumper clamped to [0,exit length]. Queue ≤ count. Demand exists if count > 0.
- Vehicle = {id:ID,kind:normal|ambulance,x:F,y:F,heading_deg:N,speed_mps:N,lane_id:L?,wait_s:N}. Front bumper, clockwise degrees from north in [0,360), null lane on internal or connecting edges. Accumulate stopped seconds per vehicle.
- Outcome = {id:ID,kind:normal|ambulance,origin:R,junction_id:J,scheduled:I,entered:I?,passed:I?,arrived:I?,wait_s:N}. One per scheduled vehicle due by the frame, including pending insertion. Passage is first crossing of the origin stop line, arrival is network exit. For multi-junction routes origin means first controlled junction. Times are logical boundary seconds. Set entered at insertion, passed and arrived at end of observed step. Never discard completed vehicles.
- Plan = {junction_id:J,epoch:I,state:red|green|yellow,phase:P?,since:I,until:I,signals:S,ack_id:ID?,cause:startup|start|deadline|end|ineligible|stale|fault|clearance}. Phase null exactly in red. since is start tick of current state, until exclusive deadline or earliest release tick in red. ack_id only on accepted tick. cause records entry to the state and persists on holds and extensions. Use clearance for yellow to red, fault on forced red. Precedence on simultaneous triggers is fault, ineligible, stale, accepted end, deadline. Result = {confirmed:[Plan],observations:[Observation],vehicles:[Vehicle],outcomes:[Outcome],events:[Event]}. Compare actual signals before and after step with requested plans. Confirmed copies plans only on exact match. Engine retains spec and event state. Return all events including terminal states. Engine.events returns current full event list after applying due changes, without advancing time.

## 4. Clock and transport

The shared validation module also exports eligible(junction: Junction, observation: Observation, events: list[Event]) -> list[str] for WP-01 and the controller. Return movement IDs in link order using §5, with active closures for this junction only. WP-03 validates membership and pairwise safety, independent of policy ranking. For noncritical stale ticks WP-01 uses the retained mask as described in §5. WP-01 wraps Result as Frame and constructs Status using the corresponding confirmed plan. All nested headers must match Frame. Store.finish receives state finished or failed, ended_at and a reason on failure. Api.start opens after Store.start. On shutdown let streams see terminal metadata before Api.close.

One reset at time zero with explicit SUMO seed, one-second step length, no autonomous changes or teleportation. Establish verified red and subscribed broker before tick 0. Tick t covers [t,t+1). Use 1× monotonic pacing, never skip or catch up ticks. Only WP-01 advances time.

1. Drain API and schedule events, apply due transitions via Engine.events. Compute safe eligibility from current closures and previous sensor samples. At t=0 no eligible links. Take the previous complete observations through MQTT. Recheck generation before using any inbox batch.
2. For each J in order decide from observation t−1, previous committed Status and current events. At startup or stale input skip decisions. Publish commands and consume validated MQTT echoes for this tick before advance. No direct local bypass. Pass eligible M values in link order and at most one live command to each actuator. Sample broker health again before applying. A generation change during a batch invalidates the whole network batch. No command is required for a hold.
3. Call Engine.step once for the entire network, installing all plans before simulationStep(). Read back states, gather measurements and event results. Commit one Frame. Notify API and publish observations and statuses. In outage continue verified red snapshots with local observations but never use those observations for control.
4. Wait for each expected observation echo before the next decision. Each command or observation batch has a 250 ms wall budget from first publish. Retry missing messages once at 125 ms with identical bytes. Buffer by identity, never apply twice. Missing command echo means no accepted change. Missing observation means stale. Do not reorder simulated ticks around network delays. Mark timeouts degraded and exclude affected benchmark runs. No accelerated mode in this release.

MQTT 3.1.1, 127.0.0.1:1883, Paho callback API v2, clean session, QoS 0, retain false. Reject retained messages. Prefix `traffic/v2/{run_id}/{junction_id}/`. Exact suffixes below. Shared header H = {v:2,run_id:Run,junction_id:J,tick:I}. Plus means merge fields at top level.

| Suffix | Payload | Producer → consumer |
|---|---|---|
| sensors | Observation = H + {samples:[Sample]} | Engine via coordinator → controller |
| command | Command = H + {command_id:ID,epoch:I,action:start\|extend\|end,phase:P,duration_s:I} | Controller → actuator |
| status | Status = H + {plan:Plan,health:ok\|warming\|stale\|offline\|timeout} | Coordinator → observers |
| events | EventMessage = H + {events:[Event]} | Coordinator → observers |

```text
{"v":2,"run_id":"12345678-1234-4234-8234-123456789abc","junction_id":"J01","tick":2,"command_id":"J01_2","epoch":0,"action":"start","phase":"J01.PN","duration_s":10}
```

Use v2.shared.validation.decode(topic: str, raw: bytes, *, retained: bool = False) -> dict for wire input. Invalid input raises ValueError. Validate closed schemas via v2.shared.validation.validate(topic: str, payload: object) -> bool and validate contextual membership at consumption. Require exact topic/header agreement, 12 distinct inbound samples for that J, event targets and plan IDs local, valid signal alphabet and phase mask. Reject foreign run, wrong epoch, future, expired and duplicate data. Command ID is J + underscore + decimal tick. Commands valid only at issue tick. Observation cache keyed by (run,J,tick), usable only at t+1. Use live_command(command: Command, run_id: str, tick: int, plan: Plan) -> bool for temporal admission against the previous Plan and fresh_observation(observation: Observation, run_id: str, junction_id: str, tick: int) -> bool for tick freshness. Consumers still own eligibility, connection generation, duplicate handling and fault stops. First valid payload wins, conflicting duplicates mark a fault. Status and events are advisory, publish once per committed tick per J with only that J's events. No command replay from status.

Subscribe to exact sensors and command topics for every J. Ready only after all SUBACKs. Increment generation on disconnect, discard queued data and pending retries, reconnect with 1,2,4,8,16,30 s capped backoff and resubscribe. Fail startup after 30 s. Treat changed generation, publish failure or missing subscription as offline. Reject any batch straddling a change. Health precedence offline, timeout, warming (tick 0), stale, ok. Health describes control inputs for that tick. Postcommit failures affect next tick.

## 5. Control and safety

Constants in seconds = ticks. Minimum green 10, maximum 40, fixed 30, yellow 3, all-red 2. For each movement require open origin and destination lanes and exit_free_m ≥ 8. A start releases all eligible links of exactly one phase. No new links during green. Actuator checks scope, epoch, tick, ID, phase, action, eligibility and every pair against the matrix independently. Invalid requests have no effect. Controller never supplies signal strings.

Initial red since 0 until 2, epoch 0. Increment epoch once per state transition including forced transitions. Commands reference the previous committed epoch. Evaluate at the start of tick t. The controller returns None while yellow, before red release, when holding, or when a deadline can expire naturally. Apply a start only while fresh. Validate phase membership and duration before accepting a request. Continue state age on a hold. On repeated critical red ticks preserve since and epoch while advancing until.

- Red accepts start only when enabled and t ≥ until with at least one eligible movement. Green since t until t+10 for adaptive_v2. For baselines use the duration below. To keep the port policy-independent, WP-01 supplies the chosen duration through duration_s.
- Green accepts end for its own phase at elapsed ≥10, including deadline. Extend for its own phase only at t = until, before elapsed 40, moves deadline by one. Without valid extension at deadline enter yellow. No switch directly to another green. Yellow preserves the exact preceding green mask as y for three full ticks then enters red for at least two. Example start 2, end 12, yellow 12–14, red 15–16, earliest next start 17.
- If an active link becomes ineligible, start clearance immediately even before minimum, suppress extensions and record the exception. Closure safety overrides minimum. When readings go stale inhibit starts/extensions and finish the current minimum then clear. During stale input retain the last verified eligibility mask for existing links minus known closures. No new policy decision until fresh.
- Critical loss (offline, generation change, conflicting duplicates or unsafe internal plan) forces immediate red even during green. Record the fault exception, invalidate pending requests and hold red through two consecutive healthy red ticks before restarting. Keep moving red deadline to t+3 on each critical tick. Failed TraCI verification or storage error stops the run, attempts red and close, marks failed if storage allows. Never advance on unknown lamp state.
- WP-01 passes enabled false for critical faults. Stale uses enabled true with no command and expired minimum enforced by the actuator as specified below.

The action extend never changes since or epoch. duration_s is 10…40 on start, 0 otherwise. fresh is false for missing previous observation. Noncritical stale green with elapsed below 10 retains its original deadline until minimum or recovery.

### Policy rules

All policies share network, clearance, eligibility and actuator. Fixed and adaptive_v1 cycle N,E,S,W from north, skipping wholly unavailable phases. Fixed starts for 30. adaptive_v1 starts for min(40,10+2Q) where Q sums eligible queues in that phase. Neither extends or preempts for emergency. These are SUMO timing baselines, not reproductions of V1 service geometry.

For adaptive_v2 consider only feasible phases with demand or a verified active ambulance. For eligible links in a phase let W be maximum wait_s, Q total queue, C total count, D minimum exit_free_m. Rank by active ambulance first (earliest activation then event ID), then W ≥ 60 first, then longest W among overdue phases, then descending 2Q + C + W/10 + min(D,40)/40. Break remaining ties by cyclic order after last served phase, initially north. An ambulance must use an eligible link. Treat overdue as priority, not a guaranteed maximum wait.

Start winner for 10 or wait red if none. Reassess every tick. Hold minimum then send end if no winner, another phase wins or winning ambulance needs an unlit link. At deadline extend only if winner is current, a lit link still needs service and elapsed <40. Otherwise let deadline expire. After maximum, if another feasible phase has demand, exclude exhausted phase for the next selection unless serving a verified ambulance. Recompute after clearance. Reset controller memory on run change. Record age and service outcomes for starvation checks.

## 6. Event scheduling

Request = {event_id:ID,junction_id:J,kind:ambulance|blockage,at:I,end:I,lane_id:L,vehicle_id:ID?}. Event = Request + {state:scheduled|active|passed|cleared|rejected|expired,activated:I?,resolved:I?,reason:S?}. Event IDs unique per run. Half-open window [at,end) with at < end ≤ horizon. Schedule sorted by at then event_id. Same event and identical request is idempotent. Reject conflicting reuse. At boundary t drain new requests, register scheduled events and reject any now late. WP-01 sends the initial schedule at tick 0. Engine.events receives newly registered requests as scheduled Event records immediately, including future ones, and retains them. For late drain pass a rejected record instead. Process endings, closures, then ambulance activations in ID order. Terminal events persist. Times are logical boundaries.

- Ambulance requires an inbound lane and matching vehicle_id in the scenario route manifest. Verify simulated emergency type, route, next controlled link and actual presence upstream each tick. Scheduled may wait for insertion until end. Invalid type or route → rejected. Verified → active with activated=t. A blocked path suppresses priority without bypassing safety. On crossing → passed with resolved=t+1, clear priority before next decision. If unserved at end → expired. Disappearance without passage → rejected. Return to normal ranking after service.
- Blockage requires null vehicle_id. Apply a simulated accident by closing the lane to all modeled vehicle classes in TraCI, preserving previous permissions. Verify denial of new entry, allow safe draining of existing occupants, exclude all incident links from release. Reject overlapping same-lane closures. Successful closure → active. In SUMO 1.20 capture getDisallowed, add blocked classes to the original set, then restore via setDisallowed and compare readback. Empty getAllowed is ambiguous and must not be replayed as a grant. At end restore and verify original permissions → cleared. Failed mutation or restoration with uncertain state fails the run. Rejections require a nonempty reason. Terminal states have resolved, nonterminal states have null resolved. Finalize outstanding windows ending at horizon at the last step boundary.
- For deterministic benchmarks schedule all events in Spec before tick 0. Interactive submissions invalidate benchmark eligibility. Persist scheduled and terminal snapshots even if no transition occurred.

## 7. Atomic read model

Frame = {v:2,run_id:Run,tick:I,time_s:I,committed_at:UTC,statuses:[Status],observations:[Observation],vehicles:[Vehicle],outcomes:[Outcome],events:[Event]}. time_s = tick+1. Exactly one status and observation per manifest junction for that tick. All IDs and headers agree. Timestamp at transaction creation. Full snapshots simplify replay for short runs.

Use traffic-v2.sqlite3, PRAGMA user_version=2, foreign_keys=ON per connection, WAL, busy_timeout=5000 ms. Initialize only an empty file, reject V1 or unknown files. No in-place migration. Exact tables below. All columns NOT NULL. TEXT JSON columns store validated UTF-8 JSON objects with matching IDs. PK means primary key.

```text
runs(run_id TEXT PK, info_json TEXT, map_json TEXT)
ticks(run_id TEXT, tick INTEGER, time_s INTEGER, committed_at TEXT, PK(run_id,tick))
junctions(run_id TEXT, tick INTEGER, junction_id TEXT, status_json TEXT, observation_json TEXT, PK(run_id,tick,junction_id))
vehicles(run_id TEXT, tick INTEGER, vehicle_id TEXT, vehicle_json TEXT, PK(run_id,tick,vehicle_id))
outcomes(run_id TEXT, tick INTEGER, vehicle_id TEXT, outcome_json TEXT, PK(run_id,tick,vehicle_id))
events(run_id TEXT, tick INTEGER, event_id TEXT, event_json TEXT, PK(run_id,tick,event_id))
```

ticks references runs by run_id. Each other child references ticks by (run_id,tick). No cascading deletes. Start inserts running metadata and map. One BEGIN IMMEDIATE per contiguous tick from zero inserts parent and every child or rolls back entirely. No update of committed ticks. Finish replaces info_json with terminal metadata. Readers reconstruct ordered Frame in one read transaction. Latest means highest committed tick for the requested run. Storing cumulative outcomes is intentional for short demos.

## 8. Browser API

Bind 127.0.0.1:8000, allow only local Vite origin http://127.0.0.1:5173 for browser requests and WS. JSON, no undocumented write routes. Prefix /api/v2. Variables in braces are path parameters. Successful reads return 200. No current-run default.

| Method and path | Body or query | Response |
|---|---|---|
| GET /runs | none | [RunInfo] newest started_at first, then run_id |
| GET /runs/{run_id} | none | RunInfo |
| GET /runs/{run_id}/map | none | Map |
| GET /runs/{run_id}/snapshot | optional tick:I, default latest | Frame |
| GET /runs/{run_id}/history | from_tick:I default 0, limit:I 1…60 default 60 | [Frame] ascending from inclusive, empty allowed |
| GET /runs/{run_id}/events | none | [Event] from latest or [] |
| POST /runs/{run_id}/events | Request, active run only, at ≥ latest tick + 2, use −1 before first | 202 {run_id:Run,event_id:ID,state:queued} |
| POST /comparisons | {run_ids:[Run]} | Comparison |

Errors are {code:S,detail:S}. 404 unknown_run or missing_tick, 409 inactive_run, late_event, duplicate_id or incompatible_runs, 422 invalid_request, 503 unavailable. Identical POST retries return the same receipt. Queue acceptance is provisional. A late drain records rejected with reason late_event. No lamp, start, pause or reset endpoints in this scope. Start a new run through WP-01 with a new UUID.

WS /api/v2/runs/{run_id}/stream is server-only JSON text. Unknown run closes 4404. Send latest Frame if available then each newer commit as {v:2,type:frame,data:Frame}. While idle every 2 s send {v:2,type:heartbeat,run_id:Run,last_tick:I?}. On terminal run send {v:2,type:finished,data:RunInfo} after final frame then close 1000. Slow consumer closes 1013. On unexpected disconnect retry 1,2,4,8 s capped. Drop old or duplicate ticks and foreign runs. On gap fetch latest snapshot and resume strictly newer frames. Mark disconnected immediately or stale after 5 s without progress on running run. A heartbeat does not advance time.

WP-04 owns navigation and fetches Comparison. WP-05 exports named Analytics from frontend/src/analytics/Analytics.tsx with props {comparison: Comparison | null, loading: boolean, error: string | null}. WP-04 imports only this export, mocks the module in isolation. WP-05 imports only React and frontend/shared/types.ts for this page. No shared router, transport or global CSS edits by WP-05.

Render map in CSS pixels. For viewport w,h and bounds choose s=min(w/(xmax−xmin),h/(ymax−ymin)). Center at cx,cy = bounds midpoint. Screen = (w/2+s(x−cx),h/2−s(y−cy)). Scale lane widths by s. North-facing sprites anchored front center rotate clockwise heading_deg × π/180. Interpolate positions only between adjacent frames for the same vehicle. Never extrapolate signals. Show run, tick, policy, health, active events, per-lane measurements and confirmed colors. Countdown is max(0,until−time_s) to next eligible decision, not promised green.

## 9. Evaluation

Comparison = {scenario:Scenario,seeds:[I],rows:[Metrics]}. Metrics = {run_id:Run,seed:I,policy:Policy,scheduled:I,inserted:I,passed:I,arrived:I,unfinished:I,pending:I,throughput_per_min:N,mean_travel_s:N?,mean_wait_s:N?,unfinished_wait_s:N,mean_queue:N,max_queue:I,road_wait_s:{N:N?,E:N?,S:N?,W:N?},fairness_gap_s:N?,wasted_green_s:I,ambulance_delay_s:N?,normal_wait_s:N?,recovery_s:N?}. Road keys are literal origin letters. Seeds ascending, rows by seed then fixed, adaptive_v1, adaptive_v2. Null means no applicable observations.

Require one finished complete trio per seed for one scenario. Same revision, SUMO version, input hash, network, demand, horizon, sorted event schedule and timing constraints. No missing ticks, unscheduled events, rejected scheduled events, unsafe plans or degraded control except initial warming. Retain and report excluded runs and expired emergencies separately. Compare intended departures even when actual insertion differs. Count scheduled vehicles with scheduled < horizon. One ambulance or blockage per disruption benchmark, none otherwise. Use the same one-junction layout for every trio. Define input files under scenarios/v2/{scenario}/{seed}/ with network.net.xml, demand.rou.xml, detectors.add.xml, run.sumocfg and timing.json as the hashed inputs. Use relative names within that directory. Exclude run ID and policy from these files. Set network_id to single and demand_id to scenario name plus underscore plus seed.

For the standard benchmark generate demand once per scenario and seed using Python random.Random(seed). At every integer departure second from 0 through 179, visit N,E,S,W and draw two random() values per arm. First draw below that arm's probability schedules one vehicle. Second draw selects R for [0,0.2), T for [0.2,0.8), L otherwise. Low uses 0.10 each, balanced and both disruptions 0.30 each, uneven uses 0.80 north and south and 0.20 east and west. Use IDs car_{second}_{arm}. Ambulance adds vehicle em1 scheduled at 45 on J01.E.in.1 through west, request amb1 at 45 ending 180. Blockage closes J01.N.in.1 via event block1 at 45 until 105. Precompute identical route files, order departures by second then ID and preserve vehicle parameters in the hash. Explicitly publish actual insertion differences.

Use final cumulative outcomes. Count non-null entered, passed and arrived respectively. Pending = scheduled minus inserted, unfinished = scheduled minus arrived. Throughput = 60 × passed / horizon. Mean travel = arrived minus entered for completed vehicles. Mean wait uses accumulated stopped seconds for completed vehicles. Unfinished wait is total stopped seconds of unfinished vehicles plus pending insertion age for those still outside. Road wait averages stopped seconds across all inserted vehicles by origin. Fairness gap is max minus min of at least two non-null road means. Normal wait averages inserted non-ambulances. Compute queues as sum of inbound queues per tick, then mean and peak. Count one wasted second per green junction-tick with zero count on all lit lanes and no stop-line crossing there. Ambulance delay = passed boundary minus scheduled request at. Recovery = seconds from passage or restoration to the first tick at or after that boundary with a green link whose inbound sample has positive count at that junction and no active ambulance, zero if already serving ordinary demand. Null on missing passage or recovery. Record explicit non-service in the report.

Target seeds 7, 42 and 99, horizon 180, five scenarios × three policies × three seeds = 45 runs. Archive input manifests, logs, per-seed deltas against each baseline, coverage and limitations. Distinguish these measurements from [native V1 results](docs/performance-results.md). No assumed winner.

## 10. V1 compatibility appendix

The four JSON examples below remain normative for the V1 tests, in fixture order. Reserve json fences here for that suite. See the [archived contract](docs/CONTRACT-v1.md) for original topic names, signatures, timings and storage. Never mix these records with V2 traffic.

### V1 Sensor reading

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":1,"timestamp":"2026-12-03T12:00:01.000Z","road":"north","arrivals":1,"departures":0,"queue_length":1}
```

### V1 Light command

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":2,"ready_since_tick":2,"group":"ns","green_s":12}
```

### V1 Light status

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":3,"timestamp":"2026-12-03T12:00:03.000Z","phase":"green","phase_started_tick":3,"active_group":"ns","next_group":"ew","ready_since_tick":null,"green_s":12,"lights":{"north":"green","south":"green","east":"red","west":"red"}}
```

### V1 System status

```json
{"version":1,"run_id":"79fe0454-639e-4d57-9a37-bedf74cdfa87","tick":3,"timestamp":"2026-12-03T12:00:03.000Z","mode":"adaptive","state":"running","mqtt_ready":true,"reason":null}
```
