# Notes On AI Use

## Tools And Models

- OpenAI Codex assisted with repository inspection, implementation, tests, and documentation. Exact model/version IDs for earlier Codex development sessions were not recorded; Codex is not a product dependency.
- The application supports OpenAI Responses (`gpt-5.4-mini-2026-03-17` by default), Google Gemini generateContent (`gemini-3.8-flash`), and Anthropic Claude Messages (`claude-sonnet-5`) for live staff chat. The selected provider and model are explicit.
- `offline-heuristic-test-only` is a deterministic test and demo adapter, not an AI model.

## What AI Did

Codex inspected the brief and repository, probed the lift through its public API, helped implement the agent and operational safeguards, wrote tests, and reviewed the UI. Later work covered batch task intake, priority and lift queues, Elevator 2 fallback, the dashboard redesign, and delivery dock charging. On 4 October it updated the README, design document and PDF, lift-findings PDF, decision journal, and these notes. A later brief-compliance review corrected urgent delivery shortage and two-lift outage policy across code, tests, and release documentation, then rebuilt the submission archive.

## Errors Caught And Corrected

AI output was checked against code, controller reads, tests, or browser state. Examples:

- Early tests released a car after a destination failure; the one-robot rule requires retaining its reservation while occupancy is uncertain.
- The first agent layer was a keyword parser; the brief required a real tool-calling model, so the production path was replaced.
- Cancellation cleared cargo without a physical unload; the robot now keeps goods until staff confirms recovery.
- A 25-second mode timeout passed a clean-car test but failed against passenger traffic; a live smoke run led to a 180-second acquisition window.
- Concurrent PMS callbacks could post `accepted` after `completed`; an HTTP regression exposed the race and led to a serialized, ranked outbox.
- Earlier AI-assisted design and decision notes still said Elevator 1 was the only routed car and urgent work went to housekeeping when robots were busy. Current routing and dispatch code contradicted both claims; the documents were corrected.
- The subsequent submission audit found that the newer urgent-queue and both-lifts-unavailable waiting policies contradicted the assignment brief. Those policies, conflicting tests, and current guidance were corrected; the superseded historical decisions remain visible in the journal.

## Output Accepted Unchanged

`docs/design-document-update-plan.md` and `docs/decision-journal-update-plan.md` were accepted without text edits after comparison with the brief and current code. That was safe because they were reviewable plans, not executable changes or test results. Exact file-level provenance for any earlier generated code accepted unchanged was not recorded, so no code is claimed here.

## Checks And Limits

The September edge-case review reproduced 15 failures across eight gaps, then checked fixes with interleaving, restart, database-failure, HTTP, browser, and supplied-controller tests. Later batch, lift-queue, charging, and brief-compliance work has focused test files; the dashboard review recorded desktop, tablet, and phone browser checks in `docs/dashboard-redesign-qa/`. The release verification commands and clean-extraction evidence are recorded in `docs/submission-compliance-audit.md`.

Provider setup was checked with scripted transports and fake keys, including one browser status turn per provider. No paid live-provider call was made; account-specific access and live-model behavior remain unverified. The simulator checks are not physical lift certification. Keys were kept out of repository files. Exact implementation dates for retrospective decision-journal entries remain unverified.
