# Hotel Robot Operator

Release `1.1.0`

Hotel Atlantic staff use this local app to dispatch three simulated robots, supervise both elevators, process a mocked PMS feed, hand work to hotel teams, and inspect an audit trail.

## Requirements And Installation

- Windows, macOS, or Linux
- Python 3.10 or newer. The submission was verified with Python 3.11.15.
- Node.js for the JavaScript regression probe in the full test suite; verified with Node.js v24.14.0. The application itself does not need Node. An older minimum version has not been established.
- An OpenAI, Google Gemini, or Anthropic API key for live agent chat. The dashboard works without one.

The application and tests use the Python standard library. There is no package-install or frontend-build step. From a clean checkout, verify Python and run the tests:

```powershell
python --version
node --version
python -m unittest discover -s tests
```

## Start From A Clean Checkout

Open three terminals in the repository root.

Terminal 1 starts the supplied lift service:

```powershell
python atlantic-lift\server.py
```

Terminal 2 starts the PMS partner API:

```powershell
python -m app.pms.http_server --seconds-per-minute 3600 --failure-rate 0 --timeout-rate 0
```

Terminal 3 starts the app. Set the key for the provider you intend to use before starting it; the dashboard also runs without a key:

```powershell
python -m app.operations.http_server
```

Open **API / Agent setup** to select the chat provider and one of its recommended models. Select **Custom...** to enter another model ID, then choose **Apply model**. The page shows whether the selected provider's environment credential was present at startup. It never accepts API keys.

Supply credentials in the process environment before startup. Only the selected provider's key is required; you may set keys for several providers and switch between them in the page. Changing a key requires restarting the application. Never commit keys to this repository. For example:

PowerShell with the OpenAI agent:

```powershell
$env:OPENAI_API_KEY = "<your OpenAI key>"
# Or set $env:ANTHROPIC_API_KEY = "<your Claude key>"
# Or set $env:GEMINI_API_KEY = "<your Gemini key>"
python -m app.operations.http_server
```

PowerShell without an API key, using the deterministic demo agent:

```powershell
$env:HOTEL_AGENT_MODE = "offline"
python -m app.operations.http_server
```

On macOS or Linux, run the same services in separate terminals. Set the selected provider's key in the operations-app terminal before starting it:

```bash
python3 atlantic-lift/server.py
python3 -m app.pms.http_server --seconds-per-minute 3600 --failure-rate 0 --timeout-rate 0
OPENAI_API_KEY='<your OpenAI key>' python3 -m app.operations.http_server
```

Use `export HOTEL_AGENT_MODE=offline` for the deterministic demo.

Open `http://127.0.0.1:8450`.

If the default ports are in use, choose three free loopback ports. For example, start the lift with `python atlantic-lift\server.py --port 18420`, then the PMS with `python -m app.pms.http_server --port 18430 --seconds-per-minute 3600 --failure-rate 0 --timeout-rate 0`. In the operations terminal set `$env:ATLANTIC_LIFT_BASE_URL = "http://127.0.0.1:18420"` and `$env:PMS_BASE_URL = "http://127.0.0.1:18430"`, then run `python -m app.operations.http_server --port 18450`. Open `http://127.0.0.1:18450`. These overrides let a clean extraction run beside another local instance without commanding its lift.

### Reading the dashboard

The fleet cards show each robot's operational status, task, location, battery, load, and lift wait. The four job sections are always visible: **Current**, **Queued**, **Failed or cancelled**, and **Completed**. The workload counts link to those sections. Assigned robots waiting for either elevator remain in Current; Queued lists requests still waiting for an eligible robot. Failed/cancelled and completed history have separate search and page controls. Internal dock return and cancellation recovery jobs remain visible and link to their parent requests.

A job's outcome and a robot's physical recovery are separate. A failed robot trip handed to housekeeping remains in Current until staff completes the guest request; that closure then appears in Completed with the trip failure noted. A robot still needing inspection stays on its fleet card and in the recovery summary across all views until the backend reports it resolved. Use **Review robot** to inspect its next action. A retained or uncertain lift reservation requires the lift recovery form in Fault controls. Historical failure records do not by themselves mean a robot still needs recovery. The system summary below the jobs keeps backend health, open-job counts (including internal tasks), failure-record count, PMS status, and operating time.

