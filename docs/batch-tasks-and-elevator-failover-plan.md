# Chat task lists and automatic elevator fallback

> Historical plan notice (2026-10-04): The queue-first urgent-delivery and two-lift-outage policies below were superseded by the submission compliance correction. Current behaviour is in `README.md`, `docs/design-document.md`, and `docs/submission-compliance-audit.md`.

Implementation plan prepared 29 September 2026 from the current repository. This document specifies future changes; no application code or running jobs were changed while preparing it.

Companion: [Dashboard redesign implementation plan](dashboard-redesign-implementation-plan.md). Implement these backend behaviours independently of that visual redesign, then use its separate Current and Queued sections to display them.

## 1. Required behaviour

Staff can paste or type a list of delivery and Logistics tasks into Agent chat. The application interprets the entire list, validates it, and processes urgent tasks before non-urgent tasks. Every input item receives a clear outcome and, when created, a job reference. Tasks waiting for a robot retain their place in a priority queue.

When an elevator is unavailable or develops a problem before a robot has begun entering it, the robot keeps its job and joins the other usable elevator's queue. The alternative may already be busy: that is a reason to wait, not to fail the task. If neither elevator can safely serve the journey, retain the task and show **Waiting for an available elevator**.

Physical occupancy is the boundary for automatic switching. A robot inside a car, crossing its threshold, or with uncertain occupancy must remain associated with that car and follow verified recovery. Do not release its reservation or claim it has joined another car's queue. Other robots outside the faulty car can still use the alternative elevator.

## 2. Product decisions for implementation

Use these defaults rather than leaving ordering and failure behaviour to the language model:

1. **Urgent first, FIFO within priority.** “Non-urgent” maps to the existing `normal` priority. Unspecified priority defaults to normal. Preserve input order between items with equal priority.
2. **No preemption.** Urgent work does not interrupt an assigned robot, take over an occupied lift, or discard loaded cargo. It moves ahead of waiting normal work when a compatible resource next becomes available.
3. **Robot compatibility still applies.** A Logistics task cannot monopolise delivery robots. Normal delivery work can start while urgent Logistics work waits for its compatible robot. The ordered list is dispatch preference, not a guarantee of global completion order.
4. **Queue urgent work when robots are busy.** This intentionally changes the existing rule that sends urgent jobs to housekeeping when no eligible robot is free. Apply the same priority policy to chat single-task creation, chat batches, and PMS work. Mandatory human handoffs for unsupported routes and existing robot-failure recovery remain.
5. **Respect earlier backlog.** Existing queued urgent work precedes new urgent work; new urgent work precedes queued normal work; earlier normal work precedes new normal work. Already assigned jobs are not reordered.
6. **No extra confirmation for complete, authorised lists.** Validate and submit once. If an item lacks required information, ask one consolidated clarification question before creating any jobs from that list. Clearly unsupported items receive explicit rejection results; valid items may proceed if there are no clarification blockers.
7. **Keep the same job through lift fallback.** Preserve job ID, robot assignment/generation, cargo, source, destination, priority, and PMS request identity. Do not cancel/recreate or briefly mark it failed.
8. **If both lifts are unavailable, wait.** Warn staff and keep monitoring. Time spent waiting alone does not fail the job or generate a housekeeping handoff. Actual robot faults, battery safety problems, cancellation, and uncertain lift occupancy still invoke their existing appropriate handling.
9. **Prefer Elevator 1 while healthy, fallback to Elevator 2.** Once a robot has selected a healthy alternative, keep that selection. Do not switch back merely because Elevator 1 recovers. Route selection must work symmetrically when Elevator 2 subsequently fails.

The urgent-queue policy is an explicit change from the current product behaviour, not a cosmetic sorting adjustment. Update its tests and documentation accordingly. Continuous urgent arrivals can delay normal work; show waiting age but do not secretly change staff-assigned priority.

## 3. Confirmed starting points

