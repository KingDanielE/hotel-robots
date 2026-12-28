# Main dashboard redesign: implementation handoff

Prepared 29 September 2026 from the current repository. This is a coding plan, not an implemented redesign. Source and existing regression probes were inspected; the running dashboard was not visually reviewed or changed.

## 1. Objective and scope

Make the dashboard answer these questions immediately:

1. Where is each robot, what is it doing, and can it take work?
2. Which jobs are happening now, what stage are they at, and what must staff do next?
3. Which jobs are waiting for a robot?
4. Which jobs failed or were cancelled, and does a robot still require recovery?
5. Which jobs have completed?

Preserve every category of information and every existing action. Reorder and improve presentation without changing dispatch, cancellation, completion, recovery, lift safety, or persistence rules. Retain the current vanilla HTML/CSS/JavaScript frontend and Python standard-library server. No framework migration, package installation, new design system dependency, database migration, or new job-state enum is required.

Use the existing light Atlantic theme, typography stack, neutral panels, and semantic status colours. The design direction is a compact staff operations console. Prioritise legibility, stable positions, explicit labels, and clear next actions.

## 2. Code facts the implementer must preserve

| Area | Current implementation | Consequence |
| --- | --- | --- |
| Dashboard shell | `app/operations/static/index.html` | Fleet appears first, but lifts and operating modes separate it from the single All jobs table. |
| Dashboard rendering | `app/operations/static/app.js` | `renderSnapshot`, `renderIncidents`, `renderRobots`, `renderJobs`, `jobProgress`, and `recoveryProgress` contain existing behaviour to retain. |
| Layout | `app/operations/static/styles.css` | Reuse existing tokens and scope changes so chat, setup, controls, and audit remain usable. |
| Snapshot | `app/operations/service.py: snapshot` | Already supplies robots, jobs, workflows, recovery projections, handoffs, failures, reservations, lift waits, health, PMS, counts, and operating modes. |
| Job fields | `app/jobs/service.py: job_to_dict` | Supplies `cancelled_at`, `cancelled_by`, `parent_job_id`, `cancellation_recovery_id`, timestamps, destinations, and failure reason. |
| Cancellation | `app/jobs/service.py: cancel_job` | Cancellation records metadata and sets the job to `failed`. There is no `cancelled` domain state. |
| Physical recovery | `app/operations/recovery.py`, `app/operations/service.py` | A cancelled request and its robot recovery are separate lifecycles. Recovery may have its own internal job. |
| Robot state | `app/robots/models.py`, `_robot_record` in operations service | Simulator `state` and `dispatch_state` differ. An idle simulator can still be assigned or held for recovery. |
| Job queue | `app/dispatch/engine.py: promote_queued_jobs` | Urgent first, then oldest `created_at`; dispatch still applies robot eligibility. |
| Lift queue | `snapshot.lift_wait_queue` and nested `lift_wait` | Assigned robots waiting for Elevator 1 remain current work. They are not unassigned queued jobs. |
| Existing failures | `_failure_records` in operations service | Includes historical failed jobs and failed workflows; its count is not a count of robots currently needing recovery. |
| Polling | `refreshSnapshot`, `api`, `init` in `app.js` | Single flight, mutation generation, instance/sequence checks, 8-second timeout/stale detection, and a 1.8-second post-poll delay already exist. Preserve them. |

The older `docs/dashboard-job-progress-diagnosis-plan.md` explicitly records a historical diagnosis. Its missing-scheduler and polling findings have since been addressed; do not reimplement them as part of this redesign.

## 3. Page layout

Desktop layout, in DOM and reading order:

```text
Existing navigation | Hotel operations       Last successful update / Refresh
                    | Persistent recovery summary (only when applicable)
                    | Fleet / Current / Queued / Failed-cancelled / Completed counts
                    |
                    | ROBOT FLEET
                    | [Delivery 1]    [Delivery 2]    [Logistics 1]
                    |
                    | CURRENT JOBS                           count
                    | Task + robot + destination + phase + next action
                    |
                    | QUEUED JOBS                            count
                    | Priority + request + destination + queue reason
                    |
                    | FAILED OR CANCELLED JOBS               count
                    | Outcome + reason + recovery status + review action
                    |
                    | COMPLETED JOBS                         count
                    | Outcome + handler + last update + linked return/recovery
                    |
                    | LIFT CONTROLLERS AND THEIR WAIT QUEUES
                    | HUMAN HANDOFFS        | FAILURE RECORDS
                    | SYSTEM HEALTH / PMS / OPERATING TIME
                    | OPERATING MODES (existing form)
```

