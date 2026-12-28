# Decision Journal Update Plan

## Target

Bring `docs/decision-journal.md` into line with the decision-journal instruction in `Hotel-Robot-Operator-brief.pdf`: one rough, chronological line per non-obvious decision stating what was chosen, what was rejected, and why. Preserve the record of earlier choices, including choices later superseded. Do not imply that a retrospective entry was written at the time of the decision.

## Method

1. **Inventory and verify the existing entries.** Read each line against the relevant implementation, tests, observation logs, and dated plans. Split lines that combine independent decisions. Keep a dated choice as historical evidence when it was true at the time, even if the current product differs. Do not invent a rejected alternative or a decision date where the record does not establish one.
2. **Use one consistent line form.** Write each entry as `- YYYY-MM-DD: Chose [decision]; rejected [alternative]; because [reason].` Keep each entry to one decision and one line. Where the original evidence gives a choice and reason but no documented rejected option, research the dated source first; if it remains unknown, say `rejected alternative not recorded` rather than guessing.
3. **Mark superseded choices without erasing chronology.** Keep the earlier 2026-09-07 urgent-housekeeping entry and the 2026-09-07/10 Elevator 1-only entries, but add a short `superseded by [later date]` cross-reference. Do the same for the 2026-09-07 `OPENAI_MODEL`-only override decision, because the current setup page also permits model selection. The later entry must state the replacement choice, rejected alternative, and reason.
4. **Add the missing later decisions.** Verify dates from dated plans, logs, tests, or file history before dating them. Cover at least:
   - Keep urgent work in the compatible-robot queue when the fleet is busy, with urgent-first and admission-order rules, instead of handing it to housekeeping solely for lack of a free robot.
   - Use durable per-car lift waits and one coordinator that prefers Elevator 1, can select Elevator 2, and transfers only a safely preboarding wait; keep an assigned job waiting if both cars are unavailable instead of inventing a failure or human handoff.
   - Retain the original car reservation after boarding or uncertain occupancy, and quarantine restored lift waits instead of replaying interrupted physical commands.
   - Charge only an eligible empty delivery robot at the ground-floor dock at one point per eligible minute; allow an assignment at exactly 20%; do not accrue charge while the app is stopped or charge Logistics automatically.
   - Distinguish current, queued, failed/cancelled, and completed work in the dashboard; retain recovery visibility after a guest-job outcome when the robot still needs staff action.
   - Record any newer operating-mode or provider-setting decision that is non-obvious and not already represented, after checking its implementation date and rationale.
5. **Separate decision time from documentation time.** For choices reconstructed now, append an entry dated when it is documented with `Retrospective:` and, if evidence supports it, state the earlier implementation date in the line. Do not backdate a new line merely to make the journal look contemporaneous. An introductory sentence may explain that retrospective entries were added during the 2026-10-04 review.
6. **Check completeness and accuracy.** Compare the journal with `README.md`, `docs/design-document.md`, `docs/known-gaps.md`, the source code, and dated decision evidence. Ensure every current decision named above has a chosen option, rejected option, and reason; superseded entries are clearly historical; entries remain in chronological documentation order; and no line presents an unverified inference as a past fact.

## Acceptance

- Every line records one decision and explicitly gives its choice, rejected alternative (or says it was not recorded), and reason.
- Historical entries remain visible, with later entries showing how the policy changed.
- Later routing, queueing, charging, recovery, and dashboard decisions are represented with honest dates.
- The journal reads as a rough chronological record rather than a polished retrospective narrative.
