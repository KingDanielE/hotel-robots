# Phase 7 - Agent Chat

Phase 7 adds a real tool-calling agent while keeping every safety and dispatch rule in deterministic application code.

## Production Model

The selected provider adapter calls its native API: OpenAI Responses, Gemini generateContent, or Claude Messages. OpenAI preserves its pinned default `gpt-5.4-mini-2026-03-17`; Gemini and Claude default to `gemini-3.8-flash` and `claude-sonnet-5`. Models select registered custom functions; the runner executes them against live state and returns each result through the matching provider protocol before asking for the staff-facing answer.

Configuration:

- `HOTEL_AGENT_PROVIDER`: startup selection, `openai`, `gemini`, or `anthropic`; default `openai`
- `OPENAI_API_KEY` / `OPENAI_MODEL`: OpenAI environment key and exact model override
- `GEMINI_API_KEY` / `GEMINI_MODEL`: Gemini environment key and exact model override
- `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL`: Claude environment key and exact model override
- `OPENAI_BASE_URL`: optional validated API base URL for an environment OpenAI key only
- `HOTEL_AGENT_MODE=offline`: explicit deterministic test/demo substitute

The production runtime never silently falls back to keyword parsing when credentials are missing. It returns an actionable configuration error and records the turn.

The integrated setup page changes only the selected provider and model. Each provider key is captured from its named environment variable at startup; the page cannot submit or replace keys. The runner captures a fresh adapter once per turn, isolates history by provider and model version, and never sends a failed provider turn to another provider automatically. Provider errors are fixed safe messages; raw provider bodies and exception strings do not enter chat or audit.

The standalone port 8440 server also reads its own process environment and has no settings endpoints. Its chat endpoint retains its legacy access model; use the integrated server for the protected settings flow.

## Tools

The approved tool layer supports:

- create guest delivery and Logistics jobs
- cancel, change, reprioritize, and complete jobs
- check a job, the fleet, Elevator status, and human handoffs
- escalate work to a hotel team
- report robot and lift faults
- explain a past job decision from live history

All creation and mutation tools call the same dispatcher and job service used by the PMS and operations controls. A prompt cannot bypass room validation, item restrictions, battery thresholds, manual-floor handling, robot-kind rules, or lift exclusivity.

## Grounding And Audit

The system prompt tells the model to use tools for operational facts and to ask one concise question when a required detail is missing. The final answer is generated only after tool results are available.

Every turn records:

- provider and model id, user message, and assistant answer
- tool name, arguments, provider call id, result or error, and timestamps
- state changes declared by the tool

The audit APIs expose all turns or one specific turn, and the operations audit view merges agent turns with manual operator actions.

## Verification

### Short status and expandable details

The operations chat displays a short verified summary followed by a collapsed **View details** panel. The panel shows readable request, job, robot/team, decision, progress, and staff-action facts instead of raw tool JSON. Failures and required staff actions remain visible in the summary. Assignment never implies delivery completion.

`AgentResponse` adds `summary`, `status`, `details`, and `observed_at`; existing `reply`, tool calls, state changes, turn ID, and conversation ID remain available. Each details section has a `title` and `facts` containing plain-text `label`/`value` pairs. Presentation status describes the response outcome, while the actual job state appears in the details. Outcomes include accepted, queued, handed_off, needs_clarification, cancelled, completed, failed, partial, information, and unconfirmed.

The shared presentation formatter uses recorded tool outcomes and the runner's final reconciled facts, including workflow phases for load/unload instructions. It handles multiple actions and errors after successful actions without another model call. Audit turns retain these presentation fields; older persisted turns load with defaults.

Messages show status as checked for that turn, with the observation time inside the panel. Opening details does not refresh status or perform an action. Ask for status again to obtain a fresh observation. Expanded panels, keyboard focus, and reading position survive chat rerenders. Connection failures warn that the outcome is unconfirmed and never automatically resubmit a request.

Focused checks: `python -m unittest tests.test_agent_presentation tests.test_agent_http tests.test_operations_http`. The presentation tests also execute `tools/review_chat_details.cjs` against the actual chat renderer and request handler.

Tests cover the three native provider contracts, exact function-call result round trips, tool safety, live-state status answers, create/change/cancel/complete/escalate flows, fault reporting, audit records, HTTP behavior, and attempted calls to unknown or unsafe tools. Provider tests use scripted transports and incur no API cost. Live provider requests were not made for this release.
