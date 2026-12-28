# Release 1.1 guarantee audit — 24 September 2026

The guarantees do not all hold. The current regression suite is green, and the original boarding and during-generation fault schedules now pass. However, two original failure scenarios pass only with new caller/configuration preconditions. Two additional controlled interleavings expose defects in answer freshness and rollback isolation.

The earlier statement that all eight findings were addressed is too broad if interpreted as unconditional protection for every existing caller or for adjacent concurrency schedules.

## Fresh verification

| Check | Result | Evidence |
| --- | --- | --- |
| Existing unittest suite | 218 passed, 40.883 seconds | [Suite output](../logs/guarantee-audit-2026-09-24-suite.log) |
| Current 48-case diagnostic runner | 48 passed | [Replay observations](../logs/guarantee-audit-2026-09-24-replay.json) |
| Independent adversarial probes | Four failed assertions; zero probe errors. Two are documented compatibility/configuration limits; two are additional defects. | [Adversarial observations](../logs/guarantee-audit-2026-09-24-adversarial.json) |
| Release manifest | All 135 existing entries matched after the audit | Product, original evidence, and submission documents were not modified. |

The diagnostic runner has already been edited since the original review. Its 48 passes must not be described as 48 unchanged Release 1.0 tests. The original report and failing JSON remain the reference for reconstructing the old API/configuration cases. The release archives do not contain the original diagnostic script.

## What holds under the original failure schedules?

| Original finding | Current observation | Qualification |
| --- | --- | --- |
| F1: out-of-service, inspection, or closing doors after the final safe read or during crossing | All six original failing timing/fault combinations pass. The three before-read controls also pass. | This establishes the sampled simulator checks. It does not establish a physical interlock between observations. |
| F2: completed PMS request reappears after restart | Same-database restart retains one completed job. Recreating the runtime without persistence still creates a different job and regresses the partner status from completed to accepted. | The integrated CLI configures persistence; a runtime with neither a path nor `HOTEL_STATE_DB` remains intentionally ephemeral. |
| F2: interruption before acknowledgement enqueue | Original interruption/retry probe passes. | See the new concurrent-boarding rollback defect below; successful isolated rollback is not proof of isolation from motion. |
| F3: delayed fault for A arrives after reuse for B | Expected job/generation rejects the stale action. The original call without those arguments still sends B to housekeeping. | The new protection requires caller adoption. The dashboard sends preconditions; compatibility calls intentionally target the current assignment. |
| F4: older lift response completes after newer response | The current frontend ordering probe and delayed backend sample probe pass. | Backend sequence is now the ordering contract; an aggregate snapshot is not an atomic device observation. |
| F5: state changes during provider continuation | Original barrier schedule passes and emits the updated human-owned state. | A fault just before baseline capture still produces a stale answer, as reproduced below. |
| F6: occupied-car fault followed by restore and subsequent work | Confirmed extraction permits subsequent work. | Recovery is a new explicit staff action. Merely restoring controller service must continue to retain uncertain occupancy. |
| F7: relocalization exceeds 15 seconds | 14.999 and 15 seconds succeed; 15.001 and 30.001 fail. | Simulator time budget, not a guarantee about a physical robot's localization time. |
| F8: fractional battery initialization | Fractional initialization and dispatch boundaries pass. | Existing checks also cover jobs continuing below their starting thresholds. |

Contention, room/map conversion, ignored HTTP 202 commands, manual-door routing, fault handoffs, guest timeout ownership, payload limits, PMS robot selection, and scripted agent rule pressure also pass in the fresh 48-case replay.

## New defect: the agent's baseline can already be stale relative to its tool result

Relevant code: `app/agent/runner.py:200–201`, `235–247`.

Deterministic schedule:

1. `explain_operations_state` reads an assigned job and no handoffs under the fleet lock.
2. Tool execution releases the lock. Pause before the first `_grounding_state` call.
3. A separate thread faults the robot. The job becomes `with_human`; housekeeping and maintenance handoffs are created.
4. Resume the agent. Both its initial baseline and final comparison now see the faulted state, so they compare equal.
5. The unchanged-state branch renders the older tool result.

