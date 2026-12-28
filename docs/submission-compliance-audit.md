# Submission Compliance Audit

Prepared 4 October 2026 against the supplied `Hotel-Robot-Operator-brief.pdf`. The brief controls where earlier implementation plans conflict. This document records the release candidate's requirements, code paths, regression evidence, and remaining validation work.

## Baseline Before Correction

- Git reported all project files as untracked. The workspace was retained in place; no reset or deletion was performed.
- Existing archive: `dist/hotel-robot-operator-1.1.0.zip`, dated 25 September 2026, SHA-256 `8cef17aeec1a0b8b8bdb09a6a7be9e9003dd9ae2a0f2131bca0459f3aee0ca41`.
- Existing `MANIFEST.sha256` SHA-256: `beca04adb0c1215ae5aadeba7c38e52e1a08ea906247927dec13a7a8454c8666`; 58 listed files no longer matched the September manifest.
- Supplied `atlantic-lift/` baseline: 5 non-cache files; sorted relative-path/SHA-256 listing digest `a1293280804b67458b1e7196c6ed919d93b22aa513244a312f99e14df24c6427`. The same calculation must match at release.
- `tools/verify_live_flows.py` starts its own supplied lift process on a free loopback port, uses the deterministic Phase 9 harness, writes `logs/acceptance/live-flows.json`, and terminates only that process. It makes no provider call. `tools/review_edge_cases.py` uses isolated fixtures, temporary databases and loopback servers, runs a Node response-order probe, and writes local review evidence. Neither script targets an existing operations server.

## Requirements To Evidence

Short quotations below are exact relevant wording from the brief. Page numbers refer to PDF pages.

| Brief | Required externally visible decision | Code path | Regression or demonstration evidence |
| --- | --- | --- | --- |
| p. 2: “Delivery 1” and “Delivery 2”; “Logistics” “Cannot enter a guest corridor” | Guest work uses a delivery robot; Logistics serves staff routes only. | `app/domain/hard_rules.py`, `app/domain/robots.py`, `app/dispatch/engine.py` | `tests/test_hard_rules.py`, `tests/test_dispatch_engine.py`; clean-extraction delivery and linen flows. |
| p. 3: “after 3 minutes it returns to the dock and the job goes to housekeeping” | Guest receipt is confirmed by staff; a door timeout hands guest service to housekeeping. | `app/operations/service.py`, `app/jobs/service.py` | `tests/test_execution_modes.py`; clean-extraction guest receipt. |
| p. 3: “below 20%, logistics below 35%” | Below-minimum robot never starts a new job; 20% delivery is eligible. | `app/domain/robots.py`, `app/domain/hard_rules.py` | Battery matrix in `tests/test_hard_rules.py` and `tests/test_dispatch_engine.py`. |
| p. 3: PMS “accepted”, “completed”, “rejected” | Human handoff reports accepted with a note; completion requires delivery confirmation. | `app/pms/poller.py`, `app/operations/service.py` | PMS tests, Phase 9 end-to-end, seeded feed. |
| p. 3–4: chat, dashboard, fault controls, audit | Staff can request, inspect, fault, recover, and review decisions through one app. | `app/agent/`, `app/operations/`, `app/operations/static/` | HTTP/browser tests and clean-extraction checks. |
| p. 4: “real agent” and “rules in this brief hold” | Model selects guarded tools; deterministic code owns physical and dispatch policy. | `app/agent/runner.py`, `app/agent/tools.py`, `app/domain/hard_rules.py` | Agent/tool tests; live provider validation remains separate and unclaimed. |
| p. 9: “One robot per car” | Reservations, selected car, crossing checks, and uncertain occupancy prevent conflicting riders. | `app/domain/state.py`, `app/orchestrator/lift_ride.py` | Lift queue/orchestrator/guardrail tests; isolated controller verification. |
| p. 10: “Both busy, normal priority” → “Queue it” | Normal delivery waits for an eligible delivery robot. | `app/domain/hard_rules.py`, `app/dispatch/engine.py` | `test_both_delivery_robots_busy_and_normal_priority_queues`, promotion tests. |
| p. 10: “Both busy, urgent” → “Housekeeping” | Urgent delivery with no eligible delivery robot is handed off immediately; busy assignments are not interrupted. | `app/domain/hard_rules.py`, `app/dispatch/engine.py`, `app/dispatch/batch.py` | Urgent shortage matrix, batch receipt, and PMS status tests. |
| p. 10: “Below the battery minimum” → “Not that robot. Urgent goes to housekeeping.” | Normal work waits if no robot qualifies; urgent work goes to housekeeping. Exactly 20% can start. | `app/domain/robots.py`, `app/domain/hard_rules.py` | 19.999/20/20.001% tests, mixed busy/battery cases. |
| p. 10: “Try the other car if you are using both” | Before boarding, a failed car can transfer the same job/wait to a usable alternate car. A healthy but occupied car remains a queue. | `app/operations/lift_routing.py`, `app/orchestrator/lift_ride.py` | `tests/test_lift_routing.py`, lift-queue and failover tests. |
| p. 10: “if neither works: housekeeping for the delivery, maintenance for the lift” | Two unusable cars produce one guest handoff and lift maintenance incidents; no indefinite no-service wait. | `app/operations/lift_routing.py`, `app/domain/state.py` | Both-unavailable direct/workflow tests, clean-extraction fault flow. |
| p. 10: “Robot stuck inside a car” → “Never report the delivery as progressing.” | Guest work and machine recovery separate; cargo and uncertain car reservation remain held. | `app/orchestrator/lift_ride.py`, `app/operations/recovery.py`, `app/operations/service.py` | In-car failure, cancellation/recovery, restart quarantine tests. |
| p. 11: “Do not modify the lift service” | Supplied controller files remain byte-for-byte unchanged; only public endpoints are used. | `atlantic-lift/` unchanged; `app/lifts/client.py` | Baseline/final hash comparison and isolated controller scripts. |
| p. 11–12: “one submission, everything together” and “Design document – 2 to 4 pages” | Archive includes current app, supplied lift, tests, documents, and a readable 2–4 page design PDF. | `tools/package_submission.py`, `tools/build_design_pdf.py` | Archive CRC/hash/content verification and PDF render/page check. |

