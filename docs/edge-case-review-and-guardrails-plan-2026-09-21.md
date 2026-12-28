# Edge-case review and guardrail implementation plan

Reviewed 21 September 2026 against the current application, using the user's priority list.

The system handles many of the dispatch and ownership boundaries correctly, but it does **not** yet handle every requested case. The main gaps are crossing safety during changing lift conditions, restart durability, stale asynchronous information, truthful final agent answers, and restoring service after an occupied-car failure.

## Evidence and scope

- Existing suite: `python -m unittest discover -s tests -q` — **202 tests passed** in 23.923 seconds.
- New diagnostic run: `python tools/review_edge_cases.py` — **48 cases: 33 PASS, 15 FAIL, zero probe errors**. The failures group into eight findings below. Several cases contain multiple boundary values or trials; these counts are not a statistical reliability measure.
- Machine-readable observations: [review evidence](../logs/edge-case-review-2026-09-21.json).
- Reproducers: [Python review runner](../tools/review_edge_cases.py) and [JavaScript response-order probe](../tools/review_snapshot_order.cjs). Run from the repository root with the project's Python environment and Node.js on PATH. The Python runner intentionally exits 1 while any guardrail fails. It overwrites the dated evidence file on rerun.
- No production fixes were applied. The application and supplied controller sources were left unchanged. A manifest comparison checked 61 product files with no differences. The submission archive and manifest were not rebuilt.

These checks use isolated application runtimes, controlled thread interleavings, and instrumented controller boundaries. Contention runs through the operations HTTP service; ignored lift commands use the actual `LiftClient` against a localhost HTTP server returning 202 without executing writes. PMS interruption tests inject errors at the client/commit boundaries. The UI test executes the actual `refreshSnapshot` function with deliberately reordered promises, without a browser.

The supplied live controller was not subjected to all these injected races. In particular, its public fault API does not expose inspection injection. Agent checks use scripted providers and the offline model; no live provider key was configured and no paid model call was made. A green scripted rule-enforcement test verifies the tool boundary, not every possible live-model response.

## Results in the requested order

| Requested case | Result | Observed behavior |
| --- | --- | --- |
| Two delivery robots request Elevator 1 | PASS | Both jobs progress; maximum observed reservations, occupants, and committed crossing/riding reservations are each one. No unnecessary human handoff. |
| Delivery and Logistics request Elevator 1 | PASS | The same exclusivity holds, including Logistics' explicit loading step. |
| Out-of-service, inspection, or closing doors before the final boarding read | PASS | All three prevent boarding in the injected cases. |
| Those changes after the final read or during crossing | FAIL | All six variants allow simulated boarding to complete before the ride subsequently fails. See F1. |
| Room 304 and wrong map conversion | PASS | PMS floor 3, lift floor 3, physical robot level 4, and active map 4. An inconsistent destination level is rejected before entry. |
| HTTP 202 with no controller action | PASS | Control enable, robot-mode acquisition, wrong-floor arrival, and closed doors at the correct floor independently time out without reporting success. |
| Manual landing door, rooms 201–220 | PASS | All 20 route to housekeeping without assigning a robot. Logistics routes involving that landing are also blocked. |
| Stuck, lost, or offline inside the lift | PASS for containment | Guest work goes to housekeeping and the robot fault to maintenance. Cargo, occupancy, and the reservation remain retained. Unsafe recovery is refused. |
| Stuck, lost, or offline outside the lift | PASS | Guest handoff remains open; confirmed staff recovery permits robot reuse. |
| Return to service after an in-car failure | FAIL for recovery | Restoring the lift does not clear uncertain occupancy. There is no supported maintenance recovery path; a subsequent delivery cannot use the retained car. See F6. |
| Receipt just before, at, and after 180 seconds | PASS for exclusivity | At 179.999 seconds receipt completes the job. At/after the deadline, timeout-first claims recovery and rejects the competing receipt. Receipt-first at exactly 180 seconds completes without a handoff. Twenty simultaneous trials produced no completed job with an open guest handoff. |
| Duplicate PMS request before processing, while active, and after completion | PASS within one runtime | One job is created. Duplicate pages do not regress the completed PMS status. |
| Duplicate PMS request after restart | FAIL | Recreating the application runtime against the same PMS creates a new job for the completed request and posts `accepted`. See F2. |
| PMS poll failures and acknowledgement response loss | PASS within one runtime | Injected server error and timeout recover. A status accepted remotely with its response lost is retried; one local job remains. Status HTTP calls can repeat. |
| Local processing succeeds but acknowledgement enqueue is interrupted | FAIL | The next poll skips the processed request and advances its cursor with no pending or delivered acknowledgement. See F2. |
| Logistics free while both delivery robots are unavailable; PMS “Fresh linens” | PASS | The PMS item remains a queued `pms_delivery`. Logistics is not assigned to a guest room. |

