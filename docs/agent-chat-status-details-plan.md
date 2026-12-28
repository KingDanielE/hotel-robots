# Agent chat: short status and expandable details

Implementation plan — 25 September 2026. Implemented in the shared agent response formatter and operations chat; see `phase-7-agent-chat.md` for the response contract and verification commands.

## Staff experience

Each agent response should lead with one or two short sentences stating the outcome, current status, and any immediate action required from staff. Aim for 30 words or fewer, allowing extra words when necessary to explain a failure or required action accurately.

Below the reply, show a collapsed **View details** disclosure. Treat the requested dropdown as an expandable panel within the message, using the browser's native `details` and `summary` elements.

Illustrative response when assignment is confirmed:

> Your towel delivery to room 304 is assigned to Delivery 1.
>
> ▸ View details

Expanded content should contain the verified request, job reference, current job status, assigned robot or team, decision reason, relevant progress, next action, and status observation time. Omit unavailable fields. For fleet or lift questions, show the relevant equipment and status instead of empty delivery fields.

Examples of other visible replies:

| Verified outcome | Short reply |
| --- | --- |
| Queued | Your delivery to room 304 is queued, waiting for an available robot. |
| Handed to staff | This delivery has been handed to housekeeping because the floor requires manual access. |
| Missing information | Which room should receive the towels? |
| Mixed results | One request was accepted; one needs clarification. See details for each request. |
| Unconfirmed result after connection loss | I couldn't confirm the outcome. Check the job list before submitting again. |

Assignment must not be described as delivery completion. Failures, blocking reasons, and required staff actions must remain visible in the short reply. Use “completed” only when the recorded job state confirms completion.

## Existing implementation

- `app/operations/static/app.js`: `renderChat()` displays the full `reply`, then a disclosure containing raw tool-call JSON. `sendChat()` retains only the reply and tool calls for agent messages.
- `app/operations/static/styles.css`: existing chat and `.tool-disclosure` rules provide the starting point for the panel styling.
- `app/agent/models.py`: `AgentResponse` currently returns `reply`, `turn_id`, `tool_calls`, `state_changes`, and `conversation_id`.
- `app/agent/runner.py`: the final answer is grounded in tool results and a fresh state check. Status answers can append a long description of the wider system. The existing formatter also selects only the latest tool result for many replies.
- Both HTTP surfaces serialize `AgentResponse.to_dict()`, so a shared response contract can serve both without introducing another endpoint.

## Implementation sequence

### 1. Define a structured presentation contract

Add these optional fields to `AgentResponse`, keeping existing fields for compatibility:

- `summary`: the short staff-facing text.
- `status`: a presentation outcome such as `accepted`, `queued`, `handed_off`, `needs_clarification`, `completed`, `failed`, `partial`, `information`, or `unconfirmed`.
- `details`: ordered sections containing plain-text titles and label/value facts; use one section per affected request when necessary.
- `observed_at`: the time at which the supporting status was checked.

Keep request outcome separate from the job's actual state in the details. These presentation labels must not change domain states. Preserve `reply` for existing clients; the updated UI prefers `summary` and falls back to `reply` if the new fields are absent.

Record the presentation fields alongside the existing assistant answer and tool evidence in the audit. Older audit records should remain readable when those fields are absent.

### 2. Build short replies and details from verified facts

Create a shared presentation formatter, for example `app/agent/presentation.py`, and call it from the runner after its final state reconciliation.

- Generate both summary and details from the same reconciled snapshot and recorded tool outcomes. Do not shorten an arbitrary string or rely on unchecked provider prose.
- Cover creation, edits, cancellation, completion, handoffs, fault reports, status checks, explanations, clarification, and errors.
- Account for every action in a turn, including partial success, execution limits, and errors after an action succeeded. Do not summarize only the final tool result.
- If state changes during answer generation, show the latest checked state and identify earlier action results as historical where relevant.
- Scope details to the request; include wider fleet information only when asked for or needed to explain the outcome.
- Include next actions only when supported by recorded workflow state. Do not invent arrival estimates, progress, or recovery instructions.
- Apply the same response shape to early configuration/provider failures and turns with no tool calls. Keep clarification questions visible and omit an empty details panel.

No additional model request is needed to produce this presentation.

### 3. Render the expandable details in chat

Update `sendChat()` to retain `turn_id`, summary, status, details, and observation time. Update `renderChat()` to render the short answer followed by a collapsed **View details** panel with readable labels and values.

- Replace the raw tool JSON disclosure in staff chat with these readable details. Retain technical evidence in the existing audit view.
- Escape all dynamic text through the existing safe rendering helper; never insert model or tool output as HTML.
- Preserve each panel's open/closed state by turn ID when messages are appended or the feed rerenders.
- Keep keyboard operation, visible focus, adequate contrast, and narrow-screen wrapping. Scope new CSS so the current broad `.chat-message span` and `p` rules do not distort detail fields.
- Avoid forcing the feed to the bottom while staff are reading an expanded earlier response.
- Show a brief “Checking your request…” state while waiting. A transport error must not imply that a backend action was rolled back, and must not automatically resubmit a potentially successful request.

### 4. Define how status ages

For the first version, each message is a record of the status checked for that turn. Show **Status checked at [time]** inside the panel. Expanding a message must not run tools or repeat the request. Further status questions obtain a fresh answer through the existing agent flow.

Automatically updating old chat replies is outside this change; it would require separate rules for polling, message history, and reconciling multiple jobs.

### 5. Verify and document

Add focused formatter and runner coverage for assigned, queued, handed-off, rejected, clarification, cancelled, completed, status-only, and failed outcomes. Include multi-action partial success, state changes during generation, missing fields, and provider failure after successful actions.

Extend both chat HTTP test suites to verify the new fields, consistent summary/detail facts, retained legacy fields, and audit linkage. Retain the existing grounding and guardrail checks.

Verify the browser behavior for default collapse, keyboard expansion, preservation of open panels after another message, safe text rendering, mobile layout, and connection failures. Use the existing JavaScript regression approach where practical and inspect the rendered UI manually.

Run the focused agent/HTTP checks during implementation, then `python -m unittest discover -s tests` as the regression gate. Update `docs/phase-7-agent-chat.md` to describe the response contract and staff interaction.

## Acceptance criteria

- Staff can understand the request outcome and any immediate action without expanding the message.
- Details open inline and show readable, relevant facts rather than raw JSON.
- Summary and details agree with the same verified state, including partial failures and state changes during generation.
- The interface never confuses accepted or assigned work with completed work.
- Existing clients and older audit records remain usable.
- Opening details causes no operational action, and later messages do not unexpectedly close an open panel.
- The implementation fits the existing standard-library backend and plain JavaScript frontend without adding a UI framework or model round trip.
