# Delivery robot dock charging: implementation plan

Prepared 4 October 2026 from the current Hotel Robots repository. This is an implementation handoff for a coding AI, not an implemented change. Application source, tests, persistence, UI, and relevant documents were inspected. No operational state was changed and no test results are claimed for the proposed behaviour.

## 1. Scope and required outcome

Add automatic recharging for **Delivery 1 and Delivery 2 only**, while safely parked, empty, and unassigned at the ground-floor `DOCK`. Ground means robot level **1**, lift floor **0**. Recharging must use the application's operational clock, appear as **Charging**, and make a delivery robot eligible for queued work at the existing **20%** start threshold.

Do not add automatic low-battery journeys back to dock, new charging jobs, charging stations, charger-capacity limits, a new battery-failure policy, or changes to elevator routing. Preserve `next_task` and `return_to_dock` completion policies. An idle low-battery robot away from DOCK will still require the existing means of returning it; this change only charges robots already there.

Logistics must retain its current battery drain, state semantics, 35% threshold, loading/unloading requirements, and dock-return behaviour. Shared-file changes must be explicitly guarded by delivery kind/type.

## 2. Findings from current code

| File / function | Observed behaviour | Implementation consequence |
| --- | --- | --- |
| `app/robots/delivery.py: __init__` | Starts at physical level 1, map 1, nearest waypoint DOCK, state IDLE. Battery accepts finite fractions through `validate_battery`, despite some `int` annotations. | Keep fractional external values; do not silently coerce them to integers. |
| `DeliveryRobotSimulator.tick` | Advances movement and relocalisation only. | There is no existing charge increment to reuse. |
| `_complete_move` | Subtracts one percentage point per completed move, clears target, then sets IDLE. | Preserve this drain model. Arrival alone does not prove the robot is released from work. |
| `goto` / `nearest_waypoint` | Departure leaves `nearest_waypoint == 'DOCK'` until arrival at the next point. | DOCK waypoint alone is insufficient evidence for charging. |
| `set_available` | Clears fault/state but does not clear movement target/timers. | A previously interrupted command may leave stale intent; charging must not ignore it. |
| `app/robots/models.py`, `app/domain/constants.py` | Both runtime and domain enums already have CHARGING. | Reuse these values; no new enum/migration is needed. |
| `app/domain/robots.py: available_for_new_job` | Only AVAILABLE and no job qualifies. `can_start` then applies battery/type checks; RETURN_TO_DOCK bypasses the battery threshold. | A charger would otherwise remain ineligible even above 20%. |
| `app/operations/execution.py: _execution_step` | A 250ms scheduler measures monotonic elapsed time; calls `_tick_idle_robots`, promotes queues, then starts work. | This is the real-time owner of charging, not the browser. |
| `_tick_idle_robots` / `_tick_workflow_robot` | Idle and workflow movement ticks have distinct owners; unfinished recoveries are excluded from idle ticks. | Do not put unguarded charging into a method called by both paths. |
| `app/operations/service.py: _advance_time` | Manual simulation time ticks idle robots, advances operational/PMS clocks, then promotes work and starts workflows. | Charge for the requested simulation interval, once, before queue promotion. |
| `_sync_robot_from_simulator` | Copies battery, location, ownership, cargo, and maps CHARGING to domain CHARGING already. | Keep simulator battery authoritative and copy it under the state lock. |
| `DispatchEngine.release_robot` / `_sync_assignment` | Release can set domain AVAILABLE; assignment sets simulator job/cargo but currently need not change IDLE. | Add explicit charging-stop handling during assignment and reconcile after release. |
| `app/operations/runtime.py: create_runtime` | Restores/checkpoints state and quarantines interrupted jobs/recoveries before starting execution. | Re-evaluate charging after quarantine, never before it. |
| `app/persistence.py: capture` / `restore` | Serialises simulator instance fields generically, domain dataclasses, and operational clock. Restores simulator fields via `vars(...).update`. | A new accumulator is persisted automatically, but needs validation/defaults; do not put process clock anchors in the simulator. |
| UI `getRobotPresentation` | Low battery wins over fallback state labels. Fleet available count is based on label equality. | Add an explicit Charging branch and independent eligibility/count logic. |
| Fault controls | Low battery sets 10%; the UI has no arbitrary battery-percentage input. | Keep the existing control as a one-time injection; do not introduce another form. |

