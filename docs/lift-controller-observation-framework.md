# Lift Controller Observation Framework

Use this framework to turn the black-box VC-200 lift service into documented, repeatable facts. The goal is not to reverse-engineer private code; it is to prove enough behavior to build a reliable orchestrator and explain the decisions in the final submission.

## Evidence Standard

Every finding should include:

- Date and simulator seed, if known.
- Lift number tested.
- Initial state before the test.
- Exact command sequence.
- Poll interval.
- Observed register/coil values.
- Timing measurements.
- Interpretation.
- Confidence level: `confirmed`, `likely`, or `unresolved`.
- Impact on orchestrator design.

Preferred format:

```text
Finding:
Test:
Initial state:
Commands:
Observed:
Timing:
Conclusion:
Design impact:
Confidence:
```

## Common Test Setup

Start the lift simulator:

```powershell
cd "C:\Users\User\OneDrive\Documents\ChatGPT\Hotel Robots\atlantic-lift"
python server.py
```

Use a clean simulator start where possible. For tests that depend on passenger traffic or failure state, record how that state was created.

Baseline poll set:

| Field | Endpoint | Meaning |
| --- | --- | --- |
| current_floor | `/lift/1/register/0x00` | Floor 0-6 |
| motion | `/lift/1/register/0x01` | 0 idle, 1 up, 2 down |
| door_state | `/lift/1/register/0x02` | 0 closed, 1 opening, 2 open, 3 closing |
| mode_state | `/lift/1/register/0x03` | 0 passenger, 1 grant pending, 2 robot |
| status_flags | `/lift/1/register/0x04` | Fault bits |
| car_position_cm | `/lift/1/register/0x05` | Position above pit datum |
| at_door_zone | `/lift/1/coil/0x08` | 1 when aligned with landing |
| control_enable | `/lift/1/coil/0x20` | Control enabled |

## Timing Documentation

Measure timings with a consistent poll interval, ideally 250-500 ms.

### Timing Matrix

| Behavior | How to test | Start event | Stop event | Record |
| --- | --- | --- | --- | --- |
| Robot-mode grant delay | Enable control, request mode | First accepted `request_mode` write | `mode_state == 2` | Seconds, mode transitions |
| Travel time per floor | In robot mode, call target floor | Car starts moving | `motion == 0` at target | Floors crossed, seconds, cm/s estimate |
| Door opening time | Call a floor and wait arrival | `door_state == 1` | `door_state == 2` | Seconds |
| Door open dwell | Let doors open without hold | `door_state == 2` | `door_state == 3` | Seconds |
| Door closing time | Let doors close | `door_state == 3` | `door_state == 0` | Seconds |
| Door hold extension | Write `door_hold` while open | Hold write | Door starts closing | Extra seconds |
| Out-of-service recovery | Use maintenance endpoint | Fault applied | `status_flags` clears | Seconds |

### Timing Notes To Capture

- Does timing change by floor distance?
- Does passenger traffic delay robot-mode grant?
- Does a door hold reset or only extend the dwell deadline?
- Does release mode affect door timing?
- Does out-of-service interrupt movement immediately?

## Dropped Writes Documentation

Writes return HTTP `202`, but that only proves the HTTP request reached the controller. The controller may silently ignore a bus write.

### Dropped Write Matrix

| Coil | Command | Verification signal | Retry strategy to test |
| --- | --- | --- | --- |
| `0x20 control_enable` | Write 1 | Read coil `0x20 == 1` | Retry until read-back confirms |
| `0x21 request_mode` | Write 1 | `mode_state` becomes 1 or 2 | Retry while still passenger |
| `0x18+n car_call(n)` | Write 1 | target appears through movement/arrival | Retry until car moves or call coil visible |
| `0x22 release_mode` | Write 1 | `mode_state == 0` | Retry until passenger mode |
| `0x23 door_hold` | Write 1 | door remains open longer | Repeat periodically |
| `0x24 heartbeat` | Write 1 | robot mode does not time out | Repeat periodically |

### Dropped Write Findings To Capture

- Approximate observed drop rate.
- Whether drop rate seems consistent across coils.
- Whether rapid repeated writes cause side effects.
- Which commands can be safely retried.
- Which commands require state-based idempotency.

Design rule:

```text
Never treat HTTP 202 as command success. Always verify by polling controller state.
```

## Heartbeat Behavior Documentation

Heartbeat matters only after robot mode is granted.

### Heartbeat Tests

| Test | Setup | Action | Expected observation |
| --- | --- | --- | --- |
| Heartbeat keeps mode | Enter robot mode | Write `0x24` every 5-10 seconds | `mode_state` stays 2 |
| Heartbeat timeout | Enter robot mode | Stop writing heartbeat | Eventually returns to passenger mode |
| Heartbeat before grant | Passenger or pending mode | Write `0x24` | No visible effect |
| Heartbeat during movement | Robot mode, moving | Keep heartbeat loop active | No interruption |

### Heartbeat Fields To Record

