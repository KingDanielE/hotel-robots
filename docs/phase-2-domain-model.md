# Phase 2 - Domain Model And Hard Rules

The framework-free domain layer is shared by later APIs, workers, agent tools, and UI code.

## Model

- Jobs: PMS guest delivery, chat guest delivery, and chat-only logistics run.
- States: `new`, `queued`, `assigned`, `at_door`, `done`, `with_human`, `failed`.
- Fleet: Delivery 1, Delivery 2, Logistics.
- Human work: front desk, housekeeping, maintenance handoffs.
- Lift use: one active reservation per car and per robot.
- Store: in-memory `SystemState` with invariant validation and PMS deduplication.

## Numbering

Conversion helpers enforce:

- lift floors 0-6
- robot levels 1-7
- guest/PMS floors 1-6
- rooms 101-120 through 601-620

Room 304 maps to PMS floor 3, lift floor 3, robot level 4, and `ROOM_304`. Delivery waypoints contain only the names documented for that vendor; logistics points are validated separately.

## Enforced Dispatch Rules

- Invalid or missing rooms create no job and require one short clarification.
- Missing item/load descriptions create no job.
- Floor 2 guest rooms go to housekeeping because the manual landing door is not controller-observable.
- Delivery accepts only sealed, non-hot, non-alcoholic items up to and including 5 kg, with no signature or ID check.
- Both free delivery robots are eligible; Logistics is never substituted for room delivery.
- Delivery below 20% and Logistics below 35% cannot start new work.
- Normal delivery queues when both delivery robots are unavailable; urgent delivery goes to housekeeping.
- Logistics runs come from chat only and use only `DOCK`, `STORE`, `LAUNDRY`, and `SERVICE_ROOM` as job endpoints.
- Robot assignment marks the robot busy and binds one current job.
- Duplicate PMS IDs cannot create a second job.
- A failed delivery robot creates housekeeping delivery recovery and maintenance machine recovery.

## Invariants

`SystemState.validate_invariants()` checks missing references, duplicate robot/job assignment, job shape, human ownership, open handoffs on completed work, PMS uniqueness, and active lift conflicts. Lift reservation creation also rejects unknown cars/robots/jobs, invalid floors, and zero-distance rides.

Run all verification with:

```powershell
python -m unittest discover -s tests
```
## Delivery dock charging

A verified delivery robot in CHARGING state remains eligible for new delivery work once its battery reaches exactly 20%, provided it has no assignment or cargo and remains at the ground-floor DOCK. Dispatch interrupts charging on assignment. Fractional battery values retain their exact threshold comparison. Logistics retains its 35% start threshold and existing state rules.