Relevant documented contracts: `docs/phase-4-robot-simulators.md` says low battery must not abandon running work; `docs/design-document.md` and guardrail tests preserve fractional values and exact 20%/35% boundaries; `docs/realtime-execution.md` separates movement and operational clocks. None specifies a delivery recharge rate or a charging eligibility policy. Earlier planning documents are not evidence that a charging feature exists. The current dashboard and batch/elevator code have advanced since the September plans; edit the current helpers, not the old All jobs implementation.

## 3. Decisions left open by existing code: recommended defaults

| Open question | Adopt this default |
| --- | --- |
| Recharge rate | **One battery percentage point per 60 eligible operational seconds.** This is a simulator policy, not a hardware specification. |
| Precision / display cadence | Accumulate charging duration in integer microseconds; apply whole percentage-point increments at each 60-second boundary. Battery may still have an existing fractional component from a manual setting. This avoids floating-point drift at 20%. |
| Dispatch threshold / charge target | Dispatch may interrupt charging at **20% or higher** when suitable work exists. With no work, charge to **100%**. No extra hysteresis or minimum dwell time. |
| Loaded or assigned at DOCK | Do not charge. Keep the job/recovery and its visible status. This includes empty internal returns until their assignment is released. |
| Faults / manual Busy | Do not charge. Low battery alone is not a fault; Busy/HOLDING is a hold that must be respected. |
| Merely passing DOCK | No charge while a movement/relocalisation target, command, execution owner, or active workflow exists, even if the last waypoint is DOCK. |
| Partial charge duration on pause/departure | Preserve already-earned sub-point duration through a pause, departure, and restart. It represents charging time already accumulated, not time to be replayed. Reset it on explicit `set_battery`/low-battery injection and at 100%. |
| Process stopped / restart | No offline charging. Preserve battery and partial duration; initialise new process-local timing baselines without awarding downtime. |
| Simulation pause | No battery gain from wall time while in simulation mode. “Charging” means the dock is connected; label that progress requires simulation time steps. |
| Large simulation step crossing 20% | Charge for the explicit step, then dispatch at the existing end-of-step scheduling boundary. Do not implement sub-step job execution. A 600s step from 19% can end at 29% before assignment; ten 60s steps may assign at 20% after the first step. |
| Real-time transition precision | When first observed eligible, begin a new interval at that observation; never credit the preceding tick. A newly released robot may wait up to one scheduler cycle to start charging. Prefer this small conservative delay to inventing pre-arrival charging time. |
| Normal running-process clock delay | Accrue observed monotonic elapsed time only for a continuous eligible charging session. Do not use calendar time or impose an unrelated recharge cap. Restart creates a new session baseline. |

These choices are intended to keep implementation small and testable. Document the one-minute display increment so staff do not expect a battery change on every refresh.

## 4. Exact charging eligibility and state transitions

### 4.1 Local simulator predicate

Add `DeliveryRobotSimulator.can_charge_at_dock()` as a pure predicate. It returns true only when all of the following hold:

- Physical level and active map both equal `GROUND_ROBOT_LEVEL` (1).
- `nearest_waypoint == 'DOCK'`.
- State is IDLE or CHARGING.
- No current job and `laden is False`.
- No fault reason, no `paused` motion, no inside-lift or uncertain-crossing evidence, and no occupied-lift identity.
- No `_target_waypoint`, positive movement remainder, pending map, or positive relocalisation remainder.
- Battery is below 100, with finite valid battery data.

Do not clear a fault, job, cargo, target, or occupancy flag merely to make this predicate true. A stale selected-lift preference without any actual reservation/command/occupancy is not itself physical lift occupancy; clear stale preferences through normal release logic if appropriate.

### 4.2 Operations permission predicate

Add `_delivery_charging_allowed(robot_id)` in `ExecutionController`, evaluated under the shared state lock. In addition to the local predicate, require:

- Actual simulator is `DeliveryRobotSimulator` and domain kind is DELIVERY.
- Domain current job is null, domain cargo is empty, domain state is AVAILABLE or CHARGING, and domain location/map agree with simulator.
- No live workflow thread for that robot; no execution claim, command permit, active lift reservation, or valid active lift wait.
- No incomplete cancellation recovery, including `awaiting_cargo`, `manual_required`, or `restart_quarantined`.
- No unresolved robot-associated maintenance recovery handoff. Lift-only infrastructure handoffs must not inhibit an unrelated healthy robot at dock.
- Runtime is open and persistence is not in failed/quarantined state.

