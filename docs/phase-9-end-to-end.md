# Phase 9: End-To-End Test Flows

## Test Boundary

The Phase 9 suite starts the PMS HTTP server and operations HTTP server on ephemeral local ports. The operations runtime uses the real PMS HTTP client, dispatch engine, robot simulators, agent runner, audit logs, and asynchronous ride workflow. A deterministic lift adapter supplies the controller boundary and can pause Elevator 1 during a ride.

Run it with:

```powershell
python -m unittest tests.e2e.test_phase9_flows -v
```

## Known Working Flows

| Flow | Verified result |
| --- | --- |
| PMS seed feed | All seven unique request ids are processed; the repeated `req_2001` is deduplicated. |
| Towels to room 304 | Delivery robot is assigned, reaches the guest door, guest receipt completes the job, and PMS ends at `completed`. |
| Bad room `3??` | No job is created and PMS receives `rejected` with the room validation reason. |
| Room `714` | No job is created and PMS receives `rejected` because the hotel has no guest floor 7. |
| Ice bucket | No robot job is created; the unsupported spillable item is rejected for front desk handling. |
| Linen logistics chat | Only `logistics_1` is assigned; it waits for `Cart loaded`, travels from level 1 to level 4 without map switching, waits for unload, then completes. |
| Mixed-priority lift contention | The active reservation stays with its current robot. Valid urgent waiters precede normal waiters; original enqueue sequence breaks ties. Delivery and Logistics use the same queue. |
| Robot failure mid-job | Fault control returns while the ride is paused; delivery goes to housekeeping and robot recovery goes to maintenance. |
| Elevator 1 outage mid-job | Out-of-service control returns while the ride is paused; the job receives housekeeping and maintenance handoffs with exact causes. |
| “What’s happening and why?” | Agent calls the live aggregate state tool and reports open work, faults, handoffs, and recorded reasons. |

## Bugs Fixed During Phase 9

- Ride execution no longer holds the shared operations request lock.
- Robot and lift fault controls can interrupt an active asynchronous workflow.
- Logistics jobs model origin and destination levels, validate service points, and honor manual-door floors.
- Logistics loading requires an explicit staff acknowledgement instead of a one-second timer.
- Faulted logistics work reaches a terminal failed state and releases its robot assignment.
- PMS status callbacks are serialized and terminal updates cannot regress to `accepted`.
- Human handoffs and failures are reported back to PMS where a PMS request exists.
- Agent chat has bounded conversation context and bounded multi-round tool calling.
- The operational explanation path reads live jobs, robots, lifts, handoffs, and failure reasons.
- The default operations runtime uses the PMS HTTP boundary.
- Simulated-time controls set the mock PMS clock through its HTTP control endpoint before polling.

## Evidence

The original 202-test baseline is extended by `tests/test_guardrails.py`: crossing and stale-event regressions, adversarial final answers, recovery validation, SQLite rollback, process exclusivity, and real subprocess crashes around PMS commits/acknowledgements. The 48-case review runner writes `logs/guardrails-verification-2026-09-21.json`. Node.js is needed for the UI response-order probe. The acceptance suite uses local fixtures without a provider key. `tools/verify_live_flows.py` separately starts a fresh supplied VC-200 process for an Elevator 1 room-304 ride, a robot fault in-car, and a lift outage in-car; results are recorded in `logs/acceptance/live-flows.json`.

## Known Gaps

The remaining product gaps are maintained in `docs/known-gaps.md`: automatic Elevator 2 selection, a live paid-model test, live inspection-bit injection, authenticated physical maintenance clearance, and real-device interlocks. Durable restart handling and simulator maintenance recovery are implemented in release 1.1.0.