All four job sections must exist simultaneously. Do not make them mutually exclusive tabs or require the user to change the old Status filter to see queued or completed work. Sections show their own empty states and counts.

Keep the global `#incident-banner` outside the dashboard view so recovery remains visible from chat, controls, setup, and audit. Make it a compact summary with one concise line per affected robot and an action to review that robot. Put the full reason and recovery guidance on the fleet card. Do not repeat several paragraphs above the fleet or allow the banner to cover content.

At 1440x900, target all three compact robot cards and the start of Current jobs in the initial viewport under ordinary conditions. At 1280x800, the fleet must be easy to scan without navigating past lifts or settings. If serious incidents need more room, allow natural page growth rather than truncating warnings or shrinking text.

Use full-width current and queued sections. Place both history sections below them, with independent pagination (10 rows per page by default; 10/25/50 page-size options). Never silently truncate current jobs, recovery incidents, or queued jobs. Keep current work expanded. History headings, counts, and first-page rows are visible by default.

Provide labelled jump links to the four job sections and operational support sections. Counts link to their corresponding sections; use anchors plus deliberate heading focus rather than route changes. A compact fleet summary can say “3 robots · 1 available · 1 working · 1 recovery”. Those categories must come from the same model used for the cards.

## 4. One shared dashboard model

Add pure helpers in `app.js` before the dashboard render functions. Do not scatter slightly different status logic across cards, counts, banners, and tables.

Suggested contracts:

```text
classifyJob(job) -> current | queued | exceptions | completed
deriveRobotIncidents(snapshot) -> incident[]
buildDashboardModel(snapshot) -> {
  jobsById, robotsById, incidents,
  currentJobs, queuedJobs, exceptionJobs, completedJobs,
  counts
}
getJobPresentation(job, model) -> {
  outcomeLabel, outcomeTone, phaseLabel, reason,
  handlerLabel, destinationLabel, recoveryLabel, actions
}
getRobotPresentation(robot, model) -> {
  operationalLabel, tone, currentJob, phaseLabel, incident
}
```

Helpers return data, not HTML or DOM elements. Treat snapshots as immutable. Build indexes once per accepted snapshot and derive all counts before search or pagination. Keep the helpers in the existing script to avoid introducing a new asset-loading contract.

### Exact job grouping rules

Apply these rules in order:

| Condition | Canonical section | Display |
| --- | --- | --- |
| `cancelled_at` is present | Failed or cancelled | **Cancelled**; reason; independent recovery status. |
| `state === 'failed'` | Failed or cancelled | **Failed**; reason; independent recovery status. |
| `state === 'done'` | Completed | **Completed**, or **Closed by staff — robot trip failed** when a failed workflow is recorded. |
| `state === 'queued'` | Queued | **Queued — waiting for an eligible robot**. |
| `state` is `new`, `assigned`, `at_door`, or `with_human` | Current | Specific state and workflow phase; **With housekeeping/front desk** where applicable. |
| Unrecognised/missing state | Current | **Unknown status — review**, neutral/warning treatment; keep the record accessible. |

A job belongs to exactly one canonical section. An incident may reference that job without counting it as another job. Test that the four section counts sum to `snapshot.jobs.length`.

`workflow.status === 'failed'` is an additional outcome flag, not a replacement for the request lifecycle. A `with_human` job stays in Current because staff still owes the service, but visibly says **Robot trip failed · With housekeeping**. A `done` job with a failed trip remains in Completed as a qualified staff closure; never show it as an uncomplicated robot success. Any unresolved physical recovery also stays in the persistent incident summary and robot card.

Use `cancelled_at` as the cancellation discriminator. Do not depend on matching the English text `cancelled:` in `failure_reason`. Do not create a new persisted state to support a UI label.

### Internal jobs and linked lifecycles

