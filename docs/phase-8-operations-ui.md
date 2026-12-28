# Phase 8 - Operations UI

Phase 8 provides one responsive local application backed by a shared runtime. Release 1.1.0 checkpoints that runtime to SQLite when launched through the operations CLI, discards superseded dashboard responses, and adds verified maintenance extraction controls. See `guardrails-implementation-2026-09-22.md` for the recovery procedure and deployment limits.

## Run

```powershell
python atlantic-lift\server.py
```

In another terminal:

```powershell
python -m app.operations.http_server
```

Open `http://127.0.0.1:8450`.

Set `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `ANTHROPIC_API_KEY` in the operations server's environment before startup. Open **API / Agent setup** to select a provider and one of its recommended models. Select **Custom...** to enter another model ID. The page shows configuration status without accepting credentials.

## Five Surfaces

- Agent chat: live tool-calling staff assistant, tool detail, and configuration errors.
- Operations: all robots, batteries, levels, locations, current jobs, lifts, jobs, handoffs, failures, and PMS feed state.
- Fault controls: robot availability/busy/low-battery/stuck/offline, current-job failure, lift out-of-service/restore, and simulated time.
- Audit: filterable agent turns and operator actions in chronological order.
- API / Agent setup: a provider selector with provider-specific model choices, Custom model entry, and read-only environment credential status. The model suggestions are maintained in `app/agent/provider_factory.py` and do not restrict custom IDs.

Jobs at the door include the required physical completion action: **Guest received** for Delivery and **Cart unloaded** for Logistics.

## Shared Runtime And Shift Runner

`app/operations/runtime.py` creates one state store, robot service, dispatcher, mock PMS, PMS poller, Elevator 1 orchestrator, agent runner, and audit logs. Threaded mutations share the state lock.

Advancing time:

- advances robot simulation
- advances the seeded PMS clock at 60 seconds per PMS minute
- polls every available PMS page and de-duplicates request ids
- promotes queued work
- executes assigned robot workflows
- records room-arrival timers
- after three simulated minutes without guest receipt, attempts a dock return and hands the delivery to housekeeping

Elevator physics remain real-time in the supplied controller. A time-advance request that starts a live ride can therefore remain open while the controller works through passenger traffic.

## HTTP Surface

Read endpoints:

```text
GET /operations/v1/snapshot
GET /operations/v1/jobs/{job_id}
GET /operations/v1/audit
GET /operations/v1/audit/{event_id}
```

Control endpoints:

```text
POST /operations/v1/robots/{robot_id}/state
POST /operations/v1/robots/{robot_id}/fail-current-job
POST /operations/v1/lifts/{lift_id}/out-of-service
POST /operations/v1/lifts/{lift_id}/restore
POST /operations/v1/jobs/{job_id}/complete
POST /operations/v1/time/advance
```

Agent endpoints:

```text
POST /agent/v1/chat
GET  /agent/v1/configuration
POST /agent/v1/configuration/model
POST /agent/v1/configuration/active
GET  /agent/v1/audit
GET  /agent/v1/audit/{turn_id}
```

The setup status returns a process token. Model/provider POSTs and integrated chat require it in `X-Agent-Setup-Token`; setup and chat require a loopback server, local Host, and matching Origin when supplied. Keys are never returned or accepted. Offline mode leaves heuristic chat available. Provider/model choices are process-local; restarting reloads environment keys and model defaults.

## Degraded Operation And Validation

An unreachable lift or PMS poll failure appears in system health and the failures list without taking down the rest of the UI. Controls update simulator and domain state together and run invariant checks after successful mutations.

Automated tests cover snapshots, PMS progression, completion, controller outages, robot/domain synchronization, simulated time, mid-job escalation, static assets, HTTP controls, chat state sharing, combined audit output, setup revision checks, native provider protocols, and key redaction. A fake-environment-key local browser fixture exercises all three providers and scripted fleet status turns without provider charges.