Use both layers: the simulator protects local truth, and operations knows about reservations/recovery/ownership that the simulator cannot see. Missing agreement means no charging; never overwrite an ownership discrepancy to “repair” it for this feature.

### 4.3 Transition table

| Before / event | State and charging result |
| --- | --- |
| Eligible IDLE at DOCK, battery <100 | Reconcile to runtime CHARGING and domain CHARGING; start accounting baseline. No instantaneous battery increase. |
| Eligible CHARGING, 60s earned | Add 1 percentage point, cap at 100, retain sub-point remainder. |
| Reaches 20 with work waiting | Under the same state lock, synchronize battery, then dispatcher may assign exactly one job. Assignment stops charging before work can start. |
| Reaches 20 with no work | Stay CHARGING; eligible for future work. |
| Reaches 100 | Clear partial duration, runtime IDLE/domain AVAILABLE, no “Charging” label. |
| Assignment at DOCK | Runtime leaves CHARGING, keeps new job/cargo; domain BUSY. No charging while awaiting workflow start. Do not use HOLDING if that would make `goto` reject normal assigned movement. Runtime IDLE with a current job is compatible with current code. |
| Valid departure/map command | Stop charging immediately before committing the accepted command; transition to MOVING/RELOCALIZING. Invalid commands must not stop a valid charging session. |
| Fault, manual Busy, recovery hold | Stop charging; preserve the fault/hold state, battery, and partial duration. |
| Ordinary job arrival at DOCK with assignment/cargo still held | No charging and no recovery clearance. |
| Verified empty return completes and releases ownership | Reconcile after workflow/claim finishes; start charging on next eligible scheduler observation or next simulation time step. |
| Staff physical recovery at DOCK | Only after cargo, assignment, handoff, command, and occupancy reconciliation completes may charging start. Preserve all existing confirmation requirements. |
| Fault cleared but old pending movement remains | Do not charge; clear abandoned command intent only through verified recovery/command cleanup, not the charging predicate. |

## 5. Simulator implementation

Change `app/robots/delivery.py` only for the new charging mechanics:

1. Add a constant `DELIVERY_CHARGE_INTERVAL_US = 60_000_000` in `app/domain/constants.py`, with a simulator-policy comment. Do not change start thresholds.
2. Add `_dock_charge_elapsed_us = 0` and a serializable nonnegative `_charge_session_revision = 0` to the delivery simulator. Session revision changes whenever charging starts or stops; it prevents elapsed time from spanning an intervening assignment/fault/departure.
3. Add `reconcile_dock_charging(allowed: bool)`. It can transition IDLE to CHARGING only if `allowed` and the local predicate both hold; it changes CHARGING to IDLE when permission is withdrawn or full. It must never replace MOVING, HOLDING, or a fault state with IDLE. It performs no time advancement.
4. Add `advance_dock_charge(elapsed_us: int)`. Validate nonnegative integer input, rejecting booleans. Require CHARGING and the local predicate, otherwise add nothing. Compute `whole_points, remainder = divmod(old_remainder + elapsed_us, DELIVERY_CHARGE_INTERVAL_US)`; apply `min(100, battery_pct + whole_points)`. Keep the existing fractional component. At full charge reset remainder and leave CHARGING.
5. Add a small internal stop helper that increments session revision exactly when leaving CHARGING. Call it in accepted `goto`, accepted `switch_map`, `assign_job`, `set_busy`, `set_available`, fault setters, and any other delivery method that overwrites CHARGING. Perform validation first. `switch_map` may treat CHARGING as stationary IDLE for accepting a legal map command, then stop charging before relocalising.
6. `set_battery` remains a validated exact override, including fractional values; reset partial charge duration and invalidate the current charge-session revision even if the state remains CHARGING. It never clears fault/assignment/cargo. Reconcile permission through operations before publishing the control result. `set_low_battery` remains `set_battery(10)`.
7. Keep `tick(seconds)` a movement/relocalisation method. **Do not call `advance_dock_charge` from it.** Keep `RobotService.tick` unchanged. Charging has one operations clock owner; tests of charging call the dedicated method with an explicit permit/state setup.
8. Keep `status()` and `robot_status()` read-only. They report CHARGING and the same battery value; no reads advance charge. CHARGING does not set simulator `busy=True`, but assignment/readiness remains governed by domain eligibility.

