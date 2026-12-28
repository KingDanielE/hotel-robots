"""HTTP test harness spanning PMS, operations, agent, robots, and lift rides."""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.agent.runner import HeuristicAgentModel
from app.lifts import DoorState, LiftSnapshot, LiftUnavailable, ModeState, Motion, LiftClient
from app.lifts.client import FLAG_OUT_OF_SERVICE
from app.operations.http_server import create_server as create_operations_server
from app.operations.runtime import create_runtime
from app.pms.client import PmsClient
from app.pms.http_server import create_server as create_pms_server
from app.pms.mock_service import MockPmsService


class DeterministicLift:
    """Controllable lift surface with the same methods used by the orchestrator."""

    def __init__(self, lift_id: str) -> None:
        self.lift_id = lift_id
        self.current_floor = 0
        self.mode = ModeState.PASSENGER
        self.control_enabled = False
        self.out_of_service = False
        self.block_destination = False
        self.destination_waiting = threading.Event()
        self.release_destination = threading.Event()

    def snapshot(self) -> LiftSnapshot:
        return LiftSnapshot(
            lift_id=self.lift_id,
            current_floor=self.current_floor,
            motion=Motion.IDLE,
            door_state=DoorState.OPEN,
            mode_state=self.mode,
            status_flags=FLAG_OUT_OF_SERVICE if self.out_of_service else 0,
            car_position_cm=self.current_floor * 300,
            at_door_zone=True,
            control_enabled=self.control_enabled,
        )

    def ensure_available(self) -> LiftSnapshot:
        if self.out_of_service:
            raise LiftUnavailable(f"lift {self.lift_id} is out of service")
        return self.snapshot()

    @contextmanager
    def robot_mode_session(self, **_kwargs):
        self.ensure_available()
        self.mode = ModeState.ROBOT
        self.control_enabled = True
        try:
            yield self
        finally:
            self.mode = ModeState.PASSENGER
            self.control_enabled = False

    def call_floor(self, floor: int) -> None:
        self.ensure_available()
        if self.block_destination and floor != 0:
            self.destination_waiting.set()

    def wait_for_safe_door(self, floor: int) -> LiftSnapshot:
        if self.block_destination and floor != 0 and not self.release_destination.is_set():
            self.destination_waiting.set()
            while not self.release_destination.wait(0.01):
                self.ensure_available()
        self.ensure_available()
        self.current_floor = floor
        return self.snapshot()

    def hold_door_for(self, _seconds: float) -> None:
        self.ensure_available()

    def take_out_of_service(self, seconds: float) -> dict:
        self.out_of_service = True
        return {"lift_id": self.lift_id, "out_of_service_for_s": seconds}

    def restore(self) -> dict:
        self.out_of_service = False
        return {"lift_id": self.lift_id, "restored": True}


class Phase9Harness:
    def __init__(self, *, block_destination: bool = False, lift_base_url: str | None = None) -> None:
        self.pms_service = MockPmsService(failure_rate=0.0, timeout_rate=0.0)
        self.pms_server = create_pms_server(
            "127.0.0.1",
            0,
            service=self.pms_service,
            seconds_per_simulated_minute=None,
        )
        self.pms_thread = threading.Thread(target=self.pms_server.serve_forever, daemon=True)
        self.pms_thread.start()
        pms_host, pms_port = self.pms_server.server_address

        self.lifts = {key: LiftClient(key, base_url=lift_base_url) if lift_base_url else DeterministicLift(key) for key in ("1", "2")}
        if not lift_base_url:
            self.lifts["1"].block_destination = block_destination
        self.runtime = create_runtime(
            lift_clients=self.lifts,
            agent_model=HeuristicAgentModel(),
            pms_service=self.pms_service,
            pms_client=PmsClient(base_url=f"http://{pms_host}:{pms_port}", timeout_s=0.5),
        )
        self.operations_server = create_operations_server("127.0.0.1", 0, runtime=self.runtime)
        self.operations_thread = threading.Thread(target=self.operations_server.serve_forever, daemon=True)
        self.operations_thread.start()
        host, port = self.operations_server.server_address
        self.base_url = f"http://{host}:{port}"
        self.agent_token = self.get("/agent/v1/configuration")["csrf_token"]

    def close(self) -> None:
        if hasattr(self.lifts["1"], 'release_destination'):
            self.lifts["1"].release_destination.set()
        self.operations_server.shutdown()
        self.operations_server.server_close()
        self.pms_server.shutdown()
        self.pms_server.server_close()
        self.operations_thread.join(timeout=2)
        self.pms_thread.join(timeout=2)

    def get(self, path: str) -> dict:
        with urlopen(f"{self.base_url}{path}", timeout=2) as response:
            return json.loads(response.read())

    def post(self, path: str, body: dict | None = None) -> dict:
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(body or {}).encode("utf-8"),
            headers={"Content-Type": "application/json", **({"X-Agent-Setup-Token": self.agent_token} if path == "/agent/v1/chat" else {})},
            method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                return json.loads(response.read())
        except HTTPError as exc:
            payload = json.loads(exc.read() or b"{}")
            raise AssertionError(f"POST {path} failed: {payload}") from exc

    def wait_for(self, predicate, *, timeout_s: float = 3.0, message: str = "condition"):
        deadline = time.monotonic() + timeout_s
        last = None
        while time.monotonic() < deadline:
            last = self.get("/operations/v1/snapshot")
            value = predicate(last)
            if value:
                return value
            time.sleep(0.02)
        raise AssertionError(f"timed out waiting for {message}; last snapshot={last}")

    def job_for_pms(self, request_id: str) -> dict | None:
        snapshot = self.get("/operations/v1/snapshot")
        return next((job for job in snapshot["jobs"] if job["pms_request_id"] == request_id), None)

    def create_delivery(self, room: str = "304", item: str = "2 bath towels") -> dict:
        response = self.post(
            "/agent/v1/chat",
            {"message": f"deliver {item} to room {room}", "conversation_id": "phase9"},
        )
        return response["tool_calls"][0]["result"]["results"][0]
