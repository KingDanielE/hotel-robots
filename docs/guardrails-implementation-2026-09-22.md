# Guardrail implementation - release 1.1.0

The eight findings from the [21 September review](edge-case-review-and-guardrails-plan-2026-09-21.md) are addressed in the integrated operations application. The original failing evidence remains in `logs/edge-case-review-2026-09-21.json`; the updated runner writes `logs/guardrails-verification-2026-09-21.json`.

## Implementation and regression mapping

| Finding | Change | Verification |
| --- | --- | --- |
| F1: stale boarding permission | Crossing authority validates assignment/reservation, controller safety and heartbeat at command, movement and completion; renews door hold; blocks on loss; retains uncertain occupancy. | Original nine boarding cases; command-boundary fault matrix for both robot kinds and both directions; communication, heartbeat and cancellation checks. |
| F2: restart duplicates and lost acknowledgements | SQLite full-synchronous aggregate checkpoints, unique PMS inbox, atomic page decision/job/outbox/cursor commit, status replay ordering, single-process lease and startup quarantine. | Same completed request across restart; rollback before outbox enqueue; failed database commit; actual child process termination before commit, before remote acknowledgement and after remote acceptance; restored occupied reservation. |
| F3: stale job-bound faults | Monotonic assignment generations and optional expected-job/generation preconditions on service controls; the dashboard submits the assignment it displayed. | Cancel A, reuse robot for B, then submit old completion/release/failure/recovery; B remains owned correctly. Immediate machine faults still affect the current robot. |
| F4: stale dashboard responses | Frontend request ordering and invalidation after mutations; backend sample sequence and observation intervals. | Reordered actual refresh promises preserve the newer out-of-service response; delayed backend sample retains the older sequence. |
| F5: stale or invented answers | Checked, template-rendered operational answers; state comparison after generation; provider prose retained separately in audit. | State-change barrier, external lift change, repeated unsafe tool calls, and provider fabrication without a concurrent change. |
| F6: no occupied-car recovery | Explicit staff-mediated extraction endpoint and form with exact ownership, maintenance, workflow and landing checks. | False/stale confirmations rejected; valid extraction permits subsequent work; guest handoff remains open; completed recovery survives restart; browser form submission succeeds. |
| F7: overlong relocalization | Dedicated maximum 15-second budget; last simulator step cannot exceed remaining budget. | 14.999 and 15 seconds succeed; 15.001 and 30.001 fail without alighting. Lower configured movement limits remain respected. |
| F8: fractional initialization mismatch | Shared finite 0-100 battery validation for domain construction and simulator telemetry. | Fractional threshold values, NaN/infinity/bool rejection, restart round-trip, and ongoing jobs below starting battery thresholds. |

The updated diagnostic runner has **48 passing cases**. Several cases contain multiple parameter values or concurrent trials; this count is a coverage inventory, not a statistical reliability claim. The full suite passes **218 tests**, including the original 202 tests and the new `tests/test_guardrails.py` regressions. Exact run output is in `logs/guardrails-suite.log`.

The expanded cancellation regression found a further race during implementation: cancellation could change simulator motion state before the next crossing check. The simulator now latches uncertain occupancy when crossing is committed, clears it only after verified completion/extraction, and opens maintenance work for any retained threshold reservation. Dispatch cannot release that robot merely because `inside_lift` is still false.

Three fresh supplied-controller scenarios pass: room-304 delivery, robot failure inside the car, and Elevator 1 out-of-service inside the car. Results are in `logs/acceptance/live-flows.json`. The controller source was not modified. Inspection and precise crossing interleavings remain deterministic injected tests because the public controller API does not expose all those controls.

## Storage and restart contract

Run `python -m app.operations.http_server` to use `data/operations.sqlite3`, or choose `--database PATH`. `HOTEL_STATE_DB` also configures integrated runtime composition. Ordinary injected test runtimes remain ephemeral without a path.

One database is owned by one operations process. Keep it on local disk and use that same path after restart. Checkpoints contain jobs, handoffs, reservations, simulator state, fractional batteries, assignment generations, PMS processed IDs/cursor/outbox/status history, simulation clock, door-wait times, and audit records. Serialization is JSON with allowlisted record types, not executable pickle data. A database commit error latches the runtime closed to further motion; restart and reconciliation are required after storage is repaired.

PMS page processing commits before external status posts. If the process dies after a remote status is applied but before local acknowledgement, the same status may be sent again. One local job is retained, and terminal status cannot regress. Physical robot commands are not promised exactly-once across a crash: restored in-flight assignments become maintenance/housekeeping work, and uncertain reservations remain locked.

The in-memory duplicate path also repairs a missing acknowledgement from an already-created job. The durable path rolls back interrupted page processing, including the cursor, so retry starts from a consistent state.

## Maintenance recovery runbook

1. Stop or hand off the affected job. Allow its workflow to stop. Restore controller communication/availability as appropriate; restoring the lift alone does not release a reservation.
2. Staff physically extract the robot, clear the car and threshold, and take custody of the goods. In this application, the operator's confirmations model that physical work for the local simulator.
3. In **Fault controls > Maintenance: lift recovery**, select the robot and enter its recovery level, staff name and note. Robot level is lift floor plus one.
4. Confirm extraction, clear car/threshold, and cargo removal. Submit **Record verified recovery**. The service rejects a stale reservation/generation, active workflow, missing maintenance handoff, wrong landing, unsafe car, or incomplete confirmation.
5. Verify robot availability and released reservation. Housekeeping still owns the interrupted guest delivery; recovery never invents a guest receipt.

The API is `POST /operations/v1/robots/{id}/recover-from-lift`, with `reservation_id`, `expected_job_id`, `expected_generation`, `level`, `confirmed`, `car_clear`, `cargo_removed`, `recovered_by`, and `note`. Fetch identifiers and generation from a fresh snapshot. The regular `/recover` endpoint refuses in-car or uncertain occupancy.

Delayed job-bound clients must send `expected_job_id` and `expected_generation` to `/fail-current-job` or `/recover`. Calls that omit them intentionally mean an immediate operator action against current state; do not use that compatibility mode for queued callbacks. Robot-wide physical faults are a separate current-machine concern.

## Evidence limits

- The browser test submitted the maintenance form against an isolated faulted simulator, observed a success message and the robot return to idle. Response reordering is tested with the actual JavaScript refresh function in Node; this is not a browser network-throttling test.
- A scripted provider proves final-answer guards and tool enforcement. No live paid-model call was made.
- Crossing checks and staff extraction model a safe integration contract. A real deployment needs physical interlocks, occupancy evidence, authenticated maintenance, and safe-stop procedures. HTTP polling cannot guarantee that a door remains open between observations.
- SQLite checkpoints target the local single-process demo. There is no multi-host ownership, automatic physical reconciliation, or authentication layer. Legacy standalone demos are outside the integrated persistence contract.
- At exactly 180 seconds, receipt and timeout use first-serialized-transition ownership. No conflicting completion/open guest handoff was observed in the regression trials.

## Repeat the checks

```powershell
python -m unittest discover -s tests -q
python tools/review_edge_cases.py
python tools/verify_live_flows.py
node --check app/operations/static/app.js
python tools/package_submission.py
```

Node.js is required for the response-order regression. ReportLab is needed only to rebuild the design PDF with `python tools/build_design_pdf.py`, not to run the hotel application.
