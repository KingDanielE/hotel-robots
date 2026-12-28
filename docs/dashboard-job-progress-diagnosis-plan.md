# Dashboard job progress: diagnosis and fix plan

Implementation update: automatic execution, clock modes, completion policies, workflow progress, and reliable polling are now implemented. See `realtime-execution.md`. The diagnosis below preserves the observations from before the fix.

Diagnosed 25 September 2026. This investigation used read-only requests against the running app, source inspection, and isolated reproductions with in-memory robots and fake lifts. No live job was advanced, completed, recovered, or changed. Application code has not been changed for this investigation.

## Confirmed live cause

The two outstanding jobs are waiting to start execution. They are not currently travelling slowly or waiting inside a lift.

Two reads of `http://127.0.0.1:8450/operations/v1/snapshot` at 13:13:55 and 13:14:27 UTC returned in approximately 47 ms and 62 ms. Snapshot timestamps advanced, but the simulation clock remained at **0 seconds** and `workflows` remained empty.

| Job | Live state at observation | Time since last job update | Execution workflow |
| --- | --- | --- | --- |
| `job_1873ed10a571`: towels to room 304 | Assigned to Delivery 2 | About 37 minutes | None |
| `job_d5135343371d`: linen to service room, level 4 | Assigned to Logistics 1 | About 31 minutes | None |

Both assigned robots reported idle simulator states. Both lifts were reachable and available, with no active lift reservation. Delivery 1 separately reported a stuck/offline fault; that affects fleet capacity but does not explain why the other two assigned robots have no workflows.

The code explains these observations:

- `app/operations/service.py:429`: `_start_assigned_workflows()` is called only inside `_advance_time()`.
- `app/operations/service.py:473`: this is the method that actually creates the job execution threads.
- `app/operations/http_server.py:99`: agent chat creates/assigns work and returns its response without starting a workflow.
- `app/operations/http_server.py:166`: execution is triggered through the manual time-advance endpoint.
- The runtime/server has no independent execution scheduler.

The README describes manual time advancement, so this is an existing simulation design limitation that does not match the expected staff workflow. Waiting longer or refreshing the dashboard alone cannot start these jobs.

## Reproduction evidence

In a fresh, isolated runtime with deterministic fake lifts and PMS polling disabled for the probe:

1. Create a towel delivery to room 104: state `assigned`, workflow count 0.
2. Read the dashboard snapshot five times: state still `assigned`, workflow count still 0.
3. Advance simulation time by one second: a workflow starts and the job reaches `at_door`, phase `awaiting_guest`.

This reproduced the missing execution trigger without using the user's robots, database, or lift services.

## Other confirmed weaknesses

### Refresh pauses during chat and controls

`app/operations/static/app.js:72` returns early from quiet refreshes whenever `state.busy` is true. Chat and control actions set that shared flag until they finish. Dashboard status therefore stops refreshing during a slow model request or control operation. The model transport has a 30-second request timeout and can perform several rounds.

An isolated execution of the actual refresh function with `busy=true` confirmed zero snapshot requests and zero renders. This is a separate problem, not the explanation for the two jobs observed above.

### Overlapping slow polls can prevent all updates

The page starts a poll every 1.8 seconds. Each new poll increments `snapshotRequest`; any earlier response is discarded if a later request has started. If every response takes longer than the poll interval, valid responses can be discarded continually.

A deterministic JavaScript probe issued five overlapping polls. Four completed responses produced zero renders; one render occurred only after new polling stopped and the final response completed. The live API was fast during this investigation, so this is a reproduced failure mode rather than the observed live bottleneck.

### The job table hides execution progress

`renderJobs()` displays `job.state` and `job.updated_at`, but does not display the workflow phase or its update time. A job can remain `assigned` while travelling or waiting, making genuine progress invisible in the table. `_move_job()` also sets `waiting_for_lift` before acquiring the lift lock and does not publish the individual ride stages through that workflow record.

### Some waits are intentional, but not explained clearly

- Elevator 1 is shared through `_ride_lock`; robot rides are serialized. The lock wait has no overall deadline or visible queue position.
- Robot-mode acquisition allows up to 180 real seconds while passenger traffic continues. Manual simulation time does not accelerate that controller.
- Guest deliveries require **Guest received** before completion. Logistics jobs require **Cart loaded** and **Cart unloaded** at their respective stages.
- The three-minute guest timeout, queue promotion in the time-step path, and PMS polling currently depend on manual simulation advancement. Some other actions also promote queued jobs, but the resulting assignments still need an execution trigger.

These can explain later delays after execution begins; they do not explain the current absence of workflows.

## Recommended implementation sequence

### 1. Start eligible jobs automatically — highest priority