The partial-duration representation is deliberate: from 19%, 59 eligible seconds gives 19%; one more gives exactly 20%. From a manual 19.999%, one earned point gives 20.999%, not a rounded 20. Preserve all finite-fraction boundary tests.

## 6. Clock integration: exactly one charging owner

### 6.1 New helpers in `app/operations/execution.py`

Add `_reconcile_delivery_charging(robot_id)` and `_advance_delivery_charging(...)`. Both run under `self.lock`. The reconcile helper checks both predicates, changes only charging state, then uses `_sync_robot_from_simulator` to copy battery/state after agreement is established.

Keep real-time accounting in an **operations-owned, process-local** dictionary keyed by robot ID: last accounted monotonic microsecond and last observed charging-session revision. Initialise/reset it in `_init_execution`, startup, and clock-mode changes. Do not put these marks in the simulator's `vars()` or the checkpoint.

Provide a small injectable monotonic clock method, e.g. `_charging_now_us()`, implemented with `time.monotonic_ns() // 1000`. Tests replace it with an integer fake clock. This avoids requiring real one-minute sleeps. Existing `_clock_mark` for operational deadlines can remain; the per-robot marks only split charging eligibility intervals and never independently tick movement.

### 6.2 Real time

Within `_execution_step`, keep `_advance_lock` followed by `self.lock`. Before promotion:

1. Capture charging time while holding the state lock, so a release/assignment cannot interleave with the sampled interval.
2. Reconcile each delivery robot's charging permission.
3. If currently CHARGING and the process-local record has the same session revision, advance by `max(0, now_us - last_us)` exactly once. Otherwise establish the new baseline at `now_us` with **zero** elapsed credit.
4. Update/remove the process-local baseline. Synchronize changed battery/state before calling `promote_queued_jobs`.
5. Preserve existing movement ticking, operational-time increment, guest deadlines, and workflow-start ordering. Charging can be inserted immediately before `_tick_idle_robots`; that method still performs no battery gain and must not downgrade CHARGING.

At runtime/startup, reconcile eligible docked robots and establish baselines so the first normal scheduler interval counts. For newly released/recovered robots encountered later, the first eligible observation starts the interval; do not apply the full previous scheduler delta to a just-arrived robot.

When an assignment/fault/manual battery edit ends or resets charging between scheduler calls, the simulator's revision changes. Even if it becomes eligible again before the next pulse, the old interval cannot be reused. Do not compensate for the small unaccounted tail between the last pulse and that event in this first implementation; this is conservative and bounded by scheduler observation latency. Document this sampling rule and test it explicitly.

Repeated steps at the same fake timestamp add zero. Two concurrent pumps are serialized and cannot consume the same interval. Dashboard snapshots, agent status reads, PMS polling, and movement workflow ticks do not change charge.

### 6.3 Simulation time

In `OperationsService._advance_time`, under the existing state lock and **before** `_tick_idle_robots(seconds)`, reconcile charge eligibility at the start of the requested interval, convert the positive validated seconds to integer microseconds once, and call `_advance_delivery_charging` for each eligible delivery robot with that interval. Use explicit deterministic nearest-microsecond conversion; reject/non-advance invalid input through the existing API validation.

Do not charge a robot that only reaches DOCK while `_tick_idle_robots` or an accelerated workflow processes that same step. It can begin on a subsequent step after ownership/command cleanup. Do not use any “leftover” movement tick time as charging time.

The existing `_execution_step` early return in simulation mode must also bypass charging. A simulation step is the sole source of charge duration in that mode. Workflow movement ticks remain accelerated but contribute **zero** charge time. Preserve seeded PMS clock behaviour.

### 6.4 Mode switch and restart

On `configure_execution` mode change, retain battery and accumulated eligible microseconds but reset real-time baselines to the new clock epoch. Do not convert elapsed wall time from simulation mode into charge. Keep the existing active-workflow mode-switch prohibition. No need to prohibit switching solely because a robot is charging.

At restart, load battery/remainder first, run existing restart quarantine, synchronize/reconcile eligible robots, then initialise timing marks. Never derive charging time from `generated_at`, SQLite time, saved operational time, or elapsed time since last shutdown. A saved charger at 19% with 30s credit restarts at 19% with 30s credit, regardless of downtime, and needs another 30 eligible seconds to reach 20%.

## 7. Dispatch eligibility and consistent ownership

### 7.1 `app/domain/robots.py`