The operations app defaults to **Real time** and **Begin next queued task** on a fresh database. Dashboard **Operating modes** lets staff choose real time or manual simulation time, and whether a robot takes eligible queued work after completion or returns to its dock first. These settings are saved with the database. Use `--time-mode realtime --completion-mode next_task` to explicitly select them at startup.

In real time, the scheduler starts eligible jobs automatically, advances the operational clock from elapsed time, and polls the PMS. Robot movement is paced in real seconds. Guest receipt and cart loading/unloading remain staff confirmations. A free eligible robot takes queued work automatically; a robot returning to dock becomes eligible after arrival. With no queued work, next-task mode leaves the robot available at its current location.

Delivery 1 and Delivery 2 recharge while empty, unassigned, healthy, and safely parked at the ground-floor DOCK. The simulated rate is one battery percentage point per eligible minute, shown in whole-point steps; a pre-existing fractional battery value is preserved. At exactly 20% they may take queued delivery work, which interrupts charging. The **Low battery** fault control sets 10% once, then dock charging can raise it. Real-time charging uses observed operational time; simulation charging advances only when staff advances simulation time. Stopping the app does not add charge. Robots away from DOCK do not automatically return for charging. Logistics does not recharge automatically.

### Robot and elevator waiting order

New robot work enters one priority queue. Urgent queued jobs are considered before waiting normal jobs when a compatible robot becomes free; busy robots are never interrupted. A normal delivery waits when no delivery robot qualifies. An urgent delivery goes to housekeeping immediately when neither delivery robot qualifies, including when both are busy or below 20% battery. Exactly 20% qualifies if the robot is otherwise available. Within each priority class, original admission order is retained. Delivery and Logistics jobs still use compatible robots.

Assigned robots use durable per-car elevator queues. Elevator 1 is preferred when healthy; Elevator 2 is used when the selected car is unavailable. Urgent lift waits go first within a car, followed by original lift enqueue sequence. A safe preboarding failure can transfer the same wait request, job, cargo, and robot to the other car. A healthy car that is temporarily occupied keeps its waiters queued. If neither elevator can serve the route, the delivery goes to housekeeping and maintenance receives the lift fault. The loaded robot remains unavailable until staff reconcile its cargo. A fault after boarding or an uncertain crossing keeps the original reservation for verified recovery.

Urgency never takes the car from its active robot. A retained reservation, including one awaiting verified extraction after a failed ride, blocks every waiter until it is safely released. Waiting for a healthy occupied lift leaves the job assigned to its robot. The lift wait queue is separate from the queue for jobs that have no robot. A continuous stream of urgent work can delay normal lift work indefinitely; when urgent work clears, the oldest valid normal waiter goes next.

Lift wait requests, original sequences, route transfers, priority changes, grants, and releases are checkpointed and recorded in the audit. On restart, saved waiting requests are quarantined for staff reconciliation rather than resumed automatically. Uncertain occupied-car reservations remain locked until verified recovery. An explicit lift fault report places a routing hold on that car; use Restore after verifying the controller to clear it.

Simulation mode advances the application clock through **Fault controls**. It starts assigned work on a time step and accelerates simulated robot movement; the supplied lift controller still runs on real time. Switch clock modes after active robot workflows settle. Completion policy changes apply to subsequent task completions.

The seeded PMS demo clock is separate from automatic operational time: real-time polling reads requests already exposed by the partner, without advancing its test clock. Use simulation time steps to expose subsequent timed seed requests. Dock returns are internal jobs linked to the completed task, with their own progress and maintenance failures. Successful delivery remains completed even if the empty return fails.

The dashboard stays available when the key or lift service is missing. Live chat is disabled until its selected provider is configured. An unreachable lift appears as a fault instead of crashing the page.

The startup order matters. The PMS and lift services must be listening before you advance simulated time. The dashboard still loads when either service is unavailable and reports the fault.