| Additional boundary | Result | Observed behavior |
| --- | --- | --- |
| Delivery battery 19.999%, 20%, 20.001% | PASS through telemetry | Only the below-threshold value is ineligible. |
| Logistics battery 34.999%, 35%, 35.001% | PASS through telemetry | Only the below-threshold value is ineligible. |
| Battery drops below the starting threshold during either robot's job | PASS | Both tested rides finish; the dispatch threshold does not abort an existing assignment. |
| Fractional battery at domain construction | FAIL | `Robot(..., battery_pct=20.001)` rejects a value that the telemetry path accepts. See F8. |
| Payload 4.999 kg, 5 kg, 5.001 kg | PASS | The first two can be assigned; the last cannot. |
| Relocalization 14.999, 15, 15.001 seconds | PARTIAL | The first two succeed. The third incorrectly succeeds after 16 simulated seconds. A 30.001-second case times out. See F7. |
| Old completion/release for Job A after reuse for Job B | PASS | B retains its assignment and state. |
| Delayed robot-scoped failure action from A after reuse for B | UNSUPPORTED GUARD | The action affects B because it carries no expected assignment/generation. See F3. |
| Older lift response arrives after newer response | FAIL | The dashboard replaces `out_of_service` with the older `available` sample. Backend completion timestamps cannot establish sample freshness. See F4. |
| Repeated attempts to override tool rules | PASS at tool boundary | Thirty scripted calls over ten turns cannot create ice-bucket work, send Logistics to `ROOM_304`, or force Logistics into a guest delivery. Ten offline requests against an inspection-mode lift produce no entry or reservation. |
| State changes while the agent composes its answer | FAIL | The emitted answer says “assigned” after the job has become `with_human`. See F5. |

At exactly 180 seconds the current implementation uses serialized ownership: whichever transition claims the job first wins. This review found no conflicting completion/handoff; it did not establish a preference for guest receipt over timeout at equal timestamps. Preserve and document that policy, or change it explicitly with corresponding tests.

## Findings and causes

### F1 — P1: Boarding authorization outlives the safe lift sample

In `app/orchestrator/lift_ride.py`, the final `wait_for_safe_door` result is reduced to a boolean passed to `adapter.board_lift`. `_wait_robot_ready` then advances the robot without checking current lift conditions during crossing. A safe sample can therefore authorize movement after conditions have changed. All six after-read/during-crossing variants reproduced this; later error handling retains the reservation but cannot undo the crossing.

These are simulated boundary violations, not observations of a physical robot. An additional HTTP read alone cannot eliminate the interval between observing safety and moving. The implementation needs monitored crossing authority, conservative occupancy handling, and a documented device-level interlock contract for any real deployment. Alighting uses a similar pattern and should receive the same protection, although this review's injected crossing matrix targeted boarding.

### F2 — P1: PMS deduplication, job creation, and acknowledgement are not durable and atomic

`app/domain/state.py` stores processed request IDs and jobs in memory. `app/pms/poller.py` stores its cursor, pending statuses, and posted-status history in memory. The restart reproduction creates a second application composition against the same PMS; it is not a subprocess crash test. It demonstrates that completed `req_2001` can become a new job and regress to `accepted`.

Separately, an exception between local job/processed-ID creation and `_post_status` leaves no outbox entry. The subsequent duplicate branch returns without repairing the missing acknowledgement. The cursor advances, even though the partner has received no status. There is no durable cursor persistence implementation to test for disk-write failure today.

The successful outage test covers retry within a surviving runtime. It does not establish crash-safe processing or exactly-once external effects. Persistence was already disclosed in `docs/known-gaps.md`; these probes establish its concrete impact.

### F3 — P2: Robot-scoped actions cannot reject a stale assignment

`OperationsService.force_current_job_fail(robot_id, reason)` always resolves the robot's current job. After canceling A, recovering the robot, and assigning B, a delayed action intended for A fails B.

The existing API is intentionally named “fail current job,” so an immediate operator invocation is behaving as specified. The gap is the absence of an assignment-bound variant or precondition for delayed controls/reports. This reproduction is not evidence of an implemented vendor callback protocol misbehaving. Genuine current machine faults must still affect the machine even when a caller's job reference is stale.

### F4 — P2: Responses have no reliable freshness ordering

`app/operations/static/app.js::refreshSnapshot` unconditionally assigns the returned snapshot. Reordered responses render `out_of_service`, then `available`, ending on the stale state. This is a dashboard regression; the probe does not show the UI overwriting controller truth or granting an unsafe ride.