| File/symbol | Current behaviour | Required change |
| --- | --- | --- |
| `app/agent/tool_schemas.py` | Single delivery and Logistics creation tools | Add one batch creation tool and its bounded schema. |
| `app/agent/tools.py` | Creation immediately calls dispatch | Add a batch service entry point, with deterministic validation and receipt. |
| `app/agent/prompts.py` | No list-intake instructions | Require whole-list parsing and one batch submission. |
| `app/agent/runner.py` | Max 12 tool calls/four continuation rounds; offline parser finds one task; fallback answer reads first result | Keep call limits; support batch semantics and complete grounded summaries. |
| `app/agent/presentation.py` | Handles result arrays but pulls some requested fields from single-call arguments | Present per-item input, priority, disposition, and current job state. |
| `app/domain/hard_rules.py` | Validates and creates/assigns together; urgent resource shortages produce human handoff | Separate validation/intake from assignment; use priority queue for temporary robot shortage. |
| `app/dispatch/engine.py` | Queued promotion is urgent-first; fresh work may assign directly; urgent queue shortages escalate | Use one priority policy for all unassigned accepted work. |
| `app/operations/runtime.py` | Builds clients for both lifts, but passes only client 1 into the orchestrator | Enable both verified clients. |
| `app/operations/service.py: _move_job_in_car` | Hard-codes lift 1 and calls failure handling on availability errors | Delegate lift choice and recoverable unavailability to a route coordinator. |
| `app/orchestrator/lift_ride.py` | One fixed lift per ride; lift exceptions trigger handoff/failure before returning | Separate recoverable routing outcomes from terminal robot/occupancy faults. |
| `app/domain/state.py` | Per-lift durable wait queues, global sequence, revision-checked grants | Add atomic route transfer with preserved sequence and grant checks. |
| `take_lift_out_of_service`, `DispatchEngine.handle_lift_failure` | Invalidate waiters when a lift fails | Reevaluate/transfer safe waiters instead; retain unsafe owners. |
| `app/robots/adapters.py` | Delivery uses `ELEV_WAIT`/`ELEV_CAR`; Logistics uses `LIFT`; no car identity in adapter methods | Carry explicit selected/occupied car identity through simulated movement. |
| `app/persistence.py` | Checkpoint allowlists, rollback transaction, restart quarantine | Persist batch receipts, queue ordering, routing/health state with backward-compatible defaults. |

`atlantic-lift/README.md` documents two separate controller endpoints. That does not establish timing parity or physical routing. Test Elevator 2 through the public interface and keep all robot crossing guards. Do not modify the supplied `atlantic-lift/` package.

## 4. Chat batch intake

### 4.1 Input and priority interpretation

Accept numbered lines, bullets, newline-separated tasks, or a clearly enumerated sentence. Example:

```text
Please do these tasks:
1. Send two sealed towels to room 304.
2. Urgent: deliver a sealed toothbrush kit to room 105.
3. Move fresh linen from STORE on level 1 to SERVICE_ROOM on level 4.
4. Urgent: deliver one sealed bottle of still water to room 406.
```

Preferred ordering is items 2, 4, 1, 3. Show original item numbers so staff can match results to the input. Items can execute concurrently on different robots.

Parse priority per item. “Urgent” and unambiguous “ASAP” mean urgent; “not urgent”, “non-urgent”, and “normal” mean normal. A clear list-wide instruction such as “all urgent” applies unless an item overrides it. Do not infer urgency from guest identity, room number, or the model's own judgement. Use the existing room/robot-level conversions and request validators; missing required fields must not be invented.

Support at most 50 items per batch initially. A larger list receives an explicit limit message; never silently truncate it or rely on the 12-tool-call limit to stop intake partway through. Preserve explicitly repeated tasks as separate items: identical content is not proof of accidental duplication.

### 4.2 Tool and service contract

Add `create_job_batch` to the shared canonical tool list. Use `tasks` as a bounded array (`minItems: 1`, `maxItems: 50`). Each item contains:

| Field | Requirement |
| --- | --- |
| `input_index` | Unique positive integer preserving original list position. |
| `task_type` | `guest_delivery` or `logistics_run`. |
| `priority` | `urgent` or `normal`; host validates, normal is the default if omitted. |
| `room`, `item_text` | Required as appropriate for deliveries. |
| `origin_point`, `origin_level`, `destination_point`, `destination_level`, `load_description` | Required as appropriate for Logistics. |
| Existing load restrictions | Carry through weight, hot/open/alcohol/ID/signature properties supported by current delivery validation; never omit explicit restrictions from the user's request. |

