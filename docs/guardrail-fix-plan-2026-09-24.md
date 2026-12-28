# Plan to fix the release guarantee failures

Based on the [24 September audit](guarantee-audit-2026-09-24.md). This is an implementation plan; no application changes have been made as part of writing it.

Fix the two demonstrated concurrency defects first, then make assignment ownership and persistence explicit at application boundaries. Preserve lift exclusivity, conservative occupancy, PMS deduplication, dispatch rules, and the staff recovery procedure throughout.

## 1. Preserve the failing schedules as regression tests

Files: `tools/audit_release_guarantees.py`, `tests/test_guardrails.py`, and dedicated concurrency tests if needed for clarity.

- Promote the agent-before-baseline and PMS-during-boarding schedules into automated regressions. Confirm they fail for the observed reason on the current implementation.
- Keep the original Release 1.0 timing cases and archived evidence. Do not substitute later fault injection points merely to obtain a passing test.
- Add alighting and ordinary navigation variants of the rollback overlap. Cover delivery and logistics where their movement APIs differ.
- Separate implementation defects from API-contract tests. Missing ownership tokens and implicit ephemeral startup should have explicit expected rejection behavior after their contracts are tightened.
- Use bounded thread barriers, checked worker exceptions, and cleanup. Record event order, assignment, occupancy, reservation, cursor/outbox, and completion counts. Avoid sleep-based ordering assertions.

Acceptance: the tests demonstrate the current defects before fixes, and cannot pass because a worker failed silently or the intended overlap never occurred. If synchronization changes make an old overlap impossible, assert the new ordering and preserved outcome rather than deadlocking the fixture.

## 2. Prevent PMS rollback from restoring unrelated motion

Primary files: `app/persistence.py`, `app/pms/poller.py`, `app/dispatch/engine.py`, `app/domain/state.py`. Review simulator and orchestrator mutation boundaries as part of this change.

Preferred design: stage PMS decisions before publishing them; eliminate whole-runtime restore as the rollback mechanism for a PMS page. Keep full checkpoint restore for startup reconciliation.

1. Inventory what PMS processing changes: jobs, processed IDs, handoffs, assignment ownership/generations, cursor, status outbox, and any assignment synchronization. Explicitly distinguish those changes from robot observations and motion.
2. Evaluate the page against a detached domain view using the existing hard rules, with no live simulator or vendor side effects. Collect the affected records and assignment preconditions.
3. Under the aggregate commit boundary, validate ownership and eligibility, persist the page's domain changes, inbox, outbox, and cursor atomically, then publish the committed records. Preserve references held by live workflows; do not replace unrelated fleet records.
4. Coordinate live domain/simulator mutations and checkpoint sampling with a documented lock order. Keep device I/O outside the local commit lock. A staging view must not turn into a stale full-fleet checkpoint that overwrites more recent observations.
5. Apply newly committed assignments through the normal execution path. No robot command or movement may occur as an effect of an uncommitted PMS decision. Keep status posts after local commit.
6. On page-processing failure, discard staged changes. On storage failure, stop authorizing new movement, retain uncertain reservations, and require restart/reconciliation. Do not erase an observation or command outcome that already occurred.
7. Cover the crash window after database commit but before publication/execution: restart must recover the same job and quarantine unfinished work, without creating a second assignment or blindly replaying motion.

Acceptance:

- An already completed boarding/alighting/navigation step remains completed exactly once after an unrelated PMS failure.
- The original boarding probe retains the committed in-car observation if that commit precedes rollback; the reservation remains conservative.
- Aborted PMS pages leave no partial job, inbox, outbox, or cursor updates. Retry creates one job.
- Same-page duplicates, acknowledgement loss, restart deduplication, storage failure, and existing crash tests still pass.
- Two robots cannot acquire the same car or assignment while PMS decisions are staged or committed.

## 3. Render agent operational claims from final checked facts

Primary files: `app/agent/runner.py`, `app/agent/tools.py`, `app/agent/models.py`, and audit serialization/tests as needed.