Keep `return_to_dock` and `cancellation_recovery` records visible in the appropriate canonical section, with **Internal robot task** and a clickable parent-job reference. Label their progress “Returning to dock” or “Cancellation recovery”. Show a small count breakdown where useful, such as “3 current · 2 service jobs, 1 internal task”.

A successful guest delivery stays completed if its later dock return fails. The failed return appears in Failed or cancelled and the robot gets an active recovery incident. The completed parent displays the linked return problem. Link in both directions using `parent_job_id`, `cancellation_recovery_id`, and recovery projections, not job-name assumptions.

### Sort order and timestamps

- Current: jobs awaiting a permitted staff action first; then jobs requiring review or with a failed trip; then urgent; then oldest creation time. Use job ID as the deterministic final tie-breaker. Do not continuously reorder on phase-age ticks.
- Queued: urgent first, oldest `created_at` next, job ID last. Describe this as display order; robot compatibility can cause later work to start first. Do not claim a guaranteed “next robot job” or ETA.
- Failed/cancelled: records with unresolved linked robot incidents first; then descending cancellation time or `updated_at`, then job ID. A historical job for the same robot is not automatically linked to its new incident.
- Completed: descending `updated_at`, then job ID. The existing snapshot does not expose a dedicated completion timestamp. Label the column **Last updated**, not **Completed at**, and do not pretend these are identical.

Display date as well as time in history. Missing/invalid dates show “Unknown”; never manufacture a time. Workflow age is “since last progress update”, not an arrival estimate or proof of a stall. In simulation mode, identify wall-clock ages explicitly rather than implying simulated elapsed time.

## 5. Robot cards: the primary working surface

Keep robot cards in a stable order (Delivery 1, Delivery 2, Logistics 1 for this fleet). Do not move a card when its status changes. Add an incident border/icon and status text instead.

Each card must show:

- Robot name and kind.
- Large operational status, with a short plain-language phase underneath.
- Level and current point/nearest waypoint, explicitly “Location unknown” if absent.
- Battery percentage and existing gauge; preserve the 20% delivery and 35% logistics low-battery warnings.
- Load: loaded, empty, or unknown where recovery cargo evidence is uncertain.
- Current task link, task description, and destination. Resolve `current_job_id` against the snapshot; also inspect `dispatch_current_job_id` for inconsistencies.
- Assigned lift wait position and priority when present.
- Recovery target/phase, fault reason, and required next action when applicable.
- Secondary simulator state and dispatch state, especially if they disagree. These may be in a labelled details disclosure; do not hide a state discrepancy warning.

Operational status precedence:

1. Retained/uncertain lift occupancy during an incident: **Lift recovery required**.
2. Recovery awaiting cargo, manual intervention, or restart reconciliation: **Staff recovery required**.
3. Cancellation recovery still moving/stabilising: **Recovery in progress — unavailable**.
4. Other current robot fault/held ended assignment: **Recovery required** or **Review required**, with the evidence.
5. Assigned lift waiter: **Waiting for Elevator 1 · #N**.
6. Assigned job: **Working**, with its phase or **Waiting to start**.
7. Charging / low battery / other unavailable dispatch state.
8. **Available** only when dispatch says available, there is no current assignment, recovery, fault, retained occupancy, uncertain crossing, or cargo hold, and telemetry is consistent.

An idle simulator alone must never produce an Available label. A robot can show a battery warning and a recovery status simultaneously. Missing or inconsistent evidence must not be painted as healthy.

## 6. Current and queued job presentation

Retain all existing All jobs fields: job ID, type, destination, priority, handler, status, updated time, and permitted action. Improve the task column with `item_text`/`load_description`, and show Logistics origin and destination with their levels.

Use one shared row renderer across all sections, with section-specific columns only where helpful. Show a primary lifecycle/outcome badge and a separate progress line; do not make staff decode “Assigned” to discover that the robot is waiting for the lift or for loading.

Reuse the existing `jobProgress` phase mappings, but separate job outcome from recovery progress. The original cancelled request should read, for example, **Cancelled** followed by **Robot returning to dock; cargo confirmation pending**. Its internal recovery job should say **Recovery in progress** rather than implying that the recovery job itself was cancelled. Add an explicit `completed` recovery phase label; the current fallback “Cancellation recovery requested” must not describe a completed recovery.