Use a flat item object with nullable type-specific fields if that is the simplest common schema for the installed OpenAI, Gemini, and Anthropic adapters. Apply conditional requirements in Python and reject conflicting fields. Do not make provider-specific schema support a hidden dependency. The host fixes source to staff chat; the model cannot invent PMS request IDs or choose arbitrary job IDs, robot assignments, or queue positions.

Implement `BatchDispatchService` in a new `app/dispatch/batch.py`, using shared pure validators and normalised request objects. Return:

```text
{
  batch_id,
  submission_status: committed | needs_clarification | rejected,
  dispatch_order: [input_index, ...],
  results: [
    {input_index, task_type, priority, requested_fields,
     action, job_id?, robot_id?, team?, reason, queue_sequence?}
  ],
  counts: {created, assigned, queued, handed_off, rejected, needs_clarification},
  state_changes: [...]
}
```

`results` has exactly one receipt item per input item, including items that created no job. Keep original input order in the receipt and provide `dispatch_order` explicitly. Render the staff-facing priority groups using this order. Define counts as action-time receipt counts; display current job status separately because the scheduler may have advanced work before the chat answer returns.

### 4.3 Validation and commit boundary

1. Validate outer shape, size, unique indexes, types, enum values, and finite numeric limits before mutation.
2. Normalise and validate every task using the same room/item/manual-door/capacity rules as single creation. Refactor helpers rather than cloning rules into a second implementation.
3. If any task requires clarification, return all validation findings and create nothing. The agent asks one consolidated question with item numbers, retains the remaining list in context, and submits the corrected full batch. Complete items are labelled “Not submitted — awaiting details”, not “Queued”.
4. If there are no clarification blockers, commit accepted tasks together. Explicit unsupported/rejected tasks produce receipt entries without jobs; mandatory human-service tasks create their normal handoffs.
5. Add all robot-eligible tasks as unassigned queued work before assigning any of them. Only then run the common priority dispatcher against the entire existing queue, once.
6. Commit jobs, handoffs, simulator assignment state, receipt, and ordering counters in one rollback-capable unit. Release the fleet lock only after successful persistence; the execution scheduler cannot see a partly committed list.
7. Keep external model calls, controller reads, waits, and movement outside this transaction. Physical robot execution starts only after the commit.

The current aggregate lock checkpoints on release; that is not by itself an all-or-nothing batch transaction. Use/extend `DurableStore.transaction()` and implement equivalent rollback for ephemeral runtimes. A validation exception or disk failure halfway through must leave no partial jobs, orphaned handoffs, consumed assignments, or successful receipt. Be careful with the runner's existing outer lock and checkpoint behaviour: a failed save must prevent scheduler execution, not expose uncommitted state.

### 4.4 Retry protection

Add a browser-generated `client_message_id` to each chat submission. Retain it on a network retry of that submission. The HTTP handler and runner provide a trusted submission context to the batch service; do not let the model choose the authoritative idempotency key.

Persist a batch receipt keyed by conversation ID + client message ID + batch operation slot. Allow one creation batch per list turn. Repeated tool calls in the same continuation/retry return the existing committed receipt. After restart, repeated submission returns the same jobs. A changed normalised payload under a committed key is a conflict requiring review, not permission to create another list. A clarification-only response creates no committed receipt; the corrected follow-up is a new message submission.

Use per-item identities derived from the submission and input index. Do not deduplicate by task text. A deliberate new user message asking for the same tasks gets a new message ID and can create new work.

Handle response-loss ambiguity with receipt lookup before another mutation. Legacy clients without `client_message_id` may receive a server-generated identity, but document that replay safety across independent HTTP retries requires the new client field. Never advertise exactly-once behaviour for unidentified legacy retries.

### 4.5 Agent responses and demo mode

Update prompts to read the full list before mutation and use one batch call. Do not issue sequential single-task calls where an early normal task can claim a robot before a later urgent task has been considered.

Update `HeuristicAgentModel.answer`, `present`, and the fresh-state reconciliation path so all batch items and any rejections remain visible. The existing fallback's first-result-only behaviour is insufficient. If state changes while the answer is being generated, retain the immutable batch receipt and overlay fresh states; do not replace it with a fleet-only answer that loses item outcomes.

