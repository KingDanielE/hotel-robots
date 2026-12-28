#!/usr/bin/env python3
"""Repeatable black-box probes for the provided VC-200 lift service.

Examples (run from the repository root):

    python tools/probe_lift.py baseline
    python tools/probe_lift.py mode-grant --output logs/lift-observations/mode.jsonl
    python tools/probe_lift.py door-timing --floor 1
    python tools/probe_lift.py dropped-writes --trials 30
    python tools/probe_lift.py heartbeat-timeout
    python tools/probe_lift.py out-of-service --floor 6
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from app.lifts import (  # noqa: E402
    COIL_CAR_CALL_BASE,
    COIL_CONTROL_ENABLE,
    DoorState,
    LiftClient,
    ModeState,
    Motion,
)


class ObservationLog:
    def __init__(self, output: Path | None, scenario: str) -> None:
        self.output = output
        self.scenario = scenario
        self.started = time.monotonic()
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: str, **data: object) -> dict:
        row = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_s": round(time.monotonic() - self.started, 3),
            "scenario": self.scenario,
            "event": event,
            **data,
        }
        line = json.dumps(row, sort_keys=True)
        print(line, flush=True)
        if self.output:
            with self.output.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        return row


def record_snapshot(log: ObservationLog, client: LiftClient, event: str) -> dict:
    return log.record(event, snapshot=client.snapshot().to_dict())


def wait_until(client: LiftClient, predicate, *, timeout_s: float, poll_s: float = 0.1):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        snapshot = client.snapshot()
        if predicate(snapshot):
            return snapshot
        time.sleep(poll_s)
    raise TimeoutError(f"condition not observed within {timeout_s:.1f}s")


def probe_baseline(client: LiftClient, log: ObservationLog, _args: argparse.Namespace) -> None:
    log.record("health", response=client.health())
    record_snapshot(log, client, "baseline")


def probe_mode_grant(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    record_snapshot(log, client, "before")
    started = time.monotonic()
    snapshot = client.request_robot_mode(timeout_s=args.timeout)
    log.record("robot_mode_granted", duration_s=round(time.monotonic() - started, 3), snapshot=snapshot.to_dict())
    client.release_robot_mode()
    record_snapshot(log, client, "released")


def probe_door_timing(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    with client.robot_mode_session(acquire_timeout_s=args.timeout):
        started = time.monotonic()
        safe = client.wait_for_safe_door(args.floor, timeout_s=args.timeout)
        open_at = time.monotonic()
        log.record(
            "door_open",
            travel_and_open_s=round(open_at - started, 3),
            snapshot=safe.to_dict(),
        )
        closing = wait_until(
            client,
            lambda sample: sample.door_state == DoorState.CLOSING,
            timeout_s=45.0,
            poll_s=0.1,
        )
        log.record(
            "door_closing",
            natural_open_dwell_s=round(time.monotonic() - open_at, 3),
            snapshot=closing.to_dict(),
        )
        closed_started = time.monotonic()
        closed = wait_until(
            client,
            lambda sample: sample.door_state == DoorState.CLOSED,
            timeout_s=10.0,
            poll_s=0.1,
        )
        log.record(
            "door_closed",
            closing_transit_s=round(time.monotonic() - closed_started, 3),
            snapshot=closed.to_dict(),
        )


def probe_travel_timing(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    with client.robot_mode_session(acquire_timeout_s=args.timeout):
        command_at = time.monotonic()
        next_write_at = 0.0
        motion_started_at = None
        while time.monotonic() - command_at < args.timeout:
            snapshot = client.snapshot()
            if snapshot.motion != Motion.IDLE:
                motion_started_at = time.monotonic()
                log.record(
                    "motion_started",
                    command_to_motion_s=round(motion_started_at - command_at, 3),
                    snapshot=snapshot.to_dict(),
                )
                break
            now = time.monotonic()
            call_observed = client.read_coil(COIL_CAR_CALL_BASE + args.floor) == 1
            if not call_observed and now >= next_write_at:
                client.call_floor(args.floor)
                next_write_at = now + 1.0
            time.sleep(0.1)
        if motion_started_at is None:
            raise TimeoutError("lift motion did not start")

        arrived = wait_until(
            client,
            lambda sample: sample.current_floor == args.floor and sample.motion == Motion.IDLE,
            timeout_s=args.timeout,
            poll_s=0.1,
        )
        arrived_at = time.monotonic()
        log.record(
            "arrived",
            motion_time_s=round(arrived_at - motion_started_at, 3),
            snapshot=arrived.to_dict(),
        )
        opened = wait_until(
            client,
            lambda sample: sample.safe_to_cross(args.floor),
            timeout_s=10.0,
            poll_s=0.1,
        )
        log.record(
            "door_open",
            opening_transit_s=round(time.monotonic() - arrived_at, 3),
            command_to_safe_open_s=round(time.monotonic() - command_at, 3),
            snapshot=opened.to_dict(),
        )


def probe_door_hold(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    with client.robot_mode_session(acquire_timeout_s=args.timeout):
        safe = client.wait_for_safe_door(args.floor, timeout_s=args.timeout)
        open_at = time.monotonic()
        log.record("door_open", snapshot=safe.to_dict())
        time.sleep(args.hold_after)
        before_hold = time.monotonic()
        client.hold_door_for(args.hold_write_duration, repeat_interval_s=0.5)
        hold_finished = time.monotonic()
        log.record(
            "door_hold_writes_finished",
            seconds_after_open=round(before_hold - open_at, 3),
            write_duration_s=round(hold_finished - before_hold, 3),
        )
        closing = wait_until(
            client,
            lambda sample: sample.door_state == DoorState.CLOSING,
            timeout_s=50.0,
            poll_s=0.1,
        )
        log.record(
            "door_closing",
            open_dwell_with_hold_s=round(time.monotonic() - open_at, 3),
            seconds_after_last_hold_window=round(time.monotonic() - hold_finished, 3),
            snapshot=closing.to_dict(),
        )


def probe_dropped_writes(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    # Toggle the readable level coil. Each trial uses one write followed by a
    # wait longer than one controller scan, so an unchanged value is observable
    # evidence of a silently dropped write.
    dropped = 0
    current = client.read_coil(COIL_CONTROL_ENABLE)
    for trial in range(1, args.trials + 1):
        target = 0 if current else 1
        client.write_coil(COIL_CONTROL_ENABLE, target)
        time.sleep(args.scan_wait)
        observed = client.read_coil(COIL_CONTROL_ENABLE)
        was_dropped = observed != target
        if was_dropped:
            dropped += 1
        log.record(
            "control_enable_write",
            trial=trial,
            target=target,
            observed=observed,
            dropped=was_dropped,
        )
        while observed != target:
            client.write_coil(COIL_CONTROL_ENABLE, target)
            time.sleep(args.scan_wait)
            observed = client.read_coil(COIL_CONTROL_ENABLE)
        current = observed
    if current:
        while client.read_coil(COIL_CONTROL_ENABLE):
            client.write_coil(COIL_CONTROL_ENABLE, 0)
            time.sleep(args.scan_wait)
    log.record(
        "summary",
        trials=args.trials,
        dropped=dropped,
        observed_drop_rate=round(dropped / args.trials, 4),
    )


def probe_heartbeat_timeout(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    granted = client.request_robot_mode(timeout_s=args.timeout)
    started = time.monotonic()
    log.record("robot_mode_granted_no_more_heartbeats", snapshot=granted.to_dict())
    try:
        passenger = wait_until(
            client,
            lambda sample: sample.mode_state == ModeState.PASSENGER,
            timeout_s=args.heartbeat_wait,
            poll_s=0.25,
        )
        log.record(
            "heartbeat_watchdog_released_mode",
            timeout_s=round(time.monotonic() - started, 3),
            snapshot=passenger.to_dict(),
        )
    finally:
        if client.snapshot().mode_state != ModeState.PASSENGER:
            client.release_robot_mode()


def probe_out_of_service(client: LiftClient, log: ObservationLog, args: argparse.Namespace) -> None:
    client.request_robot_mode(timeout_s=args.timeout)
    try:
        client.call_floor(args.floor)
        moving = wait_until(
            client,
            lambda sample: sample.motion != Motion.IDLE,
            timeout_s=10.0,
            poll_s=0.1,
        )
        log.record("moving_before_fault", snapshot=moving.to_dict())
        client.take_out_of_service(args.oos_seconds)
        faulted = wait_until(
            client,
            lambda sample: sample.has_blocking_fault,
            timeout_s=3.0,
            poll_s=0.1,
        )
        log.record("out_of_service_applied", snapshot=faulted.to_dict())
        time.sleep(0.5)
        record_snapshot(log, client, "out_of_service_settled")
        client.restore()
        restored = wait_until(
            client,
            lambda sample: not sample.has_blocking_fault,
            timeout_s=3.0,
            poll_s=0.1,
        )
        log.record("restored", snapshot=restored.to_dict())
        resumed = wait_until(
            client,
            lambda sample: sample.motion != Motion.IDLE,
            timeout_s=3.0,
            poll_s=0.1,
        )
        log.record("motion_resumed_after_restore", snapshot=resumed.to_dict())
    finally:
        try:
            client.restore()
            client.release_robot_mode()
        except Exception as exc:
            log.record("cleanup_error", error=str(exc))


SCENARIOS = {
    "baseline": probe_baseline,
    "mode-grant": probe_mode_grant,
    "door-timing": probe_door_timing,
    "door-hold": probe_door_hold,
    "dropped-writes": probe_dropped_writes,
    "heartbeat-timeout": probe_heartbeat_timeout,
    "out-of-service": probe_out_of_service,
    "travel-timing": probe_travel_timing,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=sorted(SCENARIOS))
    parser.add_argument("--base-url", default="http://127.0.0.1:8420")
    parser.add_argument("--lift", choices=("1", "2"), default="1")
    parser.add_argument("--floor", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--trials", type=int, default=30)
    parser.add_argument("--scan-wait", type=float, default=0.35)
    parser.add_argument("--hold-after", type=float, default=20.0)
    parser.add_argument("--hold-write-duration", type=float, default=2.0)
    parser.add_argument("--heartbeat-wait", type=float, default=140.0)
    parser.add_argument("--oos-seconds", type=float, default=5.0)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    client = LiftClient(args.lift, base_url=args.base_url)
    log = ObservationLog(args.output, args.scenario)
    try:
        SCENARIOS[args.scenario](client, log, args)
    except Exception as exc:
        log.record("probe_failed", error=f"{type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