The operations CLI persists state in `data/operations.sqlite3`. Restarting with the same database preserves jobs, PMS deduplication/outbox/cursor, reservations, robot state, simulation time, and recorded audit history. A process lease permits one dispatcher per database. Interrupted assignments are quarantined for staff reconciliation; restarting never proves a car is empty. Use `--database path/to/operations.sqlite3` to choose the database. Unit-test runtimes are ephemeral unless given `database_path` or `HOTEL_STATE_DB`.

## Environment Variables And Models

| Variable | Required | Purpose |
| --- | --- | --- |
| `HOTEL_AGENT_PROVIDER` | No | Startup selection: `openai` (default), `gemini`, or `anthropic`. Invalid values fail startup. |
| `OPENAI_API_KEY` | For OpenAI chat | OpenAI API key. |
| `OPENAI_MODEL` | No | Exact model id. Default: `gpt-5.4-mini-2026-03-17`. |
| `OPENAI_BASE_URL` | No | OpenAI Responses API base URL. Default: `https://api.openai.com/v1`. HTTPS is required except explicit loopback HTTP for local tests. |
| `GEMINI_API_KEY` | For Gemini chat | Google Gemini API key. `GOOGLE_API_KEY` is not an alias in this app. |
| `GEMINI_MODEL` | No | Exact Gemini model ID; default `gemini-3.8-flash`. |
| `ANTHROPIC_API_KEY` | For Claude chat | Anthropic API key. |
| `ANTHROPIC_MODEL` | No | Exact Claude model ID; default `claude-sonnet-5`. |
| `HOTEL_AGENT_MODE` | No | Set to `offline` only for the test/demo keyword substitute. Production leaves this unset. |
| `HOTEL_STATE_DB` | No | Durable SQLite path. CLI default: `data/operations.sqlite3`; `--database` overrides it. |
| `OPERATIONS_UI_VERBOSE` | No | Set a value to print operations HTTP requests. |
| `AGENT_CHAT_VERBOSE` | No | Set a value to print requests when running the standalone agent HTTP service. |
| `PMS_VERBOSE` | No | Set a value to print PMS HTTP requests. |
| `PMS_BASE_URL` / `PMS_TIMEOUT_S` | No | PMS HTTP endpoint and request timeout. Defaults: `http://127.0.0.1:8430`, `0.75` seconds. |
| `ATLANTIC_LIFT_HOST` / `ATLANTIC_LIFT_PORT` / `ATLANTIC_LIFT_SEED` | No | Supplied controller-service settings. Defaults: `127.0.0.1`, `8420`, seed `7`. |
| `ATLANTIC_LIFT_BASE_URL` | No | Operations app's controller endpoint for both cars. Default: `http://127.0.0.1:8420`; set it to an isolated local lift service when the default port is occupied. |
| `ATLANTIC_LIFT_VERBOSE` | No | Set a value to print supplied lift-controller HTTP requests. |

| Model or mode | Version string | Purpose |
| --- | --- | --- |
| OpenAI Responses model | `gpt-5.4-mini-2026-03-17` | Production staff chat planning and grounded replies. Override with `OPENAI_MODEL`. |
| Google Gemini | `gemini-3.8-flash` | Native generateContent tool calling. Override with `GEMINI_MODEL` or the UI. |
| Claude (Anthropic) | `claude-sonnet-5` | Native Messages tool calling. Override with `ANTHROPIC_MODEL` or the UI. |
| Offline heuristic | `offline-heuristic-test-only` | Deterministic local demonstration and automated tests; it is not an AI model. |
| OpenAI Codex | Exact model/version ID not recorded for earlier development sessions | Repository inspection, implementation, tests, and documentation. Codex is not a product dependency; the missing historical ID cannot be recovered from this repository. |