Suggested response structure:

```text
Created 4 tasks: 2 urgent and 2 normal.
Urgent: [original item / job / destination / assigned or queued]
Normal: [original item / job / destination / assigned or queued]
Waiting tasks start in priority order as compatible robots become available.
```

Use only confirmed outcomes; the example is a format, not a promise that all four are assigned. Show validation/rejection results as their own rows.

Extend the offline demo parser for a documented numbered/bulleted format and per-line urgency, including negation. If it cannot parse an entire list, ask for a clearer format without creating only the first task. Use deterministic model stubs for integration tests; no paid model calls are required for the regression suite.

## 5. Shared job priority queue

Introduce a persisted `dispatch_sequence` on jobs and `next_dispatch_sequence` on system state. Allocate sequence in original input order under the state lock; sort eligible waiting jobs by `(priority_rank, dispatch_sequence, job_id)`. Keep sequence when priority changes so age within a priority class remains stable. Do not use updated timestamps as queue age.

Single-task and PMS intake must also enter the same queue before promotion. Otherwise a freshly created normal job can bypass an older urgent job. Extract admission from direct assignment in `decide_guest_delivery` and `decide_logistics_run`, then keep their public dispatch results compatible through the common dispatcher.

Remove only the “no eligible robot => urgent housekeeping handoff” branches in both admission and queue promotion. Preserve manual-door handoffs, unsupported-load rejection, guest receipt requirements, cargo recovery, and real robot-failure handling. Queue reason should explain the current shortage without promising a start time.

Backfill legacy sequence values once in stable `(created_at, job_id)` order, persist them, and validate uniqueness/next-counter bounds. Add batch ID/input index to job summaries for traceability. Never reorder assigned work during migration.

## 6. Lift selection and fallback coordinator

### 6.1 Service boundary

Add `app/operations/lift_routing.py` with a `LiftRoutingCoordinator` shared by workflows, fault controls, and chat fault reporting. It owns:

- Observed/configured eligibility of each lift for a journey.
- Selecting a preferred car and the alternate.
- Notification of availability changes to waiting workflows.
- Deduplicated outage diagnostics and cooldowns.
- Deciding when a failed attempt may safely reroute versus require recovery.

`_move_job_in_car` asks this coordinator to carry out one journey leg. The coordinator uses the existing orchestrator for individual car attempts. Logistics may have a leg to the loading origin and another to the destination; each leg selects independently. Dock returns and automatic cancellation recovery use the same routing path without changing their separate lifecycle rules.

The language model reports intent/fault observations; Python chooses the elevator. Do not expose a chat tool that bypasses routing safety by directly reserving a chosen car.

### 6.2 Eligibility and observations

Maintain a per-car health record with status, reason code/text, observation time, revision, retry-after time, and any explicit operator hold. Distinguish:

| Condition | Routing treatment |
| --- | --- |
| Healthy, idle | Eligible. |
| Healthy but reserved / passenger movement / grant pending | Busy, still queueable. Do not interpret normal motion or closed doors as a fault. |
| Out of service / inspection | Exclude until verified recovery or explicit hold clearance. |
| Unreachable / stale observations | Exclude from new grants; attempt alternate; keep retrying bounded health reads. |
| Persistent obstruction / overload / mode-acquisition failure | Mark unavailable for new routing after bounded verification; alternate only if safe to leave current attempt. |
| Reservation retained for another robot's recovery | No new grant for this car; other car may serve safe waiters. Never clear retained ownership. |
| Route/landing unsupported | Ineligible for this journey; another car cannot bypass a building-wide manual-door restriction. |

Suggested configurable defaults: health refresh every 2 seconds, observations stale after 5 seconds, failed-attempt cooldown 5 seconds growing to a 30-second maximum, and two consecutive healthy samples before automatic reentry. Initial fresh healthy observations can establish availability without waiting through recovery hysteresis. Use monotonic time for deadlines. Store diagnostic timestamps, not process-specific monotonic deadlines, across restart; reprobe controllers on restart.

Keep HTTP/controller I/O outside the aggregate state lock. On grant, compare both queue revision and selected-car health revision under lock, then perform the existing immediate availability and crossing checks. A cached healthy observation is not proof of an open safe threshold.