Preserve the existing AVAILABLE path. Extend `available_for_new_job` with a **delivery-only CHARGING path** requiring no assignment, no cargo, level/map 1, and DOCK location. Keep battery checking in `can_start`, so `19.999 < 20` still fails and exactly 20 succeeds. Do not add an epsilon to the threshold. Do not make Logistics CHARGING eligible.

`available_for_new_job` is a structural predicate, not a sufficient reason for an “Available” UI label. `can_start(CHAT_DELIVERY)` is the complete type/battery check. Domain CHARGING must only be produced by the verified charging reconciliation, not as a way around unresolved recovery.

### 7.2 Assignment and release

- `SystemState.assign_robot` already rechecks `can_start` and sets BUSY under its lock. Keep that atomic check.
- `DispatchEngine._sync_assignment` / `RobotService.assign_job` must cause the delivery simulator to leave CHARGING before setting the new assignment/cargo, all within the same aggregate lock. Preserve current movement compatibility: assigned-but-stationary runtime IDLE maps to domain BUSY.
- Once a charging tick raises battery to at least 20%, call the existing queue promotion in the same locked operation after synchronization. No separate timer or one-off charging thread. Existing urgent/FIFO/type ordering selects the next job.
- A battery drop below 20% during a running job does not cancel, recover, stop, or requeue it. The 20% rule applies to new service work. Keep empty RETURN_TO_DOCK's existing battery exemption.
- `DispatchEngine.release_robot` can temporarily set AVAILABLE as today. After actual execution/command ownership ends, reconcile charging before publishing final settled idle state, or at the next scheduler cycle. Never allow charging during the tail of the returning workflow.
- Check the `RETURN_TO_DOCK` branch and `finally` in `_run_job_workflow`: arrival, release, and queue promotion currently happen while the old workflow is still alive. Do not declare charging at `_complete_move` or create a second workflow owner. At low battery, leave work queued; the next idle observation starts recharging. At sufficient battery, existing immediate follow-on dispatch may occur with no charging dwell.

Review `CancellationRecoveryController._release_empty` and `confirm`, `OperationsService.recover_robot`, and ordinary job completion/release paths. Trigger a zero-duration reconcile only after their existing ownership/cargo/recovery transitions complete. A still-alive cleanup thread can defer charging to the next pulse; it must not be bypassed.

### 7.3 Stale command intent after recovery

The local predicate intentionally rejects leftover movement/map targets. During verified recovery, when existing checks prove there is no execution owner, no in-flight command, and no uncertain lift occupancy, explicitly discard abandoned delivery movement/map intent using a narrowly named helper (e.g. `clear_recovered_motion_intent`). Do this in verified recovery paths, before charging reconciliation. Do not change `set_available` to broadly erase live work or infer a DOCK position.

If the robot's position or map still cannot be trusted, keep it unavailable and do not recharge. Physical recovery elsewhere does not teleport the robot to DOCK.

### 7.4 Invariants

Extend `SystemState` validation for delivery domain CHARGING: no current job/cargo, location/map at ground DOCK, battery below 100, no active reservation/command/execution/recovery, no unresolved robot maintenance hold. Do not apply these new assertions to Logistics state records.

Charging initialization, state/battery copy, queue assignment, and persistence occur under the same lock. On a persistence failure, keep the existing fail-closed behaviour and stop charging/promotion; do not let a later pulse make the robot available again.

## 8. Persistence and manual controls

### Persistence changes

In `app/persistence.py: restore`, after restoring simulator fields, validate delivery battery using the existing `validate_battery`; validate `_dock_charge_elapsed_us` as an integer in `[0, 60_000_000)`, and revision as a nonnegative integer. Reject booleans/corrupt values. Missing fields in old checkpoints default to zero.

Be explicit about defaults during restore: `vars(...).update` leaves existing values for omitted fields, which is unsafe for rollback/legacy loads into an already-used object. Set new fields to their decoded value or zero on every restore, then validate. Keep timing baselines on operations and rebuild them after restoration/rollback; never restore an old process monotonic mark.

Persist partial duration alongside battery even when a tick did not yet earn a whole percentage point. Existing outer-lock checkpointing can do this; no separate SQLite table or schema version is necessary for these backward-compatible simulator fields. Ensure rollback restores battery/remainder/revision together. Zero-time state reconciliation on startup must synchronize simulator and domain before the first externally visible snapshot.

### Manual fault controls