Observed final reply: “Live state: 1 open job(s), 0 open handoff(s), and 0 fault record(s). [job] is assigned with delivery_1.” Actual state: `with_human`, with two handoffs.

This uses the normal offline agent and a thread barrier, not fabricated provider output. The original provider-continuation regression misses the interval between tool execution and baseline capture. This violates the documented current-state answer requirement.

Required correction: associate tool results with a state revision captured within their protected read, and render current operational claims from final checked facts. Capture telemetry observation versions explicitly rather than claiming an atomic external snapshot. Do not use equality of two post-tool samples as evidence that historical tool results remain current. Add this exact barrier before changing the implementation.

## New defect: a PMS rollback rewinds unrelated boarding progress

Relevant code: `app/persistence.py:143–173`, `194–202`; `app/robots/delivery.py:245–261`; `app/orchestrator/lift_ride.py:256–284`.

Deterministic schedule using the actual ride orchestrator, durable runtime, and PMS poller:

1. Delivery A reaches boarding completion. Its last crossing guard returns successfully; pause before the simulator commits arrival inside the car.
2. PMS processing starts its aggregate transaction and captures the robot still outside at `ELEV_WAIT` with uncertain crossing occupancy.
3. Resume the robot. It completes boarding and reports `inside_lift=True`. Pause the ride thread after this tick.
4. Interrupt PMS processing before outbox enqueue. The rollback restores the entire captured aggregate, including every simulator's mutable fields.
5. The robot now reports `inside_lift=False` and `ELEV_WAIT` again. Resume the ride; it completes simulated boarding a second time and eventually reports success.

Observed evidence: two boarding completions; occupancy true immediately before rollback and false immediately after; zero PMS jobs left from the aborted page; one active reservation and `crossing_uncertain=True` retained at rollback.

The PMS job itself rolls back correctly. The defect is that rollback also restores unrelated movement that happened outside the transaction's lock. This probe does **not** establish a second occupant, a released occupied car, a repeated vendor `goto` command, or physical robot behavior. The retained uncertain reservation provides containment, but the reported robot state and simulator progression are no longer trustworthy.

Required correction: limit PMS rollback to state owned by the PMS transaction, or serialize all affected simulator commits with the same aggregate boundary. Keep device observations and irreversible motion outside database rollback semantics. Add tests for boarding, alighting, and ordinary navigation overlapping both pre-commit interruption and storage failure. Require unrelated motion to survive rollback exactly once while PMS job/outbox/cursor changes remain atomic.

## Acceptance criteria before renewing the guarantees

1. The agent barrier above must produce the current human-owned job and both handoffs, with no current-tense assignment claim from the stale result.
2. The rollback barrier must retain the committed in-car observation and exactly one simulated boarding completion. Repeat for alighting and non-lift navigation; reservations must remain conservative on uncertainty.
3. Keep both stale-control modes explicit. Assignment-bound delayed actions must require and validate job/generation. Immediate machine/operator actions may target current state, but must not be presented as protected delayed callbacks.
4. Preserve durable restart/crash coverage with a stable database path. Clearly label ephemeral runtime composition outside that guarantee.
5. Keep the original fault schedules alongside these new barriers. Passing only the amended happy-contract fixtures is insufficient evidence for a blanket closure statement.

## Reproduction and limits

```powershell
python -m unittest discover -s tests -v
python tools/audit_release_guarantees.py
```

The independent runner exits 1 when the demonstrated assertions fail and 2 for probe infrastructure errors. It redirects the existing runner's output into the new audit evidence file, preserving the original failure evidence and packaged release evidence. The two compatibility assertions intentionally test behavior beyond the newly documented preconditions; distinguish those from the two implementation defects.

Only audit tooling, this report, and new logs were added. No application fix or submission rebuild was performed. This audit used isolated simulators, controlled thread schedules, and existing localhost test fixtures; it did not run physical hardware or a paid live model. No finite test matrix proves safety under every possible interleaving.