### 6.3 Queue migration rules

Use the existing global `LiftWaitRequest.sequence`; do not give a rerouted robot a new place at the back. Add an atomic `transfer_lift_wait(request_id, to_lift_id, reason, expected_assignment, expected_route_revision)` operation:

1. Check current job, robot, generation, execution owner, and ride run.
2. Require a waiting request and verified absence of an active/uncertain reservation for this robot.
3. Change the selected `lift_id` on the same durable request, retaining request ID, original sequence, enqueue time, and priority source.
4. Increment routing revision and both old/new queue revisions; wake both queues.
5. Record an event containing old car, new car, reason, queue sequence, and observation evidence.

The global sequence is currently required to be unique even across old records. Do not clone a historical wait record using the same sequence. Use the job/audit event history to preserve old route information.

Transferred work merges with the target queue by current priority and original sequence. Existing urgent waiters stay ahead of normal transferred work. The active lift owner is never displaced. Display new queue position from the backend projection after the transfer.

For the both-unavailable case, retain the same waiting request attached to its last selected car, but annotate `waiting_for_available_lift` and `eligible_lift_ids: []`. Its attached car is a routing preference, not a usable reservation. The coordinator evaluates both cars on each relevant wake and transfers when one becomes suitable. The UI should say “Waiting for either elevator”, not promise that the last selected car will serve it. With no previous selection, initialise to the configured preferred car while keeping the all-unavailable blocker.

### 6.4 Pre-boarding failure and retries

Refactor the ride boundary so a logical journey leg owns one wait request and run identity across safe car attempts. Individual attempts own their reservation and controller session. The current `run_ride` enqueues and `finally` calls `finish_lift_run`, which invalidates waiters; that ownership must be separated before adding retries.

For an attempt that reserved a car but has not boarded, reroute only after:

- Any approach command has stopped/completed at a verified safe point.
- Robot is verifiably outside the car and `crossing_uncertain` is false.
- No boarding command was committed or remains uncertain.
- The old mode/session cleanup is verified, using the existing conservative cleanup rule.
- The old reservation is safely released using matching job/generation/run identifiers.

Atomically return that logical wait request to waiting, clear its live reservation link, retain the original sequence, and transfer. Keep the released reservation and attempt in audit history. Existing granted-to-waiting invariants must be updated specifically for this verified retry transition; do not allow arbitrary reservation reactivation.

Add typed attempt outcomes such as `completed`, `reroute_safe`, `cancelled_stable`, `recovery_required`, and `terminal_robot_failure`. Include the actual attempted car and cleanup evidence. An ordinary timeout is not automatically `reroute_safe`; classify it using movement/occupancy/session state.

The coordinator consumes `reroute_safe` internally, waits/retries, and returns to `_run_job_workflow` only on completion, cancellation, or an actual terminal/recovery outcome. Never return `success: false` merely for waiting: the existing workflow treats that as failure and can mark the robot stuck. Keep `WorkflowRecord.status` active and publish phases `rerouting_lift` or `waiting_for_available_lift` while waiting.

Do not call existing `_handle_lift_failure`/`handle_lift_failure` before deciding whether a safe alternative exists. Those functions already mutate the job, create handoffs, and invalidate queues. Split infrastructure availability reporting from terminal ride/robot recovery handling rather than trying to undo those mutations afterward.

### 6.5 Faults after crossing begins

Once boarding begins, automatic transfer is forbidden until existing recovery proves the robot outside and the car clear. Preserve reservation, cargo ownership, maintenance handoffs, and all current crossing checks. A legitimate unsafe ride may still require a terminal job outcome/human handoff; the new non-failure rule applies to recoverable infrastructure unavailability, not to fabricated success after a physical incident.

Explain this distinction in UI text: **Elevator unavailable — using Elevator 2** versus **Robot inside Elevator 1 — staff recovery required**. Avoid automatically replaying the original service task after extraction; use existing recovery and staff reconciliation semantics.

### 6.6 Fault controls and chat fault reports

Change `take_lift_out_of_service` and `report_lift_fault` to publish an infrastructure incident and wake all affected waiters. Waiting robots reroute; the active robot is evaluated against the occupancy boundary. Repeated reports update one incident instead of producing one maintenance handoff per polling tick or per unaffected robot.

