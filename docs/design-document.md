# Hotel Robot Operator - Design Document

Release 1.1.0

## Operating Model

Hotel staff see one local application. The operations runtime owns one `SystemState`, one robot service, one dispatcher, one PMS poller, two lift clients, a routing coordinator and ride orchestrator, and the audit logs. Chat, controls, the PMS worker, and the dashboard use those instances. A re-entrant state lock serializes mutations from threaded HTTP requests and makes lift reservation check-and-create atomic. `ATLANTIC_LIFT_BASE_URL` lets a clean local extraction address its own supplied controller when default ports are occupied.

The operations CLI checkpoints this aggregate to a full-synchronous SQLite database. A process lease prevents a second dispatcher from opening the same database. The database includes a unique PMS inbox and versioned JSON checkpoints decoded through an allowlist of record types. Storage errors stop further motion; partial PMS page processing rolls back before another attempt.

The code separates decisions from device execution. Domain rules decide whether work can exist and who may handle it. Robot adapters translate vendor-specific commands. The routing coordinator selects an available car; each lift client treats controller writes as unconfirmed button presses and verifies the resulting state. This separation keeps one set of hard dispatch rules across chat, PMS, and staff controls while isolating simulator-specific movement.

## Data And Invariants

`SystemState` stores jobs, three domain robots, handoffs, PMS request ids, and lift reservations. The state validator checks assignment ownership, room validity, PMS uniqueness, human ownership, and reservation exclusivity.

Each new robot assignment increments a generation. Delayed assignment-bound controls must match job and generation; old completion/release actions cannot alter another job. Battery values accept finite fractions consistently. Exactly 20 percent delivery and 35 percent logistics battery remain eligible, and crossing below a starting threshold does not cancel an existing assignment.

An empty, unassigned delivery robot safely charging at the ground-floor DOCK may be assigned at the same exact 20% threshold. Assignment ends charging before movement. The 35% Logistics threshold and active-job guarantee are unchanged.

The building module owns all numbering conversions:

| Hotel concept | Range | Example for room 304 |
| --- | --- | --- |
| Lift controller floor | 0-6 | 3 |
| Robot map/level | 1-7 | 4 |
| PMS guest floor | 1-6 | 3 |

Jobs use the required states: `new`, `queued`, `assigned`, `at_door`, `done`, `with_human`, and `failed`. State-transition methods reject backward or unsupported moves. A delivery finishes after staff press **Guest received**. A logistics run waits at its origin until staff press **Cart loaded**, then finishes after staff press **Cart unloaded** at the destination. The unassigned job queue and the assigned robots' per-car lift queues are separate; both put urgent work ahead of normal work while retaining admission order within a priority class.

Dispatch rules live in Python functions outside the model. Delivery robots carry sealed loads up to 5 kg and refuse hot, open, alcoholic, signature-controlled, or ID-controlled items. Delivery robots need at least 20 percent battery to start; exactly 20 percent qualifies. Logistics needs 35 percent. Floor 2 always goes to housekeeping because the controller cannot observe the hand-operated swing door. A normal delivery queues when neither delivery robot qualifies; an urgent delivery goes to housekeeping. An urgent job already queued is rechecked at promotion.

## PMS Request To Delivered Towel

1. Simulated time sets the mock PMS clock through its HTTP control endpoint.
2. `PmsPoller` reads pages until `has_more` becomes false. It commits each page's decisions, jobs, processed IDs, pending statuses and cursor together before sending status updates.
3. The poller checks the request id before dispatch. Repeated `req_2001` produces no second job.
4. The dispatcher validates the room and item, creates a job once, and picks an eligible delivery robot. If none qualifies, normal work waits in the job queue and urgent delivery goes to housekeeping. The PMS receives `accepted` with the human ownership in its note; no robot is assigned below the battery minimum.
5. The poller posts `accepted`, `rejected`, or `completed` through a retrying outbox. Human escalation remains `accepted` with the reason in the note.
6. The operations service starts an asynchronous workflow for assigned work. The robot joins a lift wait queue if it must change floors. HTTP reads and fault controls stay responsive during travel.
7. The delivery robot arrives at the room and the job enters `at_door`.
8. Staff press **Guest received**. The job enters `done`, the PMS receives `completed`, the robot releases its assignment, and queued work can take the freed robot.

If the guest does not collect the item within three simulated minutes, the runner attempts a safe return to the dock, moves the job to housekeeping, and reports the human ownership to the PMS.

## One Routed Lift Ride: State Machine

The orchestrator receives a job id, robot id, pickup floor, destination floor, destination robot level, and optional final waypoint. The route initially prefers Elevator 1; the coordinator observes both cars and chooses Elevator 2 if the preferred car is unavailable. The assigned robot retains its job while waiting for a car.

