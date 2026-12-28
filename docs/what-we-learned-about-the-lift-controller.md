# What We Learned About The Lift Controller

This is black-box evidence gathered from Elevator 1 of the provided VC-200 service. Tests used only the documented HTTP register, coil, and maintenance endpoints. The simulator implementation was not used as the source for timing or behavior claims.

## Test Context

- Date: 2026-08-24
- Seed: 7
- Controller: Elevator 1
- Probe: `tools/probe_lift.py`
- Evidence: JSONL files in `logs/lift-observations/`
- Poll interval: normally 100-250 ms

A snapshot is a short sequence of HTTP reads, not an atomic controller transaction. Timings include polling resolution.

## Baseline

A clean start produced floor 0, idle motion, closed doors, passenger mode, no status flags, position 0 cm, door-zone true, and control disabled. Passenger traffic means the application cannot assume that baseline later.

## Confirmed Measurements

| Behavior | Measured result | Evidence file |
| --- | ---: | --- |
| Clean robot-mode acquisition | 5.719 s end to end | `2026-08-24-mode-grant.jsonl` |
| Floor 0 to 3, first observed motion to arrival | 7.250 s | `2026-08-24-travel-0-to-3-clean.jsonl` |
| Floor 0 to 3, command start to safe open door | 10.484 s | `2026-08-24-travel-0-to-3-clean.jsonl` |
| Door opening after arrival | 1.578 s | `2026-08-24-travel-0-to-3-clean.jsonl` |
| Natural open-door dwell | 24.875 s | `2026-08-24-door-timing-clean.jsonl` |
| Door closing | 1.546 s | `2026-08-24-door-timing-clean.jsonl` |
| Dwell with late repeated hold writes | 31.984 s | `2026-08-24-door-hold-clean.jsonl` |
| Closing after final hold-write window | 9.984 s | `2026-08-24-door-hold-clean.jsonl` |
| Heartbeat watchdog after robot-mode grant | 120.141 s | `2026-08-24-heartbeat-timeout-clean.jsonl` |

The motion test first observed the car at about 30 cm, so 7.250 seconds is observation-to-arrival, not sub-scan physical precision.

## Robot Mode

Reliable acquisition is:

1. Write `1` to `0x20 control_enable`.
2. Read `0x20` until it confirms `1`.
3. Write `1` to `0x21 request_mode`.
4. Poll `0x03` through grant-pending to robot mode.
5. Start heartbeat only after `mode_state == 2`.

The clean sequence took 5.719 seconds. Passenger activity can delay the grant because the car must become idle, closed, and empty. A later end-to-end smoke run exceeded 90 seconds before granting mode while passenger calls were active, so the app uses an honest waiting state and a 180-second acquisition timeout.

## Floor Calls And Arrival

In robot mode, press `car_call(floor) = 0x18 + floor`. Floor 3 is `0x1B`.

A call may be retried until its coil or motion is observed, but retries must stop after acceptance. Continued writes at arrival can create a new call after the first is served and reopen the doors.

`current_floor` alone is unsafe. During the out-of-service test it still read floor 0 while the car was about 48 cm above the landing and `at_door_zone` was 0. Safe crossing requires:

```text
current_floor == expected_floor
motion == 0
door_state == 2
at_door_zone == 1
inspection and out-of-service flags are clear
the application reservation belongs to this robot
```

## Dropped Writes

HTTP `202` confirms only receipt by the endpoint. In 40 single `control_enable` toggle trials, five writes left the readable coil unchanged: 12.5% in this small sample. This proves silent loss but is not a precise long-run rate.

Consequences:

- Verify `control_enable` by read-back.
- Verify request/release through `mode_state`.
- Verify floor calls through the call coil, motion, or safe arrival.
- Repeat `door_hold` during threshold crossing.
- Send heartbeat frequently enough to tolerate dropped writes.

Momentary command coils read back as 0, so their effects are verified indirectly.

## Doors

Observed states matched the map: 0 closed, 1 opening, 2 open, 3 closing. Robots cross only in state 2 with the full safe-door condition.

Natural dwell was 24.875 seconds and closing took 1.546 seconds. In the hold test, writes ran for two seconds beginning 20 seconds after opening. Closing began 9.984 seconds after that window, for 31.984 seconds total open time. Late holds therefore extend/reset the deadline by about 10 seconds. Individual-write behavior remains unclaimed because writes can drop.

Floor 2's hand-operated landing swing door is invisible to the controller. `door_state == 2` does not prove that a person opened it, so unattended delivery robots are not dispatched to floor 2.

## Heartbeat

After a confirmed grant, the probe sent no more heartbeats. Passenger mode returned 120.141 seconds later. `control_enable` remained 1, and a deferred passenger call began opening the door.

Send heartbeat every five seconds while robot mode is held. Treat loss of robot mode as a ride failure, and never use the watchdog as normal cleanup.

## Out Of Service Mid-Ride

The probe called floor 6 and injected out-of-service after upward motion began.

- `status_flags` changed to 8.
- Motion stopped between floors with doors closed and door-zone false.
- Robot mode and control-enable remained active.
- Restore cleared the flag and upward motion resumed immediately.

This is a hazardous pause, not cancellation. The orchestrator must stop reporting progress, prevent crossing, notify maintenance, and start the delivery recovery path. Inspection could not be injected through the provided maintenance API, but its documented bit is treated as equally blocking.

## Reliable Ride State Machine

1. Reserve one named car for one robot/job.
2. Check blocking flags.
3. Enable control and verify it.
4. Request robot mode and wait for the grant.
5. Start heartbeat.
6. Call pickup, stopping retries after acceptance.
7. Wait for the full safe-door condition.
8. Hold the door, board, and confirm robot-inside state.
9. Re-check flags and call the destination.
10. Wait for the full safe-door condition.
11. Delivery switches map and finishes relocalizing; Logistics does not.
12. Hold the door, alight, and confirm robot-outside state.
13. Release and confirm passenger mode.
14. Stop heartbeat, disable control best-effort, and release the app reservation when the car is known to be clear.

Controller cleanup attempts a mode release after every exception, including acquisition failure during context-manager entry. The application reservation is deliberately retained when the robot reports itself inside, or when it reached a ride/alight state and occupancy cannot be proved clear.

## Deliberately Unclaimed

- Elevator 2 parity: Phase 1 required one lift; Elevator 2 is stretch scope.
- Exact long-run write-loss probability: the 40-write sample proves loss only.
- Injected inspection behavior: no maintenance endpoint exposes it.
- One isolated door-hold write: the operational repeated-hold strategy was tested instead.