Keep the existing permissions for **Cart loaded**, **Cart unloaded**, and **Guest received**. Extract action selection into a shared helper and preserve backend validation. Never offer these actions for internal tasks. Retain human completion actions for `with_human` jobs without clearing the separate robot recovery alert.

Queued rows show priority, request, creation time, destination, and “Waiting for an eligible robot”. Show a more specific reason only if the backend actually supplies it; do not infer a specific battery or compatibility blocker just from the fleet. `new` belongs in Current as “Awaiting dispatch”, not Queued. A job with `lift_wait` and an assigned robot stays in Current.

Use one search input per history section (job ID, robot/team, destination, description/reason), with labelled result counts such as “Showing 10 of 34”. Failed/cancelled additionally has All / Failed / Cancelled outcome filtering. Search or pagination must never affect recovery visibility, fleet status, or primary totals. Add no filter that silently hides urgent current work.

## 7. Failed/cancelled visibility and recovery behaviour

### Separate job outcome from present recovery need

Every failed or cancelled job remains available in its dedicated section after reload. Active robot recovery is a separate derived condition backed by the latest snapshot. Do not use browser-local dismissal or a toast as the only record of an incident.

Examples:

| Scenario | Visible result |
| --- | --- |
| Cancelled before robot assignment | Cancelled row; “No robot recovery required”; no invented recovery button. |
| Cancelled loaded robot returning to a safe point | Cancelled row + fleet warning + persistent recovery summary; “Recovery in progress”; no premature physical confirmation. |
| Robot reaches safe point with cargo | “Staff recovery required — remove cargo and inspect robot”; physical recovery action. |
| Failed trip, guest request handed to housekeeping | Current job displays trip failure and human handler; robot warning persists. |
| Staff completes that guest request | Qualified closure in Completed; robot warning persists until recovery succeeds. |
| Robot may occupy a lift | Lift extraction action; ordinary recovery unavailable. |
| Recovered robot, old failed job | History stays Failed/Cancelled; no stale current recovery alert solely because of that history. |
| Failure without any associated robot | Failed row with reason and Review job; do not ask staff to recover a nonexistent robot. |

Only label **Recovery completed** if an explicit completed recovery projection supports it. For older ordinary recovery history without a durable completion field in the snapshot, use **No active robot recovery indicated** and expose job/audit details. Do not manufacture a completion time or staff name.

### Derivation and deduplication

Refactor `renderIncidents` into a pure incident derivation plus rendering. Start with its existing checks for current job, failed workflow, unresolved maintenance handoff, robot fault, recovery, and ended assignment still held by the robot. Add joins from `snapshot.cancellation_recoveries` so parent and child remain connected even when the current assignment changes.

Deduplicate cancellation recovery by recovery ID; other active incidents by robot ID plus current assignment generation/job ID. Aggregate robot, job, handoff, and lift evidence into one incident per affected robot. Preserve all reasons in details. The summary count measures affected robots, not duplicate failure records.

Do not let an old `assigned_robot_id` or unrelated old maintenance record attach a historical failed job to a robot's new successful assignment. Use current ownership and matching job/recovery/reservation identifiers. If domain and simulator ownership disagree, display “State mismatch — review” and preserve both identifiers; do not guess a safe confirmation target.

During a normal lift ride, an active reservation is expected and does not alone imply recovery. It selects the lift recovery path only when a recovery/fault incident already exists or occupancy evidence is inconsistent.

### Alert levels and attention

- Red: manual recovery, fault, uncertain lift occupancy, or restart quarantine.
- Amber: automatic cancellation recovery underway, cargo awaiting staff, or review required. Cargo awaiting staff must explicitly say **Action required**.
- Historical failure/cancellation: visible outcome badge and reason in history without permanently claiming the robot is still in danger.

On a newly observed failure/cancellation, show a brief notification with the robot/job and a link to the row. On first load with existing history, summarise counts rather than replaying all old events. Persistent unresolved recovery is always shown on load. Announce newly appearing or materially changing incidents once via a dedicated live region; avoid rereading the whole banner every poll. Use icon, wording, and border as well as colour. No flashing, audio alarm, automatic modal opening, or forced focus change.