The agent supports up to four tool-result rounds per turn and keeps the last 12 conversation messages for each provider/model version. The selected provider never falls back to another provider. Keys are read from `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `ANTHROPIC_API_KEY` at process startup and are never accepted through the browser or stored in SQLite, browser storage, files, or audit logs. Provider and model choices are process-wide and reset on restart; model environment variables provide startup defaults. This local feature has no per-user accounts; keep the integrated server on loopback. API calls cost money under the provider account. Dashboard and fault-control actions do not call a model.

The integrated chat API requires a token from `GET /agent/v1/configuration` in the `X-Agent-Setup-Token` header on `POST /agent/v1/chat`. The legacy standalone service on port 8440 reads environment configuration in its own process and has no settings UI.

## Main Flows

### Run The Seeded PMS Feed

Open **Fault controls** and advance simulation time. The app drives the PMS test clock at 60 simulated seconds per PMS minute over HTTP. It polls all available pages, de-duplicates `req_2001`, retries PMS outages, assigns accepted jobs, and posts status updates. Delivery item text is accepted only for the documented sealed stock packs (towels, toothbrush/toiletries kits, still water, chargers, pillows, or linen); unknown or bulk loads receive a clarification or front-desk handoff.

- `+1m` exposes the request at `t=0`.
- Advance to minute 3 for the invalid `3??` request.
- Advance through minute 16 for the complete seed set and duplicate.

Expected outcomes: towels to `304` accepted, `3??` rejected, room `218` handed to housekeeping because of its manual landing door, `714` rejected, “the usual” rejected for clarification, linens to `611` accepted, ice bucket rejected, and the repeated `req_2001` ignored.

Select **Simulation time** before using these seeded-feed time controls. If either elevator is running, assigned jobs execute when time advances; in **Real time**, eligible assignments execute automatically. If neither elevator can serve a delivery, housekeeping takes the guest work while the loaded robot awaits staff recovery. A crossing or robot fault still requires verified recovery.

### Raise A Delivery In Chat

Try: `Send two sealed bath towels to room 304.` The agent calls the delivery tool. The deterministic dispatcher checks the room, item, battery, priority, manual-door floor, and robot availability before it creates anything.

For several tasks, paste a numbered or bulleted list. The agent submits the whole list as one batch so urgent items are considered before normal items. For offline demo mode, use one delivery or Logistics command per line, for example:

```text
1. Send sealed towels to room 304
2. Urgent deliver still water to room 305
3. Move fresh linens from STORE to SERVICE_ROOM on level 4
```

The reply lists an outcome for every item. Missing details block the whole list and prompt a clarification; explicitly unsupported items are rejected while valid items can proceed. If the batch exhausts the eligible delivery fleet, remaining urgent deliveries are handed to housekeeping and remaining normal deliveries are queued. A browser retry of an unconfirmed list reuses its message ID and receipt, so it cannot create the same batch twice. Legacy API clients should send a stable `client_message_id` with each retry; without it, separate HTTP retries cannot be deduplicated.

When a robot reaches the room, click **Guest received** in the jobs table. If nobody clicks it within three simulated minutes, the app attempts to return the robot to the dock and hands the delivery to housekeeping.

Cancelling an assigned job ends the guest request but keeps its robot and any cargo assigned to a separate recovery. An empty robot returns to the level 1 dock and becomes available after it arrives. A loaded Delivery robot returns to the dock; a loaded Logistics robot returns to its recorded loading point, or a validated same-level service point if that origin cannot be used. Loaded or uncertain cargo keeps the robot unavailable until staff records a named physical recovery with the current recovery ID, job ID, assignment generation, and a note. The dashboard shows this recovery even after the original job is marked cancelled. A recovery lift ride joins the normal-priority queue. A safety fault or uncertain lift crossing requires maintenance recovery; restarting the app quarantines unfinished recovery instead of replaying motion.

### Run A Linen Job

Try: `Move fresh linens from STORE to the SERVICE_ROOM on level 4.` The logistics robot moves to the origin and waits. Click **Cart loaded**, then it uses an available elevator and waits at the destination. Click **Cart unloaded** to complete it.

### Break Something

Use **Fault controls** to set a robot stuck or offline, force its current job to fail, or take a lift out of service. A safe waiting robot uses a usable alternate elevator; if neither car can serve a delivery, housekeeping takes the guest work and maintenance receives the lift fault. A robot that may still occupy a car keeps that car's reservation locked. Cargo remains with the robot until staff confirm physical recovery.

After a failure, ask the agent `What's happening and why?` It reads current jobs, robots, lifts, handoffs, and recorded failure reasons through a controlled tool.