1. Stop treating equality of two post-tool samples as proof that an older tool result is current. Remove that dependency from final operational rendering.
2. Capture immutable tool results with their protected read context. Retain these as historical action receipts in the audit, separate from the final current-state view.
3. After provider/tool execution, collect telemetry outside the fleet lock. Then capture the relevant domain and robot facts through the synchronized state boundary and render the final response from that immutable view.
4. Use job/robot identifiers from action receipts to resolve current ownership and state. For example, an assignment followed by a fault should report that the job was created and is now with housekeeping, including maintenance work.
5. Apply this rule to every operational answer path: create, change, cancel, completion, fleet/job status, aggregate explanation, handoff listing, errors, and multiple tool rounds. A generic stale summary followed by a corrective paragraph is not acceptable.
6. Record the final observation context in the audit. State the scope honestly: domain facts at response finalization and lift telemetry at its latest observation. Do not claim that external devices cannot change after sampling.

Acceptance:

- The exact tool-read-to-baseline fault produces the human-owned state and two handoffs, with no stale current-tense assignment claim.
- Changes during provider generation and between tool rounds also produce checked answers.
- Fabricated provider assertions never become operational facts.
- Correct unchanged-state responses still explain the actual action, rejection, or clarification.
- Provider latency does not hold the fleet lock or block safety/fault processing.

## 4. Close the two implicit-contract gaps

### Assignment-bound controls

Files: operations service/HTTP routing, dashboard callers, agent tools where relevant, and API tests.

- Require both expected job ID and assignment generation for job-bound failure and recovery controls. Reject missing, partial, malformed, or mismatched ownership before changing fleet state.
- Preserve an explicitly separate machine-fault action for a fault observed on the robot now. It must continue to stop the affected robot and escalate its current delivery even if no job is assigned or the assignment changed.
- Update all callers and fixtures. Document the intentional API change; do not retain an ambiguous unversioned fallback on the job-bound path.
- Keep guest completion, cancellation, release, and maintenance recovery ownership checks consistent with this distinction.

Acceptance: cancel A, reuse the robot for B, then send either A's tokens or no tokens to the job-bound endpoint. B remains unchanged. A genuine current-machine fault still affects B appropriately and retains any occupied reservation.

### Persistence configuration

Files: `app/operations/runtime.py`, `app/operations/http_server.py`, test harnesses, and startup documentation.

- Give normal operations entry points a consistent durable database path policy, including programmatic server construction.
- Require an explicit ephemeral option for tests and disposable demos. Remove the accidental interpretation of an omitted database setting as an ephemeral production runtime.
- Preserve single-process database ownership, fail visibly on unusable storage, and never fall back silently to memory.
- Test documented entry points in a temporary working directory and restart against the same resolved path.

Acceptance: ordinary startup/restart retains the completed PMS job and terminal partner status. Explicit ephemeral fixtures remain isolated and clearly outside restart guarantees. Ambiguous or unusable storage configuration cannot silently start processing.

## 5. Verify integration and revise the release claims

Run focused regressions after each change, then the existing suite, the original diagnostic scenarios, and the expanded independent audit. The two true defect probes must pass without weakened assertions. Add contract tests expecting rejection of old ambiguous calls/configurations; retain their historical failing observations.

Repeat relevant live-controller flows: room 304, failure inside the car, and lift out-of-service during a job. Exercise the updated dashboard failure/recovery controls and HTTP validation. Preserve the sampled-safety limitation; simulator tests do not prove physical interlocks.

Update the implementation document, known gaps, README/API examples, decision journal, and submission walkthroughs. Map each guarantee to its tested interleaving and configuration. Record new evidence separately from the original failures. Rebuild the manifest and submission archive only after the release gate passes.

Release gate:

- No known failure remains in the agent freshness or PMS/movement isolation schedules.
- No regression in lift exclusivity, uncertain occupancy retention, dispatch thresholds, room/map conversion, guest timeout ownership, or maintenance recovery.
- Durable restart and outbox behavior hold across the tested interruption points.
- Job-bound callers cannot omit ownership protection; ephemeral operation is deliberate.
- Documentation distinguishes tested software behavior from physical-device assumptions and current-state observation limits.

Implementation order: regression fixtures → PMS isolation → agent final rendering → explicit control/storage contracts → integrated verification and documentation. The persistence work comes first because it protects the state that the agent and dashboard must report truthfully.