`OperationsService.set_robot_state(..., 'low_battery')` still returns exactly 10% in both simulator and domain. Reset partial credit and the timing session, then re-evaluate whether charging is permitted. At an empty ground dock it may immediately say Charging at 10%; subsequent eligible time increases it. Elsewhere, while loaded/assigned, or faulted, it does not recharge.

This is a one-time battery setting, not a permanent drain/freeze override. Repeating it resets to 10% again. Preserve `set_battery` fractions and bounds for programmatic tests; do not expose an arbitrary new UI control.

The Available control must not circumvent recovery simply to enable charging. Preserve existing rejection for an assigned robot; keep active recovery/maintenance/occupancy permission gates. If manual clearing leaves untrusted pending intent, require the normal recovery path. Busy should stop charging until cleared; that must also leave Logistics behaviour unchanged.

## 9. Snapshot, agent, and dashboard

### Backend data

`_robot_record` already carries simulator battery plus `dispatch_battery_pct`, domain state, and `in_sync`. Add a delivery-only `charging` projection such as:

```text
{active: true/false, rate_pct_per_minute: 1,
 clock_mode: realtime|simulation, start_threshold_pct: 20,
 ready_for_delivery: true/false}
```

Compute `ready_for_delivery` from backend eligibility and operational hold checks, not from the battery alone. A charging robot at 20% can be ready while actively charging; a robot at 100% with a recovery hold is not ready. Do not expose internal monotonic marks or present partial charge time as guaranteed mission range.

Create one read-only projection helper reused by `_robot_record`, `AgentTools.check_fleet_status`, `explain_operations_state`, and runner grounding as needed. Avoid invoking a full lift-sampling snapshot just to get charging data. Simulator status already exposes the CHARGING enum and battery; ground agent summaries in that data plus backend eligibility. Reads must not reconcile or advance battery.

Preserve `in_sync`'s existing checks and add an explicit charging-state consistency check for delivery robots: simulator CHARGING must correspond to domain CHARGING with no assignment. Do not require all runtime/domain states to be identical; IDLE + assigned legitimately maps to BUSY.

### Agent output

Update `app/agent/presentation.py: present` fleet detail rows to include charging, battery, and readiness. Update `AgentRunner._current_state_reply` so reconciled replies retain battery/charging information rather than reporting only level/job. No new agent mutation tool is needed.

Examples grounded in fresh status:

- “Delivery 1 is charging at the ground-floor dock, 19%. It needs 20% to take delivery work.”
- “Delivery 1 is charging at 42% and is eligible for delivery work.”
- In simulation mode: “Charging progresses when simulation time advances.”

Do not claim an assignment before promotion succeeds or estimate delivery range from the charge percentage.

### Operations UI

In `app/operations/static/app.js: getRobotPresentation`, after incidents/current job/lift-wait checks and before generic low-battery presentation, add explicit delivery Charging presentation:

- Primary label **Charging**.
- Below threshold: “At ground-floor dock · Needs 20% to start a delivery”. Keep the Low battery badge alongside it.
- At/above threshold: “At ground-floor dock · Ready for delivery work”.
- Simulation: add “Advance simulation time to charge”.
- At 100%: **Available**, with “Fully charged at dock”, only when backend eligibility supports that label.

Keep battery values from the accepted snapshot; do not animate a browser-side increase. Preserve fractions without rounding 19.999% into a misleading eligible 20% label. The existing raw numeric display is acceptable; readiness text must always use backend eligibility.

Update `buildDashboardModel`/`renderRobots` counts to distinguish `charging` from `ready` without deriving eligibility from `operationalLabel === 'Available'`. Suggested summary: “3 robots · 1 ready · 1 charging · 1 working”; charging and ready are overlapping attributes, so do not imply all counts are mutually exclusive. Recovery still takes presentation precedence.

In `index.html`, add a short note near Low battery controls explaining that eligible docked delivery robots recharge after the one-time 10% setting. Use existing CSS tokens; add only a small charging style if needed. Do not redesign the dashboard again.

## 10. Step-by-step implementation order