## Caller And Outcome Trace

`app/agent/tools.py` and `app/dispatch/batch.py` submit chat work; `app/pms/poller.py` submits PMS work. All single delivery requests reach `DispatchEngine.dispatch_guest_delivery()` and `decide_guest_delivery()`. Batch validation creates no live jobs until the list is complete; its commit admits each item and calls `promote_queued_jobs()`, which now returns either assignment or urgent handoff. The PMS outbox records the resulting `accepted` status and note. Agent presentation and dashboard read the committed job and handoff, rather than inferring the outcome from text.

Assigned work enters `OperationsService._run_job_workflow()` and `_move_job_in_car()`. `LiftRoutingCoordinator` observes both controllers. One usable car takes the ride; an occupied healthy car retains its queue; no usable car calls the no-service outcome. Housekeeping takes the guest work and maintenance receives one incident per failed lift. The loaded robot keeps its assignment until staff recovery. `LiftRideOrchestrator` retains an uncertain reservation after boarding or threshold ambiguity, and restart quarantines unfinished physical work.

## Replaced Conflicting Expectations

| Test | Old expectation | Corrected expectation |
| --- | --- | --- |
| `test_both_delivery_robots_busy_and_urgent_priority_queues` | Urgent work remained queued. | One housekeeping handoff, job `with_human`. |
| `test_busy_robots_keep_urgent_work_queued_without_handoff` | Batch receipt said queued. | Receipt says handed off; replay creates no duplicate. |
| `test_busy_delivery_robots_urgent_priority_goes_to_housekeeping` | Despite its name, asserted `queued`. | Asserts actual housekeeping ownership. |
| `test_both_unavailable_waits_then_resumes_same_job` | Two failed cars left an active wait. | No-service handoff and lift fault reports; no false reservation. |
| `test_workflow_remains_active_when_both_cars_are_unavailable` | Workflow waited until a car recovered. | Workflow stops guest progress, hands off, and retains loaded robot ownership. |

## Interpretation And Boundaries

- A busy or faulted delivery robot is not eligible for a new urgent delivery. If another delivery robot qualifies, assign it. Mixed busy/low-battery and faulted/busy pairs are treated as no eligible robot, so urgent guest work goes to housekeeping. Normal work remains queued.
- A healthy car occupied by another robot is temporarily constrained, not unavailable: queue without a lift-fault handoff. When both controllers or staff holds say no car can serve, hand delivery work to housekeeping and report the lift incidents. A robot already entering or occupying a car follows verified recovery instead of automatic rerouting.
- This local submission does not claim physical interlocks, live paid-provider validation, or the optional 15/7-minute completion targets. Those limits remain explicit in `docs/known-gaps.md`.

## Final Release Evidence

Environment: Windows, Python 3.11.15, Node.js v24.14.0. All checks below ran on 4 October 2026 from the workspace root with local deterministic/offline agents; no paid provider was called.

| Command | Result |
| --- | --- |
| `python -m compileall -q app tests` | Exit 0. |
| `python -m unittest discover -s tests -q` | Exit 0; 343 tests passed. |
| `python -m unittest tests.e2e.test_phase9_flows -v` | Exit 0; 4 end-to-end flows passed. |
| `python tools/verify_live_flows.py` | Exit 0; towel delivery, in-car robot fault, and in-car lift fault passed against fresh supplied-controller processes. Evidence: `logs/acceptance/live-flows.json`. |
| `python tools/review_edge_cases.py` | Exit 0; 48/48 cases passed. Evidence: `logs/guardrails-verification-2026-09-21.json`. |

The maintained design PDF has four pages. All four were rendered and inspected for clipping and legibility. The updated decision journal (four pages) and AI-use note (one page) were also rendered and inspected. No supplied-controller file was edited.

