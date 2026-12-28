# Phase 4 - Robot Simulators And Adapters

The simulator layer preserves the two vendors' incompatible APIs and reconciles them only in orchestrator-facing adapters.

## Delivery 1 And Delivery 2

Vendor methods:

```text
goto(waypoint)
status()
pause()
resume()
switch_map(level)
```

Delivery behavior:

- One active map, levels 1-7.
- Exact documented waypoints only: `DOCK`, `KITCHEN`, `ELEV_WAIT`, `ELEV_CAR`, and guest `ROOM_nnn` waypoints.
- Timed movement and battery drain.
- Boarding only from `ELEV_WAIT` with doors open at the physical level.
- Once inside, the only legal outward move is explicit alighting to `ELEV_WAIT`; it cannot drive directly from the car to a room or dock.
- A lift ride changes physical level but not active map.
- Map switching requires an idle robot and relocalizes for up to the configured 15 seconds.
- A wrong map results in `lost`.
- Blocked, stuck, offline, and lost states reject incompatible commands.

## Logistics

Vendor methods:

```text
move_to(point)
where()
board()
alight()
hold(seconds)
```

`where()` returns the documented fields: level, point, busy, charge percentage, and laden state.

Logistics behavior:

- No maps and no relocalization.
- Always retains its known level, including after a ride or navigation fault.
- Ground points: `DOCK`, `STORE`, `LAUNDRY`, `LIFT`.
- Guest-level points: `SERVICE_ROOM`, `LIFT`.
- Cannot enter a room corridor or accept `ROOM_nnn`.
- Cannot move to a route point while still inside a car; it must explicitly alight.
- `hold(seconds)` models staff loading/unloading.
- Its `laden` flag makes the full-car rule observable to the orchestrator.

## Faults And Job Cargo

Both robot types simulate battery, moving, blocked, stuck, offline, and lost states. `RobotService.assign_job()` records the current job and whether goods are aboard. Forced job failure stops the robot in place and deliberately preserves both current job and laden state.

Low battery does not abandon running work; the Phase 2 start thresholds apply only to new jobs.

Delivery robots expose a dedicated dock-charging predicate, state reconciliation, and `advance_dock_charge(elapsed_us)`. A healthy, empty, unassigned robot at the level 1 DOCK can enter CHARGING. Every 60 million eligible microseconds adds one battery point, capped at 100; a partial minute survives pause or departure. Assignment, accepted movement/map commands, Busy, or faults stop charging. Ordinary `tick()` still advances only movement and still drains one point per completed move. Logistics has no automatic recharge.

## Adapters

Common adapters expose status, movement to the lift, board/alight, post-ride reconciliation, and destination travel.

- Delivery post-ride updates physical level and starts map relocalization.
- Logistics post-ride updates level immediately and never switches a map.
- Delivery room strings such as `304` become `ROOM_304`.
- Logistics room destinations remain impossible.

Run verification with:

```powershell
python -m unittest discover -s tests
```