- Last heartbeat interval tested.
- Timeout duration observed.
- Mode transition when timeout occurs.
- What happens to pending car calls after timeout.
- Whether doors/motion change immediately on timeout.

Design rule:

```text
Start heartbeat only after robot mode is granted. Stop it only after release is confirmed.
```

## Door State Documentation

Door states are central to safe robot boarding and alighting.

### Door State Matrix

| Value | Name | Robot action allowed? | Notes |
| --- | --- | --- | --- |
| 0 | closed | No | Robot must not board or alight |
| 1 | opening | Usually no | Prepare, optionally send hold |
| 2 | open | Yes, if at correct floor and door zone | Safe crossing window |
| 3 | closing | No | Hold may be too late; wait for next open |

### Safe Door Condition

Treat the door as safe for robot crossing only when all are true:

```text
current_floor == expected_floor
motion == 0
door_state == 2
at_door_zone == 1
status_flags has no out-of-service or inspection bit
app lift reservation is held by this robot
```

### Door Tests

| Test | Action | Record |
| --- | --- | --- |
| Arrival opens doors | Call a floor | Door sequence and timing |
| Door closes naturally | Do nothing after open | Dwell and close timing |
| Door hold while opening | Write `0x23` during state 1 | Whether dwell extends |
| Door hold while open | Write `0x23` during state 2 | Extension duration |
| Door hold while closed | Write `0x23` during state 0 | Any effect |
| Release with door open | Release robot mode during state 2 | Whether mode changes and door remains open |

## Out-Of-Service Behavior Documentation

Out-of-service is triggered through the maintenance endpoint, not the lift bus. The app should expose it in fault controls.

### Fault Tests

| Test | Setup | Action | Record |
| --- | --- | --- | --- |
| OOS while idle | Lift idle | `/maintenance/1/out_of_service` | flags, motion, mode |
| OOS while moving | Lift moving to target | Trigger OOS | stop behavior, target clearing |
| OOS while robot mode pending | request mode | Trigger OOS | mode transition |
| OOS while robot mode held | mode 2 | Trigger OOS | release behavior, flags |
| Restore | OOS active | `/maintenance/1/restore` | flags clear, motion resumes? |
| Timed restore | OOS for N seconds | Wait | actual recovery time |

### Status Flag Interpretation

| Bit/value | Meaning | Orchestrator response |
| --- | --- | --- |
| bit 2 / value 4 | inspection | Do not use lift |
| bit 3 / value 8 | out of service | Do not use lift; escalate |

Design rule:

```text
Before every board, alight, and floor call, re-check status_flags. A lift can fail mid-job.
```

## Implementation Plan

### Step 1 - Create A Probe Script

Build a small script, for example `tools/probe_lift.py`, that can:

- Read all documented registers and coils.
- Write command coils.
- Poll at a configurable interval.
- Timestamp every observation.
- Save output as JSONL or CSV under `logs/lift-observations/`.

Suggested commands:

```text
baseline
request-mode
call-floor --floor 3
hold-door
release-mode
heartbeat-timeout
out-of-service --seconds 10
```

### Step 2 - Add Repeatable Test Scenarios

Implement each scenario as a scripted routine:

1. Clean baseline capture.
2. Robot-mode grant timing.
3. Floor call timing for 0 to 1, 0 to 3, and 3 to 0.
4. Door dwell without hold.
5. Door dwell with hold.
6. Release while doors are open.
7. Heartbeat kept alive.
8. Heartbeat timeout.
9. Out-of-service while idle.
10. Out-of-service while moving.

### Step 3 - Run Each Scenario Multiple Times

Run each scenario at least 3 times.

Record:

- Median timing.
- Fastest timing.
- Slowest timing.
- Any failed or dropped command.
- Any surprising behavior.

For dropped writes, run command-heavy tests enough times to see retries in action.

### Step 4 - Summarize Into Findings

Update `docs/phase-1-lift-controller.md` with:

- Confirmed timings.
- Confirmed dropped-write strategy.
- Heartbeat timeout value.
- Door state safety rule.
- Out-of-service behavior.
- Open questions.

### Step 5 - Convert Findings Into Orchestrator Requirements

Create explicit engineering requirements:

- All lift actions must be state-machine driven.
- All command writes must be retried until state confirms success or timeout.
- Heartbeat must run while robot mode is held.
- Door crossing requires the safe door condition.
- Fault status must be checked before every critical action.
- Release mode must be attempted in cleanup/finally paths.

### Step 6 - Keep Raw Evidence

Keep raw logs for submission support, but do not rely on them as the main explanation. The final document should summarize findings in plain language and cite representative measurements.

Recommended folder structure:

```text
docs/
  phase-1-lift-controller.md
  lift-controller-observation-framework.md
logs/
  lift-observations/
    2026-08-23-baseline.jsonl
    2026-08-23-robot-mode.jsonl
    2026-08-23-door-hold.jsonl
tools/
  probe_lift.py
```