For a retained car, open **Fault controls > Maintenance: lift recovery**. After staff extraction, record the robot level (lift floor + 1), staff name, recovery note, and the three confirmations. The service checks the matching assignment/reservation, stopped workflow, maintenance handoff, stationary car, open door, and landing before clearing simulator occupancy. An ordinary **Confirm physical recovery** cannot clear an occupied or uncertain car. Guest work remains with housekeeping after machine recovery.

## Architecture

- `app/domain`: jobs, robots, rooms, numbering conversions, handoffs, reservations, and invariants.
- `app/pms`: timed PMS mock, HTTP boundary, poller, de-duplication, and retrying status outbox.
- `app/robots`: two delivery simulators, one logistics simulator, and vendor-neutral adapters.
- `app/lifts`: verified VC-200 client, safe-door reads, write retries, robot mode, heartbeat, and cleanup.
- `app/orchestrator`: per-car ride state machine and crossing safety.
- `app/operations/lift_routing.py`: car selection, staff holds, safe fallback, and wait resumption.
- `app/dispatch`: deterministic assignment, queue promotion, and human escalation.
- `app/agent`: Responses API agent, controlled tools, and per-turn audit.
- `app/operations`: shared runtime, shift simulation, HTTP API, dashboard, controls, and combined audit.
- `app/persistence.py`: SQLite checkpoints, unique PMS inbox, atomic page processing, process lease, and rollback on failed commits.

The model cannot write backend state directly. It selects registered functions; those functions call the same deterministic services used by the PMS worker and dashboard. Hard safety and dispatch rules remain in Python.

Operational answers are rendered from tool results and freshly checked state. Unchecked provider prose is kept in the audit as `provider_message`; a state change during generation produces a current-state fallback. This favors verifiable status over free-form wording.

The [guardrail implementation report](docs/guardrails-implementation-2026-09-22.md) records the fixes and acceptance evidence. Run `python tools/review_edge_cases.py` for the 48-case review gate; Node.js is needed for its JavaScript response-order test and for that portion of the full test suite.

## Verification

Run all unit, boundary, concurrency, API-contract, and HTTP tests:

```powershell
python -m unittest discover -s tests
```

Run only the evaluator-facing Phase 9 flows:

```powershell
python -m unittest tests.e2e.test_phase9_flows -v
```

Build the final archive and SHA-256 manifest:

```powershell
python tools\package_submission.py
```

Run a live ride smoke test against an isolated supplied lift service, selecting either car:

```powershell
python tools\smoke_orchestrator.py --lift 1 --base-url http://127.0.0.1:8421
python tools\smoke_orchestrator.py --lift 2 --base-url http://127.0.0.1:8421
python tools\smoke_lift_failover.py --base-url http://127.0.0.1:8421
```

Start that isolated service with `python atlantic-lift\server.py --port 8421`. The ride smoke restores its selected car and requests robot mode. The failover smoke temporarily takes Elevator 1 out of service, checks that Elevator 2 completes the same job in a temporary database, then restores Elevator 1. Do not point these tools at an active operations service. Passenger traffic can delay robot-mode acquisition.

Phase 1 probes:

```powershell
python tools\probe_lift.py baseline --lift 1
python tools\probe_lift.py travel-timing --lift 1 --floor 3
```

## PMS Service

The operations app connects to the PMS mock through its HTTP API. Run the service before starting the operations app:

```powershell
python -m app.pms.http_server --seconds-per-minute 3600 --failure-rate 0 --timeout-rate 0
```

It listens on `http://127.0.0.1:8430`. The command above leaves clock advancement to the dashboard and disables random failures. Omit those flags to exercise automatic time and transient failures.

## Current Scope And Ordering

Both elevators are orchestrated. The simulator uses car-specific identity around shared lift waypoints; a physical deployment needs configured paths and independent interlocks for each car. Job deadlines beyond the required three-minute guest-door timeout are not implemented. See `docs/known-gaps.md` before evaluation.

## Project Documents

- `docs/design-document.md`
- `docs/design-document.pdf`
- `docs/what-we-learned-about-the-lift-controller.md`
- `docs/decision-journal.md`
- `docs/ai-use.md`
- `docs/known-gaps.md`
- `docs/phase-1-lift-controller.md` through `docs/phase-9-end-to-end.md`

The original files under `atlantic-lift/` remain unchanged.