Infrastructure-only maintenance records must not set `related_robot_id` as if every waiting robot needs physical recovery. Use a lift-scoped incident (`related_lift_id`, no robot ownership) and `update_job=False`; if existing handoff storage requires a job, link one representative job without changing it and list affected jobs in incident/audit metadata. Reserve robot-associated maintenance handoffs for actual robot/occupancy recovery.

An explicit staff-reported fault places a routing hold on the car. Generic healthy telemetry must not immediately override it. Existing Restore controls should verify health and clear that operator hold when successful, then wake waiters. Observed transient transport faults can clear automatically after healthy observations.

Do not claim a chat fault report successfully issued controller maintenance commands unless that tool actually did so. A routing hold and a physical controller out-of-service command are distinct recorded actions.

### 6.7 Car-specific robot context

Add explicit selected/occupied lift identity to adapter/simulator context and snapshots, persisted wherever needed for recovery. Pass `lift_id` into lift approach, boarding, alighting, door-observation, and crossing-guard operations. Preserve existing adapter defaults for older tests where appropriate, but production must pass the selected identity.

The current simulated waypoints are generic. For this simulator, use a documented car-specific context around those existing waypoint names; verify that the selected car's controller supplies every door/position check. Do not use an Elevator 1 door sample to board Elevator 2. Do not fabricate physical map coordinates. If actual distinct approach paths are introduced later, represent them as configured per-car waypoints.

Revalidate pickup level from current robot telemetry before each attempt. Same-level movements continue without a lift. Keep building-wide manual-door restrictions and floor-to-level conversions unchanged. Elevator 2 requires equivalent full-ride tests for both delivery and Logistics robots before enabling it in the default runtime.

## 7. Observability and dashboard integration

Extend snapshots and grounded agent facts additively with:

- Batch ID, input index, dispatch sequence, and backend-projected unassigned queue order.
- Lift health/hold status and reason for each car.
- Selected car, previous car, reroute reason, route revision, logical wait ID/sequence, and current queue position.
- Workflow phase and blocker distinguishing waiting for a robot, waiting for a specific lift, and waiting for either lift.
- Robot selected/occupied car identity.

Update `jobProgress`, `recoveryProgress`, agent summaries, and any literal “Elevator 1” phase fallbacks to use actual routing data. A cancelled recovery journey can also queue for Elevator 2; do not leave hard-coded car names in its text.

Dashboard examples:

- **Queued · Urgent · Waiting for an eligible delivery robot** — unassigned jobs section.
- **Assigned to Delivery 1 · Waiting for Elevator 2 · #2 · Elevator 1 out of service** — current jobs section and robot card.
- **Waiting for either elevator · Both unavailable · Task retained** — current jobs; warning, no failed-job classification.
- **Recovery required · Robot may occupy Elevator 1** — persistent recovery alert.

A temporary infrastructure incident may degrade system health and appear in Failure records, but must not create a false job failure badge or robot recovery button. Update the previous dashboard plan's incident derivation to exclude lift-only maintenance records from robot incidents.

Provide audit events for batch validation/commit/replay, per-item result, priority changes, route selection/transfer, availability hold/clear, wait/resume, cleanup proof, and retained occupancy. Emit events on state changes, not every retry tick. Preserve existing PMS delivery identity and outbox deduplication; lift waiting/rerouting must not send a PMS failure status.

## 8. Persistence, restart, concurrency, and cancellation

- Add new serializable domain types to the `TYPES` allowlist and fields to `STATE_FIELDS`; plain durable receipt dictionaries are also acceptable if validated.
- Validate batch receipt/job references, sequence uniqueness, route revisions, and one active routing request per robot/journey.
- Load older checkpoints with safe defaults. Reconstruct ordering deterministically, but do not infer completed cleanup, cleared holds, or empty car occupancy.
- Keep the existing restart quarantine of interrupted assignments and lift waits. Restoring a saved request does not authorise automatic replay or switching of an uncertain robot. Fresh unassigned queued jobs may dispatch after normal startup reconciliation.
- Cancellation while waiting removes the original service wait and enters the existing cancellation controller as appropriate; no stranded wait request or second robot assignment. Recovery travel receives its own logical journey and normal-priority lift wait as currently intended.
- Priority changes preserve original sequence and update both the unassigned job queue and any active lift wait ordering under lock.
- Keep lock ordering explicit: aggregate state transitions under the state lock; controller I/O and waiting outside it; no callback that reacquires incompatible workflow locks while holding a car session lock.
- Concurrent outage observation, cancellation, priority change, and grant must resolve through identity/revision checks. A stale health sample or stale route must never grant the wrong car.
- Two cars can each serve one robot concurrently. Do not add a global ride lock that serialises both elevators. One robot must never own two active reservations or commands.