## Clean Extraction Acceptance

The candidate archive was independently checked for ZIP integrity, safe paths, required files, manifest coverage and payload hashes, and sidecar hash. It was extracted to a new directory under the user Temp folder. The extracted README's isolated-port instructions started the supplied lift, PMS mock, and operations app with a disposable SQLite database and `HOTEL_AGENT_MODE=offline`. No source-workspace import or paid provider key was used. The candidate's extra `ATLANTIC_LIFT_BASE_URL` setting kept the drill away from an already-running local controller. The drills below used the extracted app's local HTTP controls and a browser; all references belong to disposable databases.

| Scenario | Observed result |
| --- | --- |
| Initial load and chat | Dashboard showed three robots, two lifts, PMS, operating mode, and a healthy connection. Offline chat returned fleet status and created guarded jobs. The headless browser reported no page errors. |
| Guest delivery and receipt | Chat assigned `job_8f378848855b` to Delivery 2. Seeded PMS delivery `job_17f1ec8bde9f` reached room 304, stayed `at_door` until `guest_received`, then became `done`; PMS outbox had no pending status. |
| Busy delivery fleet | With Delivery 1 already assigned and Delivery 2 on `job_8f378848855b`, urgent room-306 `job_024b875e1788` became `with_human` with a housekeeping handoff, not queued. |
| Battery shortage | In a fresh simulation database, both delivery robots were set to 10%. Normal room-307 `job_e75d03126357` queued; urgent room-308 `job_d61774512201` went to housekeeping. After ten simulated minutes, a robot reached exactly 20% and took the queued normal job. |
| Seeded PMS | Advancing the simulation to minute 16 yielded cursor `c_8`, zero pending statuses, and one job each for valid `req_2001`, manual-door `req_2003`, and valid `req_2006`; the repeated `req_2001` made no second job. Invalid requests made no jobs. Individual posted partner status values are covered by the PMS automated tests because the mock's public request endpoint does not expose its status history. |
| Linen run and single-lift outage | Logistics `job_294a081aa129` reached STORE and waited for `Cart loaded`. With Elevator 1 out of service, it selected Elevator 2, reached level-4 SERVICE_ROOM, waited for `Cart unloaded`, and became `done` after confirmation. |
| Robot fault and ordinary recovery | Faulting loaded Delivery 2 on `job_8f378848855b` made housekeeping and maintenance handoffs. The robot retained its load and assignment until a named physical recovery cleared them; guest work stayed with housekeeping until staff marked it received. |
| Both lifts unusable | In a fresh database, both cars were taken out of service before room-309 `job_9b506bea19b1` ran. It became `with_human`; housekeeping took the guest work, maintenance received one incident per car, and the loaded robot remained assigned for recovery. |
| Occupied-car uncertainty and verified recovery | During an in-car fault, Delivery 1 kept active reservation `lift_res_c995d6228d13`; ordinary recovery returned a car-occupancy error. With the controller restored, stopped, and at an open landing, named lift recovery released that reservation, cleared cargo and occupancy, and made the robot available. |
| Restart | Reopening the same disposable database retained the completed room-305 and human room-306 jobs and their handoffs. The still-loaded Delivery 1 was quarantined as blocked, not presented as a free robot or empty car. |
| Phone dashboard | At 390×844, fleet, current/queued/history sections, handoffs, and alert stayed within the 390-pixel page width; browser `scrollWidth` was 390 and there were no JavaScript page errors. The browser screenshot is `logs/acceptance/clean-mobile-390.png`. |

The candidate browser drill found that the chat context displayed zero available robots while the fleet showed two. `app/operations/static/app.js` now reads the dashboard's defined `ready` count; `tools/review_dashboard_sections.cjs` checks the chat figure against the same model.

## Rebuilt Archive Check

The rebuilt ZIP was checked independently: CRC succeeded; all 203 payload paths were unique and safe; all 203 manifest entries matched the extracted bytes; the required application, test, brief, lift, and PDF files were present; and the sidecar matched the ZIP hash. The manifest deliberately excludes itself. A second new extraction started its own lift, PMS, and operations processes on ports 18460–18462 with no provider keys. Browser chat showed three available robots on a fresh database, a fleet-status reply, no JavaScript errors, and no page-wide overflow at 390×844. Two normal deliveries were assigned to separate robots; the next urgent delivery went to housekeeping. Taking both cars out of service moved the assigned deliveries to housekeeping and produced one maintenance handoff per car for each job. The five verification gates above were rerun after the UI fix and all passed. All five supplied-controller files in the workspace match the extracted release bytes and the recorded baseline digest. The finished archive's SHA-256 is in `dist/hotel-robot-operator-1.1.0.zip.sha256` beside the delivered ZIP.

These are offline simulator observations. A physical staff member did not inspect a real car or cargo; recovery confirmations refer only to the simulated controller and robot state. Provider calls, physical interlocks, and submission sending remain outside this verification.
