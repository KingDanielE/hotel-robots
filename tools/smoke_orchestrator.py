#!/usr/bin/env python3
"""Run one isolated real-controller delivery ride on a selected car."""

from __future__ import annotations

import json
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.dispatch import DispatchEngine, GuestDeliveryRequest
from app.domain.constants import JobSource
from app.domain.state import SystemState
from app.lifts import LiftClient
from app.orchestrator import LiftRideOrchestrator, LiftRideRequest
from app.robots import RobotService


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lift', choices=('1', '2'), default='1')
    parser.add_argument('--base-url', default='http://127.0.0.1:8420')
    args = parser.parse_args()
    state = SystemState()
    robots = RobotService()
    dispatch = DispatchEngine(state, robots)
    lift = LiftClient(args.lift, base_url=args.base_url)
    lift.restore()
    # Reset a prior interrupted manual test without assuming the initial mode.
    lift.release_robot_mode()
    created = dispatch.dispatch_guest_delivery(
        GuestDeliveryRequest(source=JobSource.CHAT, room="101", item_text="sealed toothbrush kit")
    )
    orchestrator = LiftRideOrchestrator(
        state=state,
        robot_service=robots,
        lift_clients={args.lift: lift},
        door_hold_s=0.75,
    )
    result = orchestrator.run_ride(
        LiftRideRequest(
            job_id=created.job_id,
            robot_id=created.robot_id,
            lift_id=args.lift,
            pickup_floor=0,
            destination_floor=1,
            destination_level=2,
            final_destination="101",
        )
    )
    final = lift.snapshot()
    payload = {
        "success": result.success,
        "failure_reason": result.failure_reason,
        "reservation_active": state.lift_reservations[result.reservation_id].active,
        "job_state": state.jobs[created.job_id].state.value,
        "robot": robots.get(created.robot_id).robot_status().to_dict(),
        "lift": {
            "floor": final.current_floor,
            "mode": final.mode_state.name.lower(),
            "control_enabled": final.control_enabled,
            "door": final.door_state.name.lower(),
        },
        "events": [event.name for event in result.events],
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    if not result.success or payload["reservation_active"] or payload["lift"]["mode"] != "passenger":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
