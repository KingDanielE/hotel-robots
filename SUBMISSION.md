# Submission Contents

Release: `1.1.0`, rebuilt 4 October 2026 after the submission-compliance corrections.

The archive contains the application, supplied lift service, robot simulators, mock PMS, tests, controller observations, and final documents. Start with `README.md`.

## Required Deliverables

- Code: `app/`, `atlantic-lift/`, `tools/`
- Tests: `tests/`
- Lift evidence: `logs/lift-observations/`
- Install and run instructions: `README.md`
- Design document: `docs/design-document.md` and `docs/design-document.pdf`
- Lift findings: `docs/what-we-learned-about-the-lift-controller.md`
- Decision journal: `docs/decision-journal.md` and `docs/decision-journal.pdf`
- AI-use notes: `docs/ai-use.md` and `docs/ai-use.pdf`
- Known gaps: `docs/known-gaps.md`
- Brief compliance and final verification evidence: `docs/submission-compliance-audit.md`
- Guardrail implementation and recovery runbook: `docs/guardrails-implementation-2026-09-22.md`
- Original assignment: `Hotel-Robot-Operator-brief.pdf`

## Verification

```powershell
python -m compileall -q app tests
python -m unittest discover -s tests
python -m unittest tests.e2e.test_phase9_flows -v
python tools\verify_live_flows.py
python tools\review_edge_cases.py
```

`MANIFEST.sha256` records the SHA-256 hash of every submitted file except the manifest itself. The `.zip.sha256` sidecar records the archive hash.
