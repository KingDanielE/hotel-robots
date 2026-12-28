# Automatic execution and operating modes

The operations app provides independent clock and post-completion policies. A fresh CLI runtime runs in real time with `next_task`; saved settings are restored unless startup flags explicitly override them. Unit-test runtimes retain manual simulation defaults unless real time is requested.

## Clock

- **Real time:** one runtime-owned scheduler checks work every 250 ms, promotes eligible queued jobs, starts each assignment once, advances operational deadlines using monotonic elapsed time, and handles guest-door timeouts. Movement workflows own their robots' ticks and pace them in real seconds. The scheduler only ticks robots without a running workflow.
- **Simulation:** manual time steps advance operational time and the PMS demo clock, promote work, and start assignments. Robot movement inside a workflow is accelerated. The separate black-box lift controller remains real time in both modes.
- A separate worker polls the PMS in real time without changing its seeded test clock. Manual operational time jumps are rejected in real-time mode. Clock switching is rejected while a robot workflow thread is active; loading waits count as active work.

Delivery dock charging has one owner: the operations clock. Real-time scheduler observations accrue monotonic time only for a continuous eligible charging session; the first observation of a new session establishes a baseline without crediting the preceding interval. Simulation steps credit their explicit duration before queue promotion, so a large step can pass 20% before dispatch at the end of that step. Workflow movement ticks and status reads never charge. Partial earned duration survives mode switches and restarts, while process-local real-time baselines are rebuilt; stopped-app time earns no charge.

## After completion

Staff still confirm guest receipt or cart unloading. `next_task` releases an eligible robot and promotes queued work, urgent first; with no work, it waits at its current location. `return_to_dock` creates an empty internal return job under the same state lock as completion, keeping the robot unavailable until verified dock arrival. Eligible queued work is promoted after docking. The return uses the existing lift reservations, map handling, crossing guards, and assignment generations.

The completed task stays Done throughout the return. Return faults require maintenance and do not reopen guest delivery. Low battery prevents a new service job but does not prevent an already-empty robot from making its dock return. Faulted robots, uncertain occupancy, retained reservations, and unresolved maintenance handoffs are never released just to clear the queue.

Internal returns are persisted as `return_to_dock` jobs with `parent_job_id`. Restart quarantines an interrupted return for maintenance, leaving the original delivery completed. Other interrupted work retains the existing restart/human-handoff policy. A return is marked complete from robot arrival, never from a staff receipt button.

## Visibility and lifecycle

`POST /operations/v1/execution` accepts `time_mode` (`realtime` or `simulation`) and `completion_mode` (`next_task` or `return_to_dock`). It validates, persists, and audits the change. Snapshots include execution settings, scheduler errors, a process instance ID, and workflow phase/update time. Dashboard job rows show the phase and staff action, and expose long waits. The single-car queue has a ten-minute bound; control acquisition retains its existing safety limits.

Snapshot polling continues during chat, permits one in-flight read, times out after eight seconds, refreshes after a mutation, and marks delayed observations. Process instance IDs allow a browser to accept a lower snapshot sequence after a restart. Opening another browser is not required for execution.

On shutdown the runtime signals its scheduler, PMS worker, and workflows, then joins them before releasing the database lease when all workers have stopped. Persistence restoration/reconciliation precedes scheduler startup.

## Verification

`tests/test_execution_modes.py` covers automatic chat/PMS starts, queued follow-on jobs, dock-before-reassignment, return failure, manual versus real-time clocks, guest timeouts, battery eligibility, duplicate wakeups, logistics acknowledgments, paced movement, and restart quarantine. HTTP tests cover mode settings and validation. `tools/review_snapshot_order.cjs` checks live polling during chat, coalescing of slow polls, mutation invalidation, failed-read recovery, and process restart.