### Recovery actions

Reuse the existing endpoints and recovery forms:

- `POST /operations/v1/robots/{id}/recover` with `confirmed`, `note`, `confirmed_by`, `recovery_id` when applicable, `expected_job_id`, and `expected_generation`.
- `POST /operations/v1/robots/{id}/recover-from-lift` with the existing reservation, expected assignment, level, staff identity, note, and three physical confirmations.

The summary's Review action focuses the correct robot card. A lift recovery button opens Fault controls with the selected robot, then focuses the lift recovery heading/form. Keep the existing physical-recovery note/name prompts in the first implementation; replacing them with a richer dialog is optional follow-up work, not a requirement for rearranging the dashboard.

Only show ordinary recovery confirmation when the incident exists, no reservation/inside-lift/uncertain-crossing condition applies, the applicable recovery phase permits it, and no active workflow is known to still be moving. Backend checks remain authoritative.

Capture the reviewed assignment/recovery identity before prompting. If identity changes before submission, refresh and require a new review; do not silently substitute a different job/generation. Apply this to the lift recovery form too: store its reviewed reservation/assignment context instead of silently reading a new assignment at submit. On a server rejection, keep the incident visible, show the reason, and fetch fresh state. Clear the banner only after an accepted snapshot shows the condition resolved.

Do not add “Dismiss recovery”, “Mark robot available”, automatic recovery, automatic retry, or automatic guest-job completion.

## 8. Preserve supporting information

| Existing information/action | New location and required preservation |
| --- | --- |
| Fleet, open-job, handoff, failure counts | Primary derived workload counts plus a labelled system summary retaining the backend's original open-job and failure-record counts. Explain that counts include internal tasks where applicable. |
| System health | Compact header indicator and full summary below job sections; retain invariant errors and degraded state evidence. Do not equate historical failure count with active recovery count. |
| PMS state and operating time | System summary; retain retrying/off/minute status and separate operating time from last-refresh time. |
| Lift state | Existing controller cards below jobs: floor, mode, motion, doors, control, reservation, flags/error, reachability, ordered wait list. |
| Operating modes | Existing form below operational support; retain dirty selection handling and simulation-time button rules. |
| Human handoffs | Same-dashboard section; unresolved first, history accessible through Show more/pagination. Preserve team, reason, job, status, and time. Remove the current silent last-eight-only truncation. |
| Failures | Same-dashboard **Failure records** section; preserve source, severity, reason, job, and timestamp. Avoid labelling all historical records “active”. |
| Job detail | Every job ID remains clickable through `showJobDetail`; existing detail dialog stays available. |
| Chat, audit, controls, setup | Existing navigation and behaviour retained; global recovery summary remains visible. |
| Refresh/disconnection | Persistent text indicating last successful update and delayed/disconnected state. Retain last known records with a stale-data warning. |

Do not rewrite backend `health.status` or `counts.failures` just to make the page green after a recovery. Clarify the existing semantics in labels. A broader health/history API redesign is outside this change.

## 9. Rendering, responsiveness, and accessibility