1. **Baseline.** Read the named source/functions and run existing focused tests below. Record baseline failures separately. Use fake lifts/PMS and ephemeral/temp-database runtimes; never alter the live database to manufacture battery states.
2. **Simulator contract.** Add the rate constant, accumulator, session revision, local predicate, state reconciliation, advancement, and stop hooks. Write direct simulator tests before integrating clocks. Gate: movement drain is unchanged and a moving robot whose last waypoint is DOCK never gains battery.
3. **Domain eligibility.** Add delivery-only interruptible CHARGING eligibility and focused invariants. Update assignment to stop charging atomically. Gate: exact 19.999/20/20.001 boundaries and Logistics 34.999/35/35.001 remain correct.
4. **Operational clock.** Add the permission/reconcile helpers, process-local real-time baselines/fake clock seam, and simulation charging call. Keep movement tick functions free of charging. Gate: equivalent eligible elapsed intervals yield the same charge with no queue, and repeated reads/ticks do not double it.
5. **Release/recovery/control integration.** Review return, completion, recovery, fault/Busy/Available, and manual battery boundaries. Add verified abandoned-motion cleanup only where needed. Gate: cargo/recovery holds never disappear and a low-battery return can safely recharge after release.
6. **Persistence/startup.** Add restore defaults/validation and post-quarantine reconciliation; preserve partial progress and discard process clock epochs. Gate: restart and rollback never award downtime or revive a held robot.
7. **Read projections/UI.** Add backend readiness/charging projection, agent presentation, Charging card branch/counts, and the short fault-control note. Gate: a 10% eligible charger visibly says Charging while retaining low-battery context; snapshot battery matches dispatch battery.
8. **Integration regressions/docs.** Run targeted tests and full suite; use an isolated browser fixture to inspect Charging below threshold, ready charging, full, faulted, recovery-held, and assigned transitions. Update documents listed below. Deliver changed files, results, and any remaining limitations.

No step requires new dependencies, a separate charging worker, a new HTTP mutation endpoint, or modifications to `atlantic-lift/`.

## 11. Focused tests and concrete acceptance criteria

Add `tests/test_delivery_charging.py` for clock/service/persistence integration and extend existing simulator/domain/UI tests. Reuse deterministic lifts and the current dashboard JS probe. Use `start_execution=False`, disabled/mock PMS, a fake charging clock, and explicit scheduler steps wherever possible.

| Test | Required assertion |
| --- | --- |
| Healthy docked delivery at 19% | Reconcile => CHARGING immediately, 59s =>19%, next 1s =>20%; simulator/domain identical. |
| Time partition, no queued work | 600s once, ten 60s steps, and 2400 quarter-second intervals all produce +10 points, same remainder. |
| Fractional starting battery | 19.999 fails service start; 20 and 20.001 pass; charging does not truncate the fraction. |
| Local negative cases | No increase at KITCHEN/ELEV_WAIT/guest room, wrong physical level, mismatched map, loaded, assigned, MOVING/paused, HOLDING, relocalising, faulted, inside lift, uncertain crossing, or pending target. |
| Passing through / leaving DOCK | After `goto`, nearest waypoint can still be DOCK but state is MOVING and battery does not increase; arrival elsewhere still costs exactly one point. |
| Arrival within tick | A long movement tick ending at DOCK awards no charge for the preceding interval. A later eligible operational step does. |
| Operations holds | Execution claim, command permit, active workflow, incomplete recovery, robot maintenance handoff, retained lift reservation, or state mismatch prevents charging. Lift-only unrelated maintenance does not. |
| Threshold queue promotion | Other delivery unavailable; one queued job; charge 19->20; exactly one assignment, charging stops, ordinary workflow starts; priority order unchanged. |
| Large step with queue | From19%, `advance_time(600)` may assign at29%; document end-of-step semantics. Do not expect it to match ten interleaved60s steps once dispatch starts. |
| Existing active job below20 | Manual low battery does not cancel/reassign/charge the job, even if still physically at DOCK awaiting execution. |
| Partial duration | 30s eligible + pause/departure +30s eligible earns one point; paused/away time contributes zero. Manual override discards old credit. |
| Full | 99% +60s =>100%, runtime IDLE/domain AVAILABLE; extra time stays100%; no remainder or overflow. Also test fractional99.5 caps at100. |
| Low battery control | Response remains exactly10% in both stores; eligible dock shows Charging, next60s gives11%; loaded/faulted delivery stays at10%. |
| Real-time pulse | Fake clock +60s continuous session earns one point; two steps at same timestamp do not add twice. New session midway does not receive old elapsed time. |
| Session revision | Stop/restart charging between two pulses invalidates old baseline; manual set_battery cannot inherit pre-override time. |
| Simulation idle wall time | Sleeping/background scheduler/status refresh adds zero charge; explicit time step advances it once. |
| Movement owner | Calling `_tick_workflow_robot`, `RobotService.tick`, lift ticks, and status reads in addition to clock steps does not add charge. |
| Clock switch | Partial credit survives; simulation wall time and prior real-time epoch are not charged after switch. |
| Restart |19% +30s saved; close/reopen after arbitrary fake downtime =>19%,30s credit; next30 eligible seconds =>20%. |
| Legacy/corrupt restore | Missing fields default0; negative/overrange/bool accumulator, invalid revision/battery rejected; no stale object-field inheritance. |
| Interrupted dock return/recovery restart | Existing quarantine remains; DOCK waypoint does not authorize charge or dispatch. |
| Verified recovery at dock | Loaded/held robot stays unchanged before confirmation; after valid unload/ownership cleanup charge starts, without immediately adding historical time. |
| Stale movement intent | Cleared fault alone does not resume movement or charge; verified recovery can clear abandoned intent and then enable charging. |
| Concurrent dispatch | Synchronize two promotion calls and a threshold tick with barriers; one robot gets one assignment/generation increment and no charge after assignment. |
| Persistence failure/rollback | Battery/remainder/state restored together or fail-closed; scheduler cannot use uncommitted charge to start movement. |
| Logistics regression | At its DOCK, long real/simulation intervals do not increase its battery or introduce Charging eligibility; threshold35 and load/unload flow unchanged. |
| UI/agent | Charging visible below20 and above20, low battery badge retained, full no longer Charging; read surfaces agree and do not mutate charge. |

