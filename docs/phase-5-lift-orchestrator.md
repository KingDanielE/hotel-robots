# Phase 5 - Lift Orchestrator

Phase 5 connects the domain state, robot adapters, and verified VC-200 client into the Elevator 1 ride state machine.

## Implemented

- `app/orchestrator/lift_ride.py`: validation, reservation, boarding, travel, relocalization, alighting, and failure handling.
- `app/lifts/client.py`: controller reads/writes, verified control ownership, robot-mode session, heartbeat, safe-door checks, retries, and release.
- `app/domain/state.py`: an atomic shared lift reservation lock.
- `app/orchestrator/errors.py`: distinct lift and robot ride failures.

## Ride Sequence

`LiftRideOrchestrator.run_ride()` performs the following sequence:

1. Validate the job, robot, physical pickup level, lift floors, and destination robot level.
2. Reserve Elevator 1 atomically. A second robot cannot pass the check while the reservation is being inserted.
3. Verify that the lift is not out of service, in inspection, or reporting a failure.
4. Move the robot to its lift-wait waypoint.
5. Enable controller ownership, request robot mode, verify the grant, and start the five-second heartbeat.
6. Call the pickup floor, wait for a safe open door, hold the door, board, and verify that the robot reports itself inside.
7. Call the destination floor and wait for a safe open door.
8. Switch maps and relocalize a delivery robot; Logistics needs neither operation.
9. Re-read the destination door after relocalization, hold it, alight, and verify that the robot is outside.
10. Release robot mode, confirm passenger mode, disable control, and release the application reservation.
11. Move to the requested final waypoint. A delivery job becomes `at_door` only after room arrival.

The safe-door predicate requires the expected floor, idle motion, open door, door-zone true, robot mode, control enabled, and no blocking status flag.

## Timing And Dropped Writes

The client never treats HTTP acceptance as controller success. It reads back control ownership, polls mode transitions, repeats an unobserved floor call, and uses repeated heartbeat and door-hold writes.

The heartbeat runs only after mode grant and covers boarding, travel, relocalization, and alighting. The acquisition timeout is 180 seconds because live passenger traffic can delay a grant across several stops. If acquisition fails while entering the context manager, entry performs its own release attempt; Python would otherwise skip context-manager exit.

## Failure Ownership

- An interrupted guest delivery goes to housekeeping.
- A robot or lift fault creates maintenance work with the relevant identifiers and reason.
- A failure before boarding releases the reservation.
- If the robot reports `inside_lift`, or the reservation reached `riding`/`alighting` and occupancy is uncertain, the reservation remains active. Maintenance must reconcile the car before another robot may use it.
- Cargo and physical robot position are retained after a failure; the application does not invent an unload or teleport.

## Verification

The orchestrator unit tests cover delivery and Logistics rides, map relocalization, unsafe doors, bad numbering, pre-existing reservations, out-of-service and inspection flags, robot faults, mode cleanup, and uncertain occupancy.

`tools/smoke_orchestrator.py` exercises the real supplied controller. The latest live run completed the full ride, returned the controller to passenger mode with control disabled, left the robot at room 101 on robot level 2, and left no active reservation.

Run:

```powershell
python -m unittest discover -s tests
python tools\smoke_orchestrator.py
```