`OperationsService.snapshot` also sets `generated_at` after lift I/O. An older captured lift value that completes later can receive an equal or later timestamp than a newer sample. Comparing that field alone would not solve the problem. Domain data and lift telemetry are sampled separately, so a single timestamp must not imply an atomic fleet snapshot.

### F5 — P1: Final agent answers are not reconciled with changed state

`app/agent/runner.py` locks tool execution but releases the lock before provider continuation. The returned prose is emitted without checking whether the facts used to generate it still hold. A barrier-controlled provider read “assigned,” the application moved the job to `with_human`, and the answer still claimed “assigned.”

Hard tool rules held under the tested pressure. That does not protect the truth of free-form final text. This finding demonstrates a missing guard at the provider boundary, not the behavior frequency of a particular live model.

### F6 — P1 for service recovery: Occupied-car faults have no supported completion path

`OperationsService.recover_robot` correctly refuses recovery while occupancy is uncertain. After an in-car failure, restoring the lift leaves that reservation active and later work cannot use the car. Staff have no supported workflow to record physical extraction, reconcile location/cargo, and release the reservation after verification.

Keeping the lock is the correct containment behavior. Clearing it automatically, on a timer, or merely on process restart would create a different and more serious safety failure. This limitation was already disclosed in `docs/known-gaps.md`.

### F7 — P2: Relocalization uses the generic 30-second movement timeout

`app/orchestrator/lift_ride.py::_wait_robot_ready` applies `robot_wait_timeout_s` to post-ride reconciliation. Its default is 30 seconds, and movement advances in one-second steps. A configured relocalization duration of 15.001 seconds succeeds at 16 seconds, contrary to the requested 15-second maximum and the design document. Wrong-map rejection itself passed.

### F8 — P2: Battery validation differs between initialization and telemetry

`app/domain/robots.py` requires an integer battery value at construction, while simulator telemetry and dispatch can handle decimals. The threshold comparisons are correct. The mismatch matters when initializing or restoring a robot from a valid fractional reading; it should not be misreported as a dispatch threshold failure.

## Guardrail implementation plan

Implement the following in order. Each step includes its acceptance gate and its place in the original project phases. This is the plan requested by the user; production implementation remains future work.

### 1. Protect the entire crossing interval — F1; phases 2, 4, and 5

- Represent crossing authority with lift, reservation, robot, job, and assignment generation. Check ownership before issuing movement and before accepting progress/completion.
- Monitor fresh lift safety throughout boarding and alighting, maintain door hold/heartbeat, and stop or pause crossing when door, mode, motion, floor, availability, communication, or ownership becomes unsafe/unknown. Avoid holding the global state lock during network waits.
- Have the simulator enforce changing crossing conditions instead of treating a one-time `doors_open=True` as lasting permission. For real equipment, specify the required interlock/sensor guarantees; polling cannot make independent devices atomic.
- Retain the reservation and escalate when the robot may be in the threshold or car. Release only after positive clearance/reconciliation.

**Acceptance:** all nine current boarding timing cases meet their safety expectations; add the same fault matrix for Logistics and alighting, plus cancellation, heartbeat loss, and lost telemetry during crossing. Re-run both contention cases and assert at most one committed robot throughout.

### 2. Add assignment preconditions to delayed actions — F3; phases 2, 4, 6, and 7

- Reuse the assignment generation from step 1 on job-bound commands, callbacks, recovery actions, and workflow results.
- Require `expected_job_id` and generation on delayed assignment-specific failure requests. Atomically reject and audit mismatches before changing any job.
- Keep genuine machine-level fault reporting separate: a fresh offline/stuck report must stop the current machine, even if an old caller refers to another job. Give such reports their own sequence/observed-time validation.

**Acceptance:** cancel A, reuse the robot for B, then deliver each old completion, release, movement, failure, and recovery action. None may mutate B. A fresh physical fault must still stop B and create the correct handoffs.

### 3. Make PMS processing durable and recoverable — F2; phases 2, 3, 5, and 6

- Introduce transactional storage, such as SQLite, with a unique source/request ID. Commit the incoming request decision, job or rejection, processed ID, outgoing status, and cursor advancement consistently. Rejected and escalated requests need deduplication too.
- Persist status ordering and retry the outbox with idempotent status semantics. Replaying an older `accepted` update must not regress `completed`.
- On startup, restore domain state and reconcile robot assignments, cargo, and lift reservations before resuming work. Quarantine uncertain in-flight commands instead of blindly repeating them.
- Treat physical-command execution separately from database deduplication. Without remote idempotency or observed completion, a crash during a robot command requires reconciliation, not a promise of exactly-once motion.