Existing `tests/test_execution_modes.py` replaces workflow tick functions in some fixtures; this must not accidentally bypass the dedicated charging integration being tested. Keep its away-from-dock low-battery queue test and add a separate docked counterpart. Test real-time charging through an injected charging clock, not only by rewriting `_clock_mark` (which governs operational deadlines, not the new session interval).

Initial existing-test baseline:

```powershell
python -m unittest tests.test_delivery_robot_sim tests.test_robot_service tests.test_domain tests.test_boundaries tests.test_execution_modes tests.test_operations_service -v
```

After implementation:

```powershell
python -m unittest tests.test_delivery_charging tests.test_delivery_robot_sim tests.test_robot_service tests.test_domain tests.test_boundaries -v
python -m unittest tests.test_execution_modes tests.test_operations_service tests.test_operations_http tests.test_cancellation_recovery tests.test_state_invariants tests.test_guardrails -v
python -m unittest tests.test_agent_tools tests.test_agent_presentation tests.test_dashboard_sections_ui tests.test_logistics_robot_sim tests.test_robot_adapters -v
node tools/review_dashboard_sections.cjs
node tools/review_snapshot_order.cjs
python -m unittest discover -s tests
```

Extend `tools/review_dashboard_sections.cjs` and its Python wrapper with charging fixtures rather than introducing a frontend dependency. Verify actual browser rendering on the isolated fixture after the deterministic tests; check both clock labels and a recovery warning taking precedence over charge. Report any unavailable browser verification honestly.

## 12. Documentation updates and final completion gate

- `README.md`: delivery-only recharge conditions, one point/minute, whole-point cadence, no offline charging, exact20% dispatch, one-time Low battery control, both time modes, and no auto-return away from dock.
- `docs/phase-4-robot-simulators.md`: dedicated charging API/state transitions, continued movement drain, assignment/fault/departure guards; explicitly no Logistics recharge.
- `docs/realtime-execution.md`: one charging owner, no workflow charging, new-session sampling rule, simulation end-of-step dispatch, restart/mode-switch baselines.
- `docs/phase-2-domain-model.md` / `docs/design-document.md`: delivery CHARGING can be interrupted for new eligible work; preserve exact thresholds and active-job guarantees. Limit edits to charging-related claims; do not rewrite unrelated historical policy in this task.
- `docs/known-gaps.md`: explicitly state that low-battery robots away from dock are not automatically recalled and the rate is simulated, if those limitations are relevant there.

Completion requires observable battery increases at an eligible delivery dock, identical simulator/dispatch values, visible Charging status, automatic queued-job eligibility at20%, no duplicate or offline time credit, preserved recovery/assignment safety, persistence/clock tests passing, and unchanged Logistics behaviour. The implementer should provide a concise result report with focused/full-suite evidence and browser observations. Do not claim this feature is implemented until those changes and checks are complete.