- Keep `#robot-grid`, `#incident-banner`, `#lift-grid`, `#execution-form`, control form IDs, audit/setup IDs, and detail dialog IDs unless all dependent code/tests are updated together.
- Add `#current-jobs`, `#queued-jobs`, `#exception-jobs`, `#completed-jobs` sections, each with its own heading, count, table body, and empty state. Suggested bodies: `#current-jobs-body`, `#queued-jobs-body`, `#exception-jobs-body`, `#completed-jobs-body`.
- Replace the old `#job-filter`/`#jobs-body` event binding with one delegated handler on a stable job-sections wrapper. Route explicit `data-action` values; a recovery link must not accidentally invoke job detail or completion.
- Keep `renderJobs(jobs)` as a compatibility wrapper if useful, but have it render all four groups using the accepted snapshot's model. Remove obsolete single-table assumptions from probes.
- Do not rebuild focused robot cards, form controls, filters, or pagination on every poll. Use keyed elements and update changed content; at minimum preserve unchanged markup and explicitly restore stable focus when a row moves sections. Preserve typed values, open disclosures, and scroll position.
- Track pending actions by job/robot identity; disable the corresponding action until settled. Refreshing the DOM must not enable a duplicate in-flight action. Read-only polling continues.
- Keep the existing request ordering guards. Never clear all sections on a failed poll. A pending mutation is not success; wait for the server and a fresh snapshot.
- At widths above 1100px, use three fleet columns. Between 761px and 1100px, use two; at 760px and below, use one. Keep DOM order unchanged.
- On narrow screens, use compact stacked rows or a labelled horizontal table scroller; no whole-page horizontal overflow. Preserve all fields and visible actions. Allow job IDs and reasons to wrap.
- Use semantic table headers/captions, `time` elements, one page `h1`, logical section headings, labelled inputs, and visible keyboard focus. Provide at least 44px action targets and verify text contrast.
- Respect reduced motion for jumps and transitions. Do not animate card sorting or repeatedly animate status changes.
- Escape all API-derived strings through `escapeHtml` or set `textContent`. This includes reasons, task descriptions, IDs, staff names, phase labels, and empty-state search text.

## 10. Implementation sequence and completion gates

### Step 1 — Baseline and fixtures

Read the files listed in section 2 plus `tests/test_lift_queue_ui.py`, `tools/review_lift_queue_ui.cjs`, `tools/review_trip_failure_ui.cjs`, and `tools/review_snapshot_order.cjs`. Record baseline test results. Build deterministic synthetic snapshots covering section 11; never manipulate the user's operational database to create UI examples.

Gate: the agent can point to existing fields for every displayed claim and identify any unavailable data explicitly.

### Step 2 — Pure classification and incident helpers

Implement the shared model, precedence rules, indexes, sorting, counts, and action selection. Keep presentation classification separate from dispatch decisions. Add a standard-library Node probe `tools/review_dashboard_sections.cjs` and Python unittest wrapper `tests/test_dashboard_sections_ui.py`, following the existing repository approach.

Gate: fixtures have exhaustive, exclusive grouping; cancellations are not labelled ordinary failures; history alone does not keep a recovered robot critical.

### Step 3 — HTML layout and shared job rendering

Reorganise `index.html` into the specified order, add the four job sections and counts, move lifts/modes below work, and preserve all existing supporting information. Refactor `renderJobs`, `renderSnapshot`, and event delegation to render from one model. Add independent history search/pagination and accessible empty states.

Gate: all existing job fields/actions remain available; each snapshot job appears in exactly one canonical group; lift waiters stay Current.

### Step 4 — Fleet and recovery presentation

Refactor incident generation/rendering; enrich stable robot cards with task, destination, operational state, and next action. Implement recovery-path selection and identity-safe navigation/submission. Add transition announcements without repeatedly announcing unchanged state.

Gate: every active recovery is visible in the summary and correct robot card; completing guest work cannot conceal a held robot; an unresolved incident cannot be dismissed from the browser.

### Step 5 — CSS, responsive behaviour, and interaction continuity

Adjust existing styles with dashboard-scoped classes. Verify desktop priorities, mobile wrapping, focus order, keyboard actions, reduced motion, action pending state, and stale data. Preserve field edits and focus across successive snapshots and job moves.

Gate: fleet and active work occupy the visual priority; long reasons and IDs never obscure actions; polling does not disrupt interaction.

### Step 6 — Regression verification and documentation

Update probes that slice `app.js` by function-name boundaries when helpers move; do not weaken their behavioural assertions to make the redesign pass. Keep their focus on lift order, failed trips, recovery visibility, and response ordering. Extend README dashboard guidance to describe the new sections and distinguish request completion from physical robot recovery.

Gate: tests below pass, browser scenarios are documented, no operational backend behaviour was changed, and no valuable field/action was removed.

Expected production edits: `app/operations/static/index.html`, `app/operations/static/app.js`, `app/operations/static/styles.css`, and README guidance. Expected test edits/additions: the dashboard probe/wrapper and relevant existing UI probes. Python service/domain changes should not be needed; if a truly missing field is discovered, document it and add an additive snapshot projection with API tests rather than inventing data in JavaScript.