```text
validate assignment, robot location, and numbering
  -> select a healthy car; enqueue a durable per-car wait
  -> grant only the highest-priority valid waiter; reserve car atomically
  -> verify no inspection/out-of-service flag
  -> drive to ELEV_WAIT or LIFT
  -> enable controller and verify read-back
  -> request robot mode and wait for grant
  -> start 5 second heartbeat
  -> call pickup and verify safe open door
  -> hold, board, verify inside
  -> call destination and verify safe open door
  -> delivery: switch map and finish relocalization
  -> re-read door, hold, alight, verify outside
  -> release mode and confirm passenger state
  -> disable control and release this car's reservation
```

The safe crossing predicate requires the expected floor, idle motion, open doors, door-zone true, robot mode, control enabled, and no blocking status flag. A queue revision and assignment generation prevent stale observations from granting a car to the wrong waiter. The client polls again after delivery relocalization because register reads are not atomic and the earlier door sample can become stale.

Crossing authority is checked again at the robot command, each simulator movement step, and completion. It verifies assignment and reservation ownership, renews door hold, and checks lift conditions and heartbeat errors. Lost authority blocks movement and retains uncertain threshold occupancy. These checks model the required integration contract; actual devices still require a physical interlock because independent HTTP reads and robot motion cannot be atomic.

The VC-200 drops writes without reporting an error. The client reads back `control_enable`, polls `mode_state` for request/release, and repeats an unobserved floor call. Door hold and heartbeat use repeated writes. A 202 response means the endpoint accepted a write for bus processing; it does not prove the controller acted on it. A safe preboarding failure can release the car and transfer the same logical wait, original sequence, job, robot, and cargo to the other car. A healthy occupied car keeps its waiters queued. If neither car can serve the route, housekeeping receives a delivery and maintenance receives the lift incidents. Once boarding or occupancy becomes uncertain, rerouting stops and the original reservation remains locked for verified recovery.

Passenger traffic can keep robot mode pending across several door dwells. The acquisition window allows 180 seconds. If acquisition raises inside the context manager's `__enter__`, the context manager issues release itself because Python will not call `__exit__`.

## Failure Ownership

The dispatcher creates separate records for the guest problem and the machine problem. Housekeeping owns an interrupted delivery. Maintenance owns a stuck, blocked, lost, or offline robot and a failed lift. The job stops claiming progress after human handoff. A car outage before boarding first offers safe rerouting. If neither car can serve the route, the delivery is handed to housekeeping and both lift faults are reported to maintenance; the loaded robot remains unavailable until staff reconcile its cargo. A car fault during a ride or an uncertain crossing instead keeps its reservation for recovery.

The application releases a reservation after a verified safe preboarding failure. It keeps the reservation active when the robot reports `inside_lift`, or when a boarded or crossing robot's occupancy cannot be proved clear. This conservative lock prevents another robot from approaching a possibly occupied car. Maintenance sees the lift id, robot id, floor inferred from robot level, and failure reason. Waiting requests are checkpointed, but restart quarantines them rather than assuming an interrupted ride can resume safely.

Forced job failure keeps goods aboard and leaves the robot at its current physical location. Staff must complete the human recovery before marking the robot available.

The maintenance extraction form requires an exact reservation and assignment generation, a stopped workflow, an open maintenance handoff, staff identity/note, and confirmation of extraction, clear car/threshold, and removed cargo. Fresh controller telemetry must show a stationary car at the declared landing with open doors. The operation updates simulator location, releases that reservation, and records the recovery together. It leaves guest delivery ownership with housekeeping. Ordinary recovery and lift restore cannot clear an occupied car.

## Robot Reconciliation

`RobotControlAdapter` gives the orchestrator one interface while preserving manufacturer differences.

Delivery robots load one map at a time. After the lift carries one to a new level, the adapter switches maps and waits up to 15 seconds for relocalization before it opens the alighting step. A wrong map produces `lost`. Delivery waypoints include `ELEV_WAIT`, `ELEV_CAR`, the ground `DOCK`/`KITCHEN`, and room doors on the matching guest level.

An empty, healthy, unassigned delivery robot at the ground-floor `DOCK` charges at a simulated one battery point per eligible minute, in whole-point steps. It can take a new job at exactly 20%, ending the charge session before movement. Charging advances only with observed operational time or an explicit simulation step; stopped-app time adds no charge. A robot away from the dock is not automatically recalled. Logistics does not charge automatically.

The logistics cart has fixed route points and reads its level from floor tags. It does not switch maps or relocalize. Each job records origin and destination levels so repeated runs start from the cart's actual location. The dispatcher validates that each named service point exists on its level and applies the manual-door rule to both route ends. The workflow moves the cart to the origin, waits for a staff loading acknowledgement, transports it to the destination, and waits for the unload button.

## Agent Architecture

