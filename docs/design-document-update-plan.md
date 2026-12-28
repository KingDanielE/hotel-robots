# Design Document Update Plan

## Goal

Bring `docs/design-document.md` and its generated `docs/design-document.pdf` into agreement with the current application and the design-document requirements in `Hotel-Robot-Operator-brief.pdf`. The submitted PDF must remain 2–4 pages.

## Required coverage

The final document must explain: (1) the architecture and why it has that shape; (2) the state machine for one lift ride; (3) a PMS request's path to a delivered towel; (4) how the two robot types share one system; (5) the agent architecture and why it was chosen; (6) the failure modes designed for; and (7) the decisions the team is least sure about.

## Work

1. **Verify the current behavior before rewriting.** Use `README.md` as the operator-facing summary, then check the implementation in `app/operations/lift_routing.py`, `app/domain/state.py`, the dispatch rules, robot adapters, and charging logic. Cross-check `docs/known-gaps.md` and the lift/controller observations. Identify claims in the design document that no longer match the code. Avoid copying claims from older phase documents without checking them.
2. **Update the architecture and PMS flow.** Describe the two lift clients and routing coordinator, the distinct job queue and per-car lift wait queues, and the persistence and restart boundaries. In the towel walkthrough, show that urgent work waits for an eligible robot when the fleet is busy; a busy fleet alone does not cause a housekeeping handoff. Keep the human receipt step and PMS status/outbox behavior.
3. **Rewrite the ride state machine as one representative routed ride.** Start with car selection and durable queue admission; cover robot-mode acquisition, repeated telemetry checks, boarding, travel, relocalization for a delivery robot, alighting, and release. State when a safe preboarding failure can transfer the same wait to the other car. Explain why uncertain occupancy retains its original reservation and requires staff recovery. Preserve the distinction between controller write acknowledgement and observed controller state.
4. **Refresh the robot and agent sections.** Explain the delivery robot's per-floor maps, dock charging eligibility and simulated one-point-per-minute rate, and the Logistics cart's fixed route points and floor tags. Check model IDs and provider behavior against the runtime; explain why tools enforce deterministic operational rules and model prose is checked against fresh facts.
5. **Make failure modes and uncertain decisions explicit.** Cover lift outage and failover, both cars unavailable, stale reads/commands, interrupted work and restart quarantine, robot faults, delivery timeout, and human extraction. Name the least-certain design choices and their tradeoffs, especially shared simulated approach waypoints for both cars, HTTP checks without a physical interlock, single-process SQLite ownership, and scripted rather than live provider validation. Separate implemented behavior from deployment limitations.
6. **Remove stale statements throughout.** Search for assertions such as “Elevator 1 only,” “no failover,” “urgent housekeeping handoff when busy,” and “automatic Elevator 2 selection outside the MVP.” Check all release-specific claims against the current code and README. Keep the Markdown concise enough to fit the PDF page limit.
7. **Regenerate and inspect the PDF.** Run `python tools/build_design_pdf.py` in a Python environment with ReportLab. The builder currently inserts page breaks for `Elevator 1 Ride State Machine` and `Agent Architecture`; update those heading checks if headings change. Confirm the PDF has 2–4 pages, render every page, and inspect for clipped text, broken tables, and awkward page breaks. Compare extracted PDF text with the revised Markdown to ensure the submission copy is current.

## Acceptance checks

- Every brief requirement above has a clear passage in the design document, including reasons for architecture and agent choices and named uncertain decisions.
- No claim in either document contradicts the current README or implementation on lift routing, urgent queues, or charging.
- The Markdown and PDF describe the same release and behavior; the PDF is readable and 2–4 pages.
- `SUBMISSION.md` still points to the correct deliverables. Update `MANIFEST.sha256` and any submission archive or hash sidecar only when preparing a new final package.
