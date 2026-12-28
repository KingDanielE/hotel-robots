# Phase 6 - Dispatch And Escalation

Phase 6 provides one deterministic dispatch facade for PMS work, chat work, queue promotion, and failure ownership. The current submission policy was corrected on 2026-10-04 to follow the assignment brief; historical implementation notes below should be read with that correction.

## Implemented

- `app/dispatch/models.py`: normalized requests, actions, results, and events.
- `app/dispatch/engine.py`: assignment, queue promotion, simulator synchronization, and failure escalation.
- `app/jobs/service.py`: safe cancel, change, complete, and escalation operations.
- `app/domain/hard_rules.py`: room, item, load, battery, robot-kind, and manual-door rules.

## Dispatch Rules

Guest deliveries:

- PMS and chat deliveries use Delivery 1 or Delivery 2 only.
- Invalid rooms and missing details create no job. Chat asks one short question.
- Unsupported, unsealed, hot, alcoholic, signature-controlled, ID-controlled, or overweight loads are rejected or escalated with a reason.
- Every PMS/room floor 2 delivery goes to housekeeping because its landing door is manual.
- Low-battery robots are skipped. With no eligible delivery robot, normal work queues and urgent work goes to housekeeping.
- Normal work queues when both delivery robots are unavailable; urgent work goes to housekeeping.
- A duplicate PMS request id creates no second job.

Logistics:

- Linen and supply runs from chat use Logistics only.
- PMS cannot dispatch Logistics work.
- Logistics never goes to a guest-room waypoint.
- It starts an assigned run unloaded, moves to the origin, waits for loading, then becomes laden.
- Logistics work queues when its robot is unavailable; the brief's urgent guest-delivery handoff rule does not assign a delivery robot to Logistics.

## Queue And Completion

`promote_queued_jobs()` evaluates urgent work first and assigns newly eligible robots without bypassing any hard rule. It runs after completion, time advancement, and priority changes.

Completion is an explicit physical acknowledgement:

- delivery requires `guest_received`
- Logistics requires `cart_unloaded`

The acknowledgement changes `at_door` to `done`, clears the robot assignment and load, resolves routine handoffs, reports PMS completion when applicable, and promotes queued work.

Cancellation and forced failure do not claim that cargo vanished. An assigned robot remains busy, retains its job reference and load, and waits for physical recovery.

## Failure Paths

- Mid-job delivery failure: housekeeping owns the guest need; maintenance owns robot or lift recovery.
- Logistics robot failure: maintenance owns the machine recovery.
- Lift inspection, out-of-service, or controller failure: try a usable alternate car before boarding. If neither car can serve a delivery, housekeeping owns the guest work and maintenance receives the lift incidents. Healthy occupied cars retain their queues.
- The reason, job id, robot id, lift id, floor, and PMS status requirement are stored where relevant.
- A lift reservation is released only when occupancy is known to be clear. Uncertain in-car occupancy keeps the car locked.

## Verification

Tests cover assignment type, missing/invalid inputs, item restrictions, carry limits, floor 2, battery cutoffs, normal and urgent congestion, duplicate PMS ids, queue promotion, safe mutations, explicit completion, and mid-job robot/lift failures.

Run:

```powershell
python -m unittest discover -s tests
```