The integrated chat supports native OpenAI Responses, Gemini generateContent, and Claude Messages adapters. OpenAI keeps its pinned default `gpt-5.4-mini-2026-03-17`; Gemini and Claude default to `gemini-3.8-flash` and `claude-sonnet-5`. The setup page offers provider-specific recommended model choices from `app/agent/provider_factory.py` plus Custom entry for other model IDs; these choices are not a backend allowlist. Each adapter translates the same approved tool schemas into its provider's protocol. The runner alone executes functions against locked live state and returns each exact result with the provider call id. It caps a turn at four tool rounds and 12 calls, then records the answer. It carries at most 12 historical messages in a context namespace tied to provider, model, and credential version.

Final operational assertions are application-rendered from tool results and checked facts. The runner re-reads domain state and lift observations after generation. If facts changed, it replaces the answer with a current-state explanation. Provider prose is retained separately in the audit, so unsupported model claims do not become staff instructions. The model still plans actions and selects tools; this restriction trades prose flexibility for verifiable status.

The model cannot access state objects or controller clients. Agent tools expose job creation/change/cancel/complete, fleet and lift status, handoffs, escalation, fault reports, and decision explanation. Those tools call the same dispatcher and job service as non-chat paths. A prompt instruction cannot add a room, bypass battery rules, send Logistics to a guest corridor, or put two robots in one car.

Each agent turn records the model id, user message, assistant answer, tool names, arguments, provider call ids, results/errors, timestamps, and declared state changes. Operations actions record before/after state and errors in a second log. The audit view merges both by timestamp.

The repository retains `HeuristicAgentModel` for deterministic tests and an explicit offline demo. The production runtime uses it only when `HOTEL_AGENT_MODE=offline`; it does not silently replace a missing API key. The process captures each provider credential from its environment variable at startup. The browser changes only provider and model settings; a revision check prevents stale settings writes. Each chat turn captures one fresh adapter and the selected environment credential before provider I/O. A changed environment key requires restart. No real-provider validation is claimed by the automated acceptance evidence.

The setup and integrated chat routes require loopback binding and peer, a local Host, matching Origin when present, and a process token. Responses omit CORS and use no-store. Provider requests use bounded responses, normal TLS checks, and no redirects; errors are reduced to fixed categories before they enter chat or audit. OpenAI may use a validated custom base URL from the environment. Environment credentials remain in process memory and are never accepted through the UI or persisted by the application; process inspection and crash dumps remain outside this protection.

## UI And Shift Simulation

The web app serves static HTML, CSS, and JavaScript from the Python HTTP server. Five views cover agent chat, operations, fault controls, audit, and API / Agent setup. The dashboard discards superseded requests and invalidates pending reads on mutations. Snapshots include capture sequence, response completion time, and lift observation intervals; they do not claim atomic sampling across devices. Ride controller waits run outside the aggregate request lock, so an operator can fault a robot or lift during travel. PMS status posting remains serialized and can briefly occupy the lock up to the configured request timeout.

Simulation time advances robot movement and dock charging, sets the PMS mock clock over HTTP before polling, promotes queued jobs when robots become eligible, and enforces delivery wait timeouts. In real-time mode, eligible work and charging advance automatically; in simulation mode staff advance the clock. Lift physics keep the supplied controller's real-time clock, so a live ride can take longer than the simulated command that triggered it.

The UI uses a compact industrial console: cold neutral surfaces, dark controller panels, green normal status, amber risk, and red critical failures. Desktop and 390-pixel mobile browser checks cover navigation, tables, controls, audit, and error presentation.

## Least-Certain Decisions And Residual Risk

Both simulated cars are routed by one coordinator. Elevator 1 is preferred; Elevator 2 can take an initial or safely transferred preboarding wait. This improves availability, but the simulators share `ELEV_WAIT`/`ELEV_CAR` or `LIFT` approach points and track the selected car separately. We are least sure this abstraction would transfer to a physical lobby: real per-car paths need a site survey and a physical interlock before deployment.

The integrated operations CLI persists jobs, PMS state, robot state, clock, reservations, lift waits, and audit records. Restart quarantines interrupted assignments and lift waits, preserves possible car occupancy, and never replays an uncertain physical command. PMS status delivery is at least once, with idempotent status semantics and monotonic status ranks. We chose a single-process SQLite checkpoint and lease for this small local fleet. We are unsure how far that choice scales; a multi-host dispatcher needs different ownership, storage, and hardware reconciliation.

The agent uses a bounded function-calling loop. The application serializes tool mutations under one state lock and limits each turn to four rounds and 12 calls, so model-selected actions pass through the same hard rules as other inputs. This favors auditable control over open-ended model autonomy. Scripted provider tests cover protocol handling, but live paid-provider behavior is still unverified; that evidence gap is a separate source of uncertainty.

The three-minute door timeout serializes receipt against recovery: the first transition at the exact deadline wins. HTTP telemetry is sampled, so software checks cannot guarantee that a real door stays open throughout a physical crossing. We chose repeated checks and a conservative locked-reservation recovery path for the simulator, but physical interlocks and authenticated clearance remain necessary for real devices. General job deadlines and device-level safety certification are also outside the MVP; `known-gaps.md` records these limits.