## 9. Implementation sequence

### Step 1 — Capture current behaviour and design contracts

Read the files in section 3, existing batch-adjacent agent tests, `tests/test_lift_queue.py`, `tests/test_lift_ride_orchestrator.py`, and `tests/test_cancellation_recovery.py`. Record baseline results and the tests whose expected urgent-shortage or pre-boarding lift-failure behaviour intentionally changes.

Write fixture contracts for batch receipts, priority sequences, routing outcomes, and health/route projections before wiring UI rendering.

### Step 2 — Common admission, ordering, and persistence

Refactor pure validation/intake from assignment. Introduce persistent dispatch sequence, common queue promotion, and the new urgent-shortage queue policy. Test single chat and PMS compatibility, manual-door rules, compatibility-aware ordering, and legacy checkpoint loading.

Gate: new normal work cannot bypass older urgent work; no assigned robot is preempted; urgent tasks remain queued during a temporary shortage.

### Step 3 — Atomic batch service and chat integration

Add `app/dispatch/batch.py`, schema/tool registration, retry identity propagation through both integrated and standalone chat HTTP paths, persisted receipts, full-result presentation, and offline list parsing. Preserve provider call limits and schema compatibility.

Gate: one list creates the correct set exactly once with urgent-first assignment, complete outcomes, rollback on commit failure, and no mutation for clarification-blocked batches.

### Step 4 — Two-car identity and eligibility

Add car context to adapters, eligibility/health records, and the routing coordinator. Verify Elevator 2 through fake-controller tests and an isolated real-controller smoke run. Then pass both clients to the orchestrator in the default runtime.

Gate: either car can perform a full trip with the correct guard, door data, floor conversion, and reservation identity; both can work concurrently.

### Step 5 — Safe wait transfer and orchestrator outcomes

Implement logical-journey ownership, atomic queue transfer, verified pre-boarding retry cleanup, health-revision grant checks, and both-unavailable waiting. Replace premature failure handling in operations, dispatch, orchestrator, fault controls, and chat fault reports.

Gate: safe unavailable-lift cases retain the job, robot, cargo, and queue age; uncertain crossing retains its old reservation and recovery path. No retry loop produces false success or endless rapid switching.

### Step 6 — Recovery/PMS/UI integration

Exercise dock returns, loaded cancellations, guest timeouts, priority changes, cancellation while waiting, shutdown/restart, and PMS reporting. Add actual car/reason/position to chat and dashboard without depending on completion of the larger dashboard redesign.

Gate: waiters are visible as current work, completed service remains completed if later internal work has trouble, and no infrastructure-only alert implies that a healthy waiting robot needs extraction.

### Step 7 — Full verification and documentation

Update README, `docs/known-gaps.md`, and relevant execution/queue documentation only after evidence supports the new capabilities. Record intentional behaviour changes and screenshots/logs from isolated scenarios. Do not report Elevator 2 parity or exactly-once batch retries without corresponding tests.

## 10. Acceptance tests

### Batch and priority

1. Normal task listed before two urgent tasks: urgent items obtain compatible free robots first.
2. Equal-priority items preserve input order; legacy queued work preserves FIFO ahead of new work.
3. New normal task cannot bypass queued urgent work through single-task or PMS intake.
4. Urgent Logistics waiting for its robot does not prevent eligible delivery work.
5. All robots busy: valid urgent/normal jobs remain queued, with no shortage-only housekeeping handoff.
6. One ambiguous item: no batch jobs created; one consolidated clarification request identifies the item.
7. One unsupported item with otherwise complete valid tasks: valid jobs created together; rejection appears explicitly with its original index.
8. “Not urgent” does not match urgent; list-wide priority and item overrides work.
9. More than 12 valid tasks succeed through one batch tool; 51 items are rejected explicitly without partial creation.
10. Intentional repeated identical items create separate jobs; replay of the same submission does not.
11. Concurrent identical submissions, response loss, repeated provider tool call, and restart replay return one committed receipt.
12. Changed payload under committed key is a conflict; disk failure rolls back jobs, assignments, handoffs, counters, and receipt.
13. Agent answer after scheduler activity includes every receipt item with reconciled current states.
14. OpenAI/Gemini/Anthropic schema conversion, standalone chat, and offline list demo are covered without live model calls.

