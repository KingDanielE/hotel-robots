"""HTTP client and safety helpers for the provided VC-200 controllers.

The client intentionally uses only the public register, coil, and maintenance
endpoints documented by the lift vendor.  A successful HTTP write is never
treated as proof that a command took effect; helpers verify observable state.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from enum import IntEnum
from types import TracebackType
from typing import Optional, Type
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class LiftClientError(RuntimeError):
    """Base error for controller communication or rejected operations."""


class LiftTimeout(LiftClientError):
    """Raised when observed controller state does not reach a deadline."""


class LiftUnavailable(LiftClientError):
    """Raised when inspection or out-of-service state makes a car unsafe."""


class Motion(IntEnum):
    IDLE = 0
    UP = 1
    DOWN = 2


class DoorState(IntEnum):
    CLOSED = 0
    OPENING = 1
    OPEN = 2
    CLOSING = 3


class ModeState(IntEnum):
    PASSENGER = 0
    GRANT_PENDING = 1
    ROBOT = 2


REG_CURRENT_FLOOR = 0x00
REG_MOTION = 0x01
REG_DOOR_STATE = 0x02
REG_MODE_STATE = 0x03
REG_STATUS_FLAGS = 0x04
REG_CAR_POSITION_CM = 0x05

COIL_AT_DOOR_ZONE = 0x08
COIL_HALL_CALL_BASE = 0x10
COIL_CAR_CALL_BASE = 0x18
COIL_CONTROL_ENABLE = 0x20
COIL_REQUEST_MODE = 0x21
COIL_RELEASE_MODE = 0x22
COIL_DOOR_HOLD = 0x23
COIL_HEARTBEAT = 0x24

FLAG_DOOR_OBSTRUCTED = 1 << 0
FLAG_OVERLOAD = 1 << 1
FLAG_INSPECTION = 1 << 2
FLAG_OUT_OF_SERVICE = 1 << 3
BLOCKING_STATUS_FLAGS = FLAG_INSPECTION | FLAG_OUT_OF_SERVICE
READABLE_REGISTERS = {
    REG_CURRENT_FLOOR,
    REG_MOTION,
    REG_DOOR_STATE,
    REG_MODE_STATE,
    REG_STATUS_FLAGS,
    REG_CAR_POSITION_CM,
}
READABLE_COILS = (
    {COIL_AT_DOOR_ZONE, COIL_CONTROL_ENABLE, COIL_REQUEST_MODE, COIL_RELEASE_MODE, COIL_DOOR_HOLD, COIL_HEARTBEAT}
    | {COIL_HALL_CALL_BASE + floor for floor in range(7)}
    | {COIL_CAR_CALL_BASE + floor for floor in range(7)}
)
WRITABLE_COILS = (
    {COIL_CONTROL_ENABLE, COIL_REQUEST_MODE, COIL_RELEASE_MODE, COIL_DOOR_HOLD, COIL_HEARTBEAT}
    | {COIL_HALL_CALL_BASE + floor for floor in range(7)}
    | {COIL_CAR_CALL_BASE + floor for floor in range(7)}
)


@dataclass(frozen=True)
class LiftSnapshot:
    lift_id: str
    current_floor: int
    motion: Motion
    door_state: DoorState
    mode_state: ModeState
    status_flags: int
    car_position_cm: int
    at_door_zone: bool
    control_enabled: bool

    @property
    def has_blocking_fault(self) -> bool:
        return bool(self.status_flags & BLOCKING_STATUS_FLAGS)

    def safe_to_cross(self, expected_floor: int) -> bool:
        return (
            self.current_floor == expected_floor
            and self.motion == Motion.IDLE
            and self.door_state == DoorState.OPEN
            and self.at_door_zone
            and not self.has_blocking_fault
            and self.mode_state == ModeState.ROBOT
            and self.control_enabled
        )

    def to_dict(self) -> dict:
        return {
            "lift_id": self.lift_id,
            "current_floor": self.current_floor,
            "motion": int(self.motion),
            "door_state": int(self.door_state),
            "mode_state": int(self.mode_state),
            "status_flags": self.status_flags,
            "car_position_cm": self.car_position_cm,
            "at_door_zone": int(self.at_door_zone),
            "control_enabled": int(self.control_enabled),
        }


class LiftClient:
    """Small synchronous client for one provided lift controller."""

    def __init__(
        self,
        lift_id: str | int = "1",
        *,
        base_url: str = "http://127.0.0.1:8420",
        request_timeout_s: float = 2.0,
    ) -> None:
        self.lift_id = str(lift_id)
        if self.lift_id not in {"1", "2"}:
            raise ValueError("lift_id must be '1' or '2'")
        self.base_url = base_url.rstrip("/")
        self.request_timeout_s = request_timeout_s

    def health(self) -> dict:
        return self._request("GET", "/health")

    def read_register(self, address: int) -> int:
        if address not in READABLE_REGISTERS:
            raise ValueError(f"register {address:#x} is not in the documented VC-200 address map")
        payload = self._request("GET", f"/lift/{self.lift_id}/register/{address:#04x}")
        return int(payload["value"])

    def read_coil(self, address: int) -> int:
        if address not in READABLE_COILS:
            raise ValueError(f"coil {address:#x} is not in the documented VC-200 address map")
        payload = self._request("GET", f"/lift/{self.lift_id}/coil/{address:#04x}")
        return int(payload["value"])

    def write_coil(self, address: int, value: int = 1) -> None:
        if address not in WRITABLE_COILS:
            raise ValueError(f"coil {address:#x} is not writable in the documented VC-200 address map")
        if value not in (0, 1):
            raise ValueError("coil value must be 0 or 1")
        self._request("POST", f"/lift/{self.lift_id}/coil/{address:#04x}", {"value": value})

    def snapshot(self) -> LiftSnapshot:
        # This bus has no atomic multi-read. Consumers must regard the snapshot
        # as a short polling sample, then re-check immediately before crossing.
        return LiftSnapshot(
            lift_id=self.lift_id,
            current_floor=self.read_register(REG_CURRENT_FLOOR),
            motion=Motion(self.read_register(REG_MOTION)),
            door_state=DoorState(self.read_register(REG_DOOR_STATE)),
            mode_state=ModeState(self.read_register(REG_MODE_STATE)),
            status_flags=self.read_register(REG_STATUS_FLAGS),
            car_position_cm=self.read_register(REG_CAR_POSITION_CM),
            at_door_zone=bool(self.read_coil(COIL_AT_DOOR_ZONE)),
            control_enabled=bool(self.read_coil(COIL_CONTROL_ENABLE)),
        )

    def ensure_available(self) -> LiftSnapshot:
        snapshot = self.snapshot()
        if snapshot.has_blocking_fault:
            raise LiftUnavailable(
                f"lift {self.lift_id} is unavailable (status_flags={snapshot.status_flags})"
            )
        return snapshot

    def enable_control(self, *, timeout_s: float = 3.0, retry_interval_s: float = 0.3,
                       check=None) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if check: check()
            if self.read_coil(COIL_CONTROL_ENABLE) == 1:
                return
            self.write_coil(COIL_CONTROL_ENABLE, 1)
            time.sleep(retry_interval_s)
        raise LiftTimeout(f"lift {self.lift_id} did not confirm control_enable")

    def request_robot_mode(
        self,
        *,
        timeout_s: float = 180.0,
        poll_interval_s: float = 0.25,
        retry_interval_s: float = 1.0,
        check=None,
    ) -> LiftSnapshot:
        if check: check()
        self.ensure_available()
        self.enable_control(check=check)
        deadline = time.monotonic() + timeout_s
        next_write_at = 0.0
        while time.monotonic() < deadline:
            if check: check()
            snapshot = self.snapshot()
            if snapshot.has_blocking_fault:
                raise LiftUnavailable(
                    f"lift {self.lift_id} became unavailable while robot mode was pending"
                )
            if snapshot.mode_state == ModeState.ROBOT:
                return snapshot
            now = time.monotonic()
            if snapshot.mode_state == ModeState.PASSENGER and now >= next_write_at:
                self.write_coil(COIL_REQUEST_MODE)
                next_write_at = now + retry_interval_s
            time.sleep(poll_interval_s)
        raise LiftTimeout(f"lift {self.lift_id} did not grant robot mode within {timeout_s:.1f}s")

    def heartbeat(self) -> None:
        self.write_coil(COIL_HEARTBEAT)

    def call_floor(self, floor: int, *, use_hall_call: bool = False) -> None:
        self._validate_floor(floor)
        snapshot = self.ensure_available()
        if not use_hall_call and snapshot.mode_state != ModeState.ROBOT:
            raise LiftClientError("car calls for a robot ride require confirmed robot mode")
        base = COIL_HALL_CALL_BASE if use_hall_call else COIL_CAR_CALL_BASE
        self.write_coil(base + floor)

    def wait_for_safe_door(
        self,
        floor: int,
        *,
        timeout_s: float = 60.0,
        poll_interval_s: float = 0.2,
        repeat_call_interval_s: float = 1.0,
        check=None,
    ) -> LiftSnapshot:
        self._validate_floor(floor)
        deadline = time.monotonic() + timeout_s
        next_call_at = 0.0
        call_observed = False
        while time.monotonic() < deadline:
            if check: check()
            snapshot = self.snapshot()
            if snapshot.has_blocking_fault:
                raise LiftUnavailable(
                    f"lift {self.lift_id} became unavailable while travelling to floor {floor}"
                )
            if snapshot.mode_state != ModeState.ROBOT:
                raise LiftClientError("robot mode was lost before safe door-open state")
            if snapshot.safe_to_cross(floor):
                return snapshot
            if snapshot.motion != Motion.IDLE or (
                snapshot.current_floor == floor and snapshot.door_state != DoorState.CLOSED
            ):
                call_observed = True
            elif self.read_coil(COIL_CAR_CALL_BASE + floor) == 1:
                call_observed = True
            now = time.monotonic()
            if not call_observed and now >= next_call_at:
                self.call_floor(floor)
                next_call_at = now + repeat_call_interval_s
            time.sleep(poll_interval_s)
        raise LiftTimeout(f"lift {self.lift_id} did not open safely at floor {floor}")

    def hold_door(self) -> None:
        self.write_coil(COIL_DOOR_HOLD)

    def hold_door_for(self, seconds: float, *, repeat_interval_s: float = 0.5,
                      check=None) -> None:
        if seconds < 0:
            raise ValueError("seconds must be non-negative")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check: check()
            snapshot = self.ensure_available()
            if snapshot.door_state not in (DoorState.OPENING, DoorState.OPEN):
                raise LiftClientError("door_hold is valid only while the doors are opening or open")
            self.hold_door()
            time.sleep(min(repeat_interval_s, max(0.0, deadline - time.monotonic())))

    def release_robot_mode(
        self,
        *,
        timeout_s: float = 5.0,
        retry_interval_s: float = 0.3,
        disable_control: bool = True,
    ) -> LiftSnapshot:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            snapshot = self.snapshot()
            if snapshot.mode_state == ModeState.PASSENGER:
                if disable_control and snapshot.control_enabled:
                    self._disable_control_best_effort()
                    snapshot = self.snapshot()
                return snapshot
            self.write_coil(COIL_RELEASE_MODE)
            time.sleep(retry_interval_s)
        raise LiftTimeout(f"lift {self.lift_id} did not confirm release to passenger mode")

    def robot_mode_session(
        self,
        *,
        heartbeat_interval_s: float = 5.0,
        acquire_timeout_s: float = 180.0,
        check=None,
    ) -> "RobotModeSession":
        return RobotModeSession(
            self,
            heartbeat_interval_s=heartbeat_interval_s,
            acquire_timeout_s=acquire_timeout_s,
            check=check,
        )

    def check_heartbeat(self) -> None:
        session = getattr(self, '_active_robot_session', None)
        if session and session.heartbeat_error is not None:
            raise LiftClientError(f"heartbeat loop failed: {session.heartbeat_error}")

    def take_out_of_service(self, seconds: float = 90.0) -> dict:
        if seconds < 0:
            raise ValueError("seconds must be non-negative")
        return self._request(
            "POST", f"/maintenance/{self.lift_id}/out_of_service", {"seconds": seconds}
        )

    def restore(self) -> dict:
        return self._request("POST", f"/maintenance/{self.lift_id}/restore", {})

    def summon_guest(self, at_floor: int, to_floor: int) -> dict:
        self._validate_floor(at_floor)
        self._validate_floor(to_floor)
        if at_floor == to_floor:
            raise ValueError("guest origin and destination floors must differ")
        return self._request(
            "POST",
            f"/maintenance/{self.lift_id}/summon_guest",
            {"at_floor": at_floor, "to_floor": to_floor},
        )

    def _disable_control_best_effort(self) -> None:
        # control_enable is the one level coil. Retry a few times because its
        # writes can drop too, but release confirmation remains the safety gate.
        for _ in range(5):
            if self.read_coil(COIL_CONTROL_ENABLE) == 0:
                return
            self.write_coil(COIL_CONTROL_ENABLE, 0)
            time.sleep(0.3)

    @staticmethod
    def _validate_floor(floor: int) -> None:
        if not isinstance(floor, int) or isinstance(floor, bool) or floor < 0 or floor > 6:
            raise ValueError(f"lift floor must be an integer between 0 and 6; got {floor!r}")

    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.request_timeout_s) as response:
                body = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise LiftClientError(f"lift HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise LiftClientError(f"lift request failed: {exc}") from exc
        if not body:
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise LiftClientError("lift returned invalid JSON") from exc


class RobotModeSession:
    """Context manager that keeps heartbeat alive and always attempts release."""

    def __init__(
        self,
        client: LiftClient,
        *,
        heartbeat_interval_s: float,
        acquire_timeout_s: float,
        check=None,
    ) -> None:
        if heartbeat_interval_s <= 0:
            raise ValueError("heartbeat_interval_s must be positive")
        self.client = client
        self.heartbeat_interval_s = heartbeat_interval_s
        self.acquire_timeout_s = acquire_timeout_s
        self.check = check
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.heartbeat_error: Optional[Exception] = None

    def __enter__(self) -> LiftClient:
        try:
            self.client.request_robot_mode(timeout_s=self.acquire_timeout_s, check=self.check)
        except Exception:
            # __exit__ is not invoked when __enter__ raises. Explicitly undo a
            # pending/granted request so passenger service is never stranded.
            try:
                self.client.release_robot_mode()
            except Exception:
                pass
            raise
        self._thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.client._active_robot_session = self
        self._thread.start()
        return self.client

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        traceback: Optional[TracebackType],
    ) -> bool:
        self._stop.set()
        self.client._active_robot_session = None
        if self._thread:
            self._thread.join(timeout=self.heartbeat_interval_s + 1.0)
        try:
            self.client.release_robot_mode()
        except Exception:
            if exc is None:
                raise
        if exc is None and self.heartbeat_error is not None:
            raise LiftClientError(f"heartbeat loop failed: {self.heartbeat_error}")
        return False

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.client.heartbeat()
            except Exception as exc:  # cleanup/release still runs in __exit__
                self.heartbeat_error = exc
            self._stop.wait(self.heartbeat_interval_s)
