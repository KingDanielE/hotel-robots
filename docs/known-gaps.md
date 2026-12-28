# Known Gaps

## Physical Elevator 2 Routing

The app selects between both simulated cars and safely transfers preboarding waits to the alternate car. The simulators use shared `ELEV_WAIT`/`ELEV_CAR` or `LIFT` waypoints with an explicit selected-car identity. A real deployment needs surveyed per-car approach paths and physical interlocks. The software does not infer those coordinates from the controller API.

## Persistence Deployment Scope

The operations CLI now uses SQLite for jobs, audit records, PMS cursor/outbox/deduplication, simulator state, simulation time, and reservations. Restart tests include abrupt process exit around commits and remote acknowledgements. Restored in-flight work is quarantined for staff reconciliation. This is a single-process, local database design, not a multi-host dispatcher or an automatically reconciled hardware fleet. Keep the database on a local disk; a copied database is a separate dispatcher and must never control the same real equipment. The standalone legacy agent/PMS demo entry points do not provide the integrated operations runtime's persistence guarantees.

## General Job Deadlines

The system implements the required three-minute wait at a guest door. It does not model requested-by deadlines, SLA breach prediction, or deadline-aware queue ordering. The next step is to add deadline fields to jobs, derive queue urgency from remaining time, and expose breach warnings in dispatch and the dashboard.

## Live Provider Test And Credential Scope

OpenAI, Gemini, and Claude adapters have scripted protocol tests and fake-key browser checks covering tool IDs, result round trips, bounded execution, history separation, and grounded replies without spending money. No live provider API call was made for this work, so real account/model access and live tool behavior remain unverified. Use the setup page with your own account for a small validation request and one status turn.

Environment credentials are captured at startup. Provider and model choices are process-wide and do not survive restart or vary by browser user. The integrated settings and chat routes have loopback, Host, Origin, and token protections, but this is not per-user authentication. The broader operational control/audit surfaces and legacy standalone service are not covered by this protection. A deployed multi-user or LAN installation needs an authentication and secret-management design.

## Controller Inspection Injection

The supplied maintenance API can inject out-of-service but cannot inject the inspection bit. The client blocks inspection from controller reads, and unit tests cover it; the live service cannot exercise that fault path without modifying the supplied black box.

## Physical Recovery And Crossing Interlocks

The maintenance form now records staff extraction and clears a matching simulator reservation only after validation. Ordinary recovery, lift restore, and restart cannot clear uncertain occupancy. Staff identity is an audit field in this local demo, not authenticated authorization. A deployed system still needs authenticated maintenance access and independent occupancy/location evidence.

When neither simulated lift can serve a delivery, housekeeping owns the guest work and maintenance receives the lift incidents. The loaded robot remains unavailable until staff reconcile its cargo. A healthy car temporarily occupied by another robot still uses its lift queue.

Crossing guards run at command, simulator progress, and completion boundaries and reject stale ownership, unsafe telemetry, and heartbeat errors. HTTP register reads are not atomic and cannot guarantee that a real door stays open between reads. Real robot/lift integration requires a physical interlock and a verified safe-stop/extraction procedure. The current simulator is not a certification of those guarantees.

## Agent Responses

The model plans tool calls; operational responses use application templates backed by checked facts. Raw provider prose is retained in the audit. This avoids unsupported claims but limits conversational flexibility. External telemetry is identified as the latest observation, not an atomic or perpetual assertion about the physical world. No paid-provider behavior or paraphrase coverage is claimed.

## Live Controller Timing

The controller simulator keeps real-time passenger traffic while the application advances its own simulation clock. A test run can therefore spend up to the 180-second robot-mode acquisition window waiting for guests. Evaluators should start the lift service before the app and treat a reported safe-door timeout as a simulated controller failure, not a completed delivery.

## Charging simulation limits

The one-point-per-minute delivery dock charging rate is a simulator policy, not a hardware charging specification. A low-battery robot away from the ground-floor DOCK is not automatically recalled; it needs the existing return or recovery path before charging can start. Stopped-app time does not accrue charge.