## 11. Acceptance test matrix

| Fixture/scenario | Required result |
| --- | --- |
| No jobs, all robots idle and eligible | Three readable fleet cards; all four job sections show meaningful empty states; no recovery warning. |
| One travelling delivery and one loading Logistics job | Current shows phases and destinations; Cart loaded only appears on the eligible Logistics job. |
| Multiple urgent/normal queued jobs | Separate queue, urgent then oldest, matching backend policy without promising execution order. |
| Assigned robot waiting for Elevator 1 | Current row and robot card show queue position/priority; no duplicate in Queued. |
| Guest at door / Logistics at destination | Existing receipt/unload actions remain gated correctly. |
| Queued job cancelled before assignment | Cancelled row; no robot recovery action; counts reconcile. |
| Loaded cancellation stabilising/returning | Original cancelled row and internal current task linked; one incident per robot; no physical confirmation yet. |
| Cancellation awaiting cargo | Clear staff action, cargo state, recovery point, correct physical recovery payload. |
| Manual or restart-quarantined recovery | Persistent warning after reload; no automatic resumption, clearing, or availability claim. |
| Failed workflow with `with_human` job | Current row shows trip failure plus human ownership; physical recovery warning remains. |
| Staff closes that job while robot stays held | Completed contains qualified closure; summary and robot recovery action remain visible. |
| Completed guest task with failed dock return | Guest stays completed; return failure and robot recovery prominent; parent/child links work. |
| Completed recovery with old failed/cancelled job | History retained; no stale warning for a now-eligible robot; completed recovery label is correct. |
| Stuck/offline robot with no job | Robot incident still visible; no made-up job linkage. |
| Retained reservation or uncertain crossing | Only lift recovery route; correct selected robot and reviewed assignment/reservation. |
| Normal healthy lift ride with reservation | No false recovery incident just because reservation exists. |
| Old failed job shares robot ID with a new assignment | Old history does not mark new job as failed or supply its recovery identity. |
| Assignment changes while recovery prompts/form are open | Stale submission rejected or stopped; fresh state shown; never retargeted silently. |
| Same snapshot repeated; then incident changes | No repeated screen-reader alarm or toast; one announcement for meaningful transition. |
| Slow poll, older response, mutation overlap, new server instance | Existing ordering guarantees preserved; no rollback to stale job placement. |
| Connection loss | Last known state retained with visible stale warning; no false “all clear”. |
| More than 50 history records and more than 8 handoffs | All accessible; totals correct; paging/search do not hide incidents or current work. |
| Action double-click and polling during submission | One mutation; pending state survives rendering. |
| Long/malicious task/reason strings | Wrapped readable text; no HTML injection; controls remain usable. |
| Unknown state, missing timestamps, ownership mismatch | Record still visible with honest unknown/review labels. |
| Mobile, keyboard-only, 200% zoom, reduced motion | All sections/actions usable; no lost fields or hidden focus. |

Run from the repository root:

```powershell
node tools/review_dashboard_sections.cjs
node tools/review_lift_queue_ui.cjs
node tools/review_trip_failure_ui.cjs
node tools/review_snapshot_order.cjs
python -m unittest tests.test_dashboard_sections_ui tests.test_lift_queue_ui tests.test_operations_http tests.test_operations_service tests.test_cancellation_recovery tests.test_execution_modes -v
python -m unittest discover -s tests
```

Perform real browser checks at 1440x900, 1280x800, 768x1024, and 390x844 using an isolated fixture/test runtime. Verify clicks, focus, scrolling, modal/form behaviour, and at least two successive status transitions; string assertions alone cannot prove the layout works. Check chat, audit, controls, and agent setup for CSS/event regressions. Save screenshots and concise results with the implementation handoff. Do not run live mutation tools against the user's database for visual QA.

## 12. Definition of done

The user can scan each robot, its current work, queue backlog, failed/cancelled requests, and completed work without using a status filter. Unresolved robot recovery remains prominent until the backend confirms it is resolved. All previously displayed operational data and actions remain accessible. Counts and labels agree across the page, no workflow safety rules change, regression checks pass, and desktop/mobile browser evidence demonstrates the intended priority.
