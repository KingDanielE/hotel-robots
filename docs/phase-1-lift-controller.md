# Phase 1 - Lift Controller

Phase 1 is complete for Elevator 1. It includes a controller client, repeatable black-box probes, raw observations, measured findings, and the lift-ride state machine.

## Run The Service

```powershell
python atlantic-lift\server.py
```

Default URL: `http://127.0.0.1:8420`.

## Client

`app/lifts/client.py` provides typed snapshots, documented register/coil access, verified control enable, retrying mode acquisition, confirmed release, a heartbeat context manager, safe floor calls, strict door safety checks, repeated door hold, and maintenance controls.

```python
from app.lifts import LiftClient

lift = LiftClient("1")
with lift.robot_mode_session() as car:
    car.wait_for_safe_door(0)
    # Board and confirm robot-inside state.
    car.wait_for_safe_door(3)
    # Reconcile robot level/map, then alight.
# Release is attempted even if the body raises.
```

The client never treats HTTP `202` as command success.

## Probe

`tools/probe_lift.py` supports:

```text
baseline
mode-grant
travel-timing
door-timing
door-hold
dropped-writes
heartbeat-timeout
out-of-service
```

Example:

```powershell
python tools\probe_lift.py travel-timing --floor 3 `
  --output logs\lift-observations\travel.jsonl
```

## Key Results

- Robot-mode acquisition: 5.719 s.
- Floor 0 to 3: 7.250 s from first observed motion to arrival.
- Door opening: 1.578 s.
- Natural dwell: 24.875 s.
- Door closing: 1.546 s.
- Repeated late holds: 31.984 s total open time.
- Heartbeat watchdog: 120.141 s.
- Five of 40 single writes visibly dropped.
- Out-of-service stops the car between floors without leaving robot mode; restore resumes motion.

See `docs/what-we-learned-about-the-lift-controller.md` for evidence, caveats, and the full state machine.