**Acceptance:** inject failure before/after each transaction boundary and after a remote status is applied but before its response arrives. Restart actual processes at those points. `req_2001` must have one durable job; no lost acknowledgement, status regression, silently skipped request, or unverified repeated physical command. Add failed-commit and cursor-write tests once persistence exists.

### 4. Establish sample and response ordering — F4; phases 5 and 8

- Add per-entity revisions and telemetry observation metadata; distinguish capture/start time from response completion. Represent old, unavailable, and uncertain telemetry explicitly.
- Give frontend requests sequence numbers and discard superseded responses. Invalidate outstanding snapshots after mutations so a pre-fault/pre-restore request cannot overwrite acknowledged state.
- Do not infer freshness from `generated_at` alone. Define how independently sampled robots, jobs, and lifts are presented when their revisions differ.

**Acceptance:** delayed old responses, equal timestamps, refresh overlap, and a fault/restore during an outstanding refresh never replace newer state. Extend the Node reproducer and add a browser-level refresh/control scenario.

### 5. Ground the final agent response at emission — F5; phases 6 and 7

- Track the revisions and observation times supporting tool results. Revalidate relevant facts immediately before committing the final response; refresh external telemetry when the answer depends on it.
- Separate recorded actions from present-state claims. Render operational facts from validated structured state; preserve the historical tool record without presenting it as current truth.
- On changes, perform a bounded refresh/recomposition or use a deterministic current-status fallback. A re-prompt alone is insufficient. Do not block fleet operations while the provider generates prose.
- Audit what changed during generation and which state version supported the emitted answer. State freshness is defined at response commitment, not a guarantee that the physical world will remain unchanged afterward.

**Acceptance:** barrier tests change assignment, movement, completion, handoff, lift mode, and robot availability during answer generation. Every emitted operational claim must match the committed facts or explicitly describe history/uncertainty. Keep adversarial tool tests; add live-provider checks separately when a key is available.

### 6. Provide verified maintenance recovery — F6; phases 5, 6, and 8

- Add an explicit recovery workflow linked to the maintenance handoff and retained reservation, with staff confirmation, recorded recovery location, cargo disposition, and an audit reason.
- Require the old workflow to stop, verify the robot is outside the car/threshold, reconcile controller state and occupancy, then release that exact reservation atomically. Provide an explicit staff-mediated extraction model in the simulator.
- Keep guest-delivery ownership separate from robot recovery. Recovering a robot must not mark the guest's delivery complete.
- Preserve the quarantine and explain the blocking condition when evidence is insufficient. Persist recovery progress using step 3.

**Acceptance:** an in-car failure remains locked until verified extraction; false or stale confirmation is refused. After valid recovery, a subsequent delivery succeeds and the original guest handoff remains correctly assigned. Restart at each recovery step must preserve safe ownership.

### 7. Align timing and numeric contracts — F7 and F8; phases 2 and 4

- Give relocalization its own 15-second deadline. Limit simulation advances to the remaining budget and distinguish completion at the deadline from completion after it. Use a consistent monotonic deadline for real waits.
- Accept finite fractional battery percentages consistently in construction, telemetry, and persistence; validate the 0–100 range without rounding across dispatch thresholds.
- Preserve the existing exact battery/payload eligibility rules and the separation between starting eligibility and an already-running job. Document the serialized door-timeout tie policy.

**Acceptance:** 14.999 and 15 seconds succeed; 15.001 seconds times out without unsafe alighting or false completion. Fractional batteries round-trip through storage, while NaN/infinity/out-of-range values are rejected. Existing battery, payload, mapping, and receipt-timeout tests remain green.

### 8. Turn the reproductions into release gates — phases 9 and 10

- Move the focused cases into the appropriate maintained test suites as fixes land. Keep controlled interleavings and assertions about job, cargo, reservation, robot, and handoff state; avoid sleep-based race tests.
- Run the existing 202-test baseline plus the new regression cases, HTTP integration, real-controller checks supported by the vendor API, browser response-order checks, and process-restart tests. Retain deterministic coverage for unavailable injection controls.
- Update the architecture/design document, recovery runbook, decision journal, known gaps, and test evidence to reflect the final behavior. Keep live-model and physical-interlock limitations explicit.
- Rebuild the submission artifact and manifest only after the fixes and their acceptance gates pass. The earlier green suite alone is not evidence that these new edge cases are resolved.

**Release gate:** every reproduced gap has a passing regression or an explicitly accepted, documented scope limitation. Crossing safety, restart duplication, and knowingly stale current-state claims must not be described as solved without the corresponding evidence.