### Lift fallback

1. Elevator 1 unavailable before assignment/journey: robot selects/queues for Elevator 2; same job, no failed state or PMS failure.
2. Elevator 2 busy: robot waits in its urgent/FIFO queue and starts after its current owner releases it.
3. Elevator 1 fails while several robots wait: all safe waiters transfer once, preserving priority/original global sequence.
4. Transfer races with priority change, grant, or cancellation: one final owner, consistent queues, no stale grant.
5. Both cars unavailable: workflow remains active and observable, no busy retry loop or terminal failure; restoration wakes it.
6. Elevator 2 later fails before boarding: symmetric fallback to healthy Elevator 1.
7. Elevator 1 recovers while robot waits on healthy Elevator 2: no gratuitous switch-back.
8. Fault after reservation but before boarding: reroute only after command/session cleanup and verified release.
9. Cleanup cannot be verified: retain reservation and recovery warning, no alternate grant.
10. Fault during boarding, riding, or alighting: current crossing/recovery guards remain; no simultaneous reservation in the other car.
11. Robot trapped in Elevator 1: another safe robot can use Elevator 2.
12. Lift fault is reported via controls, chat, or controller observation: consistent routing result without duplicate recovery handoffs.
13. Explicit staff fault hold is not cleared by one healthy sample; verified Restore clears the hold and wakes waiters.
14. Both robot kinds ride each car with correct selected-car door samples and occupied-car identity.
15. Same-level job uses no lift; manual-door destination remains a human-service route on both cars.
16. Logistics journey to load and journey after loading both reroute appropriately; cargo is retained.
17. Dock return and cancellation recovery use alternate car queues; original completed/cancelled task keeps its state.
18. Cancellation/restart while waiting does not replay movement, leak a reservation, or erase cargo ownership.
19. Slow/unreachable controller does not hold the fleet lock or block the other elevator's work.
20. Transient mode timeout, obstruction, actual robot fault, and unknown occupancy produce distinct, evidence-based outcomes.

Suggested new test modules: `tests/test_batch_dispatch.py`, `tests/test_agent_batch_tasks.py`, `tests/test_lift_routing.py`, and `tests/test_lift_failover.py`. Extend existing persistence, hard-rules, dispatch, provider-schema, agent presentation, UI, cancellation, and invariant tests.

Run targeted tests during each step, then:

```powershell
python -m unittest tests.test_batch_dispatch tests.test_agent_batch_tasks tests.test_lift_routing tests.test_lift_failover -v
python -m unittest tests.test_hard_rules tests.test_dispatch_engine tests.test_dispatch_failures tests.test_lift_queue tests.test_lift_ride_orchestrator tests.test_cancellation_recovery tests.test_state_invariants -v
node tools/review_lift_queue_ui.cjs
node tools/review_trip_failure_ui.cjs
node tools/review_chat_details.cjs
node tools/review_snapshot_order.cjs
python -m unittest discover -s tests
```

Update intentional old expectations rather than deleting tests wholesale. Parameterise the live lift smoke harness for both car IDs and add failover scenarios against isolated app/controller processes and a temporary database. Do not fault the user's running lifts or create real operational jobs merely to validate the implementation.

## 11. Completion criteria

One chat list produces a complete, durable item-by-item receipt and correct urgent-first dispatch. Waiting urgent work stays queued. A recoverable elevator outage sends a safe robot to the other car's queue without failing/recreating its job. Both-unavailable waiting is visible and resumes when possible. Occupied-car recovery protections remain intact, all current work is accurately represented in chat/dashboard, and the behaviour survives retry, concurrency, and restart tests.