Add one lifecycle-managed execution scheduler to the shared operations runtime. Wake it after job assignment, queue promotion, completion, and recovery, with a short periodic scan as a fallback. Its sole job is to start eligible work exactly once; it must not execute lift travel while holding the aggregate state lock.

Extract the execution-start operation from manual time advancement so chat, PMS, and dashboard actions all use the same path. Keep the existing workflow deduplication and eligibility checks, lift exclusivity, cancellation, durable process lease, and restart reconciliation. If orchestration is unavailable, expose a blocked reason instead of silently leaving work assigned forever.

Start the scheduler only after persistence restoration/reconciliation finishes, and stop/join it before closing the runtime/database. Do not automatically restart quarantined work or clear retained cargo/occupancy as part of scheduling.

Acceptance: a newly assigned eligible job starts within one second under normal local conditions, without a time-step click or an open browser. A queued job starts automatically once a robot is safely released. Concurrent wakeups never duplicate a workflow.

### 2. Separate execution from simulation-clock controls

Introduce an explicit clock abstraction and visible operating mode. Recommend automatic operation for the staff app, with a manual simulation mode retained for deterministic tests and demonstrations. In automatic mode, advance operational deadlines from monotonic elapsed time; in manual mode, clearly show that time is paused until advanced.

Keep the seeded PMS demo feed's clock under explicit demo controls so enabling automatic job execution does not unexpectedly inject every timed sample request. Schedule PMS polling/retries separately from starting robot workflows.

Avoid simply calling `advance_time(1)` in a background loop: the existing method also advances the PMS feed and ticks all robots, while movement workflows already tick their own robots. Define one owner for each robot's movement updates to avoid double advancement. Preserve the three-minute guest wait and restart reconciliation semantics.

Acceptance: operational timeouts work without button clicks in automatic mode; manual tests remain deterministic; no double robot ticking or unintended seeded PMS requests occur.

### 3. Keep dashboard refresh independent and reliable

Replace the fixed overlapping interval with one in-flight poll and schedule the next poll after completion. Coalesce manual refresh requests and refresh immediately on return to the visible tab. Add a bounded fetch timeout and an explicit stale/disconnected indicator based on the age of the last successful snapshot.

Separate chat/control busy flags from snapshot polling. Keep controls protected against duplicate submissions while allowing read-only status updates. Preserve protection against old responses overwriting newer state, including responses started before a mutation; use a mutation generation plus snapshot sequence rather than invalidating each normal poll merely because another was issued.

Acceptance: status keeps refreshing during a slow chat request; responses slower than 1.8 seconds still render; a disconnected request cannot block all future refreshes; old snapshots cannot roll back newer status.

### 4. Show what each job is doing and why it is waiting

Display the verified job state alongside a readable execution phase, such as **Waiting to start**, **Waiting for Elevator 1**, **Travelling**, **Waiting for staff to load**, **At guest door**, or **Waiting for unload**. Show phase age and the relevant next staff action.

Publish live ride-stage callbacks from the orchestrator into the workflow under the shared lock. Track the lift queue separately from robot-mode acquisition, and show the wait reason, elapsed time, and last progress observation. Use configurable delayed/stalled thresholds and a bounded queue-wait policy; do not label all long waits as failures or invent arrival estimates. A timeout after potential lift occupancy must retain existing recovery/reservation safeguards.

Use job state, workflow state, and robot ownership together when enabling acknowledgment buttons. A movement workflow marked completed is not proof that the delivery job is complete.

Acceptance: staff can distinguish an unstarted job, a job making progress, a controller delay, a fault, and a job waiting for their acknowledgment without opening raw records.

### 5. Regression checks and rollout

Add tests for automatic starts through chat and PMS, promotion after completion, concurrent scheduler wakeups, unavailable orchestration, clock modes, shutdown/restart quarantine, and guest timeouts. Extend the JavaScript regression probe for long-running chat, continuous slow snapshots, hung requests, and mutation-order protection. Check visible workflow phases and action buttons in the browser.

Run the existing unit/HTTP/concurrency/guardrail suite, then a controlled simulated flow from assignment to arrival and staff acknowledgment. Measure assignment-to-start, phase duration, snapshot latency, and snapshot age.

Before restarting the currently running app, account for its outstanding assignments and maintenance handoff: the existing restart policy intentionally quarantines interrupted work. Resolve or reconcile those records through the normal staff workflow. Do not reset the database or mark jobs complete to clear the screen.

## Scope of this investigation

Confirmed the execution gate against the live API and isolated backend reproduction. Reproduced both refresh weaknesses against the actual JavaScript refresh function. Inspected progress rendering and controller waits in source. No live execution or hardware timing experiment was run; current browser rendering was not independently observed. The proposed fixes have not yet been implemented.
