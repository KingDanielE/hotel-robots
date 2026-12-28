#!/usr/bin/env python3
"""Local Phase 8 operations web application and JSON API."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4
from app.agent.setup_http import AgentSetupHttp, _BodyError

from app.operations.runtime import OperationsRuntime, create_runtime
from app.operations.service import OperationsError


STATIC_ROOT = Path(__file__).with_name("static")


class OperationsHttpServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_close(self) -> None:
        self.runtime.operations.close()
        super().server_close()

    def __init__(self, server_address, runtime: OperationsRuntime) -> None:
        super().__init__(server_address, OperationsRequestHandler)
        self.runtime = runtime
        self.agent_setup_instance = str(uuid4())
        self.agent_setup = AgentSetupHttp(self)


class OperationsRequestHandler(BaseHTTPRequestHandler):
    server: OperationsHttpServer
    server_version = "HotelRobotOperations/1.0"

    def log_message(self, fmt: str, *args) -> None:
        if self.path.startswith("/agent/v1/configuration") or self.path.startswith("/agent/v1/chat"):
            if os.environ.get("OPERATIONS_UI_VERBOSE"):
                super().log_message("Agent sensitive request %s", self.command)
            return
        if os.environ.get("OPERATIONS_UI_VERBOSE"):
            super().log_message(fmt, *args)

    def do_OPTIONS(self) -> None:
        if self.server.agent_setup.handle(self):
            return
        if self._parts() == ["agent", "v1", "chat"]:
            self._sensitive = True
            self.server.agent_setup._error(self, 403, "Preflight is not supported.")
            return
        self._send_json(204, {})

    def do_GET(self) -> None:
        if self.server.agent_setup.handle(self):
            return
        parts = self._parts()
        if not parts:
            self._send_static("index.html")
            return
        if parts == ["health"]:
            self._send_json(200, {"ok": True, "service": "hotel-robot-operations"})
            return
        if len(parts) == 2 and parts[0] == "static":
            self._send_static(parts[1])
            return
        if parts == ["operations", "v1", "snapshot"]:
            self._send_json(200, self.server.runtime.operations.snapshot())
            return
        if len(parts) == 4 and parts[:3] == ["operations", "v1", "jobs"]:
            try:
                payload = self.server.runtime.operations.job_detail(unquote(parts[3]))
            except OperationsError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            self._send_json(200, payload)
            return
        if parts == ["operations", "v1", "audit"]:
            self._send_json(200, {"events": self.server.runtime.operations.combined_audit()})
            return
        if len(parts) == 4 and parts[:3] == ["operations", "v1", "audit"]:
            try:
                payload = self.server.runtime.operations.audit_detail(unquote(parts[3]))
            except OperationsError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            self._send_json(200, payload)
            return
        if parts == ["agent", "v1", "audit"]:
            self._send_json(200, {"turns": self.server.runtime.agent_audit.list_turns()})
            return
        if len(parts) == 4 and parts[:3] == ["agent", "v1", "audit"]:
            try:
                turn = self.server.runtime.agent_audit.get_turn(unquote(parts[3]))
            except KeyError:
                self._send_json(404, {"error": "unknown turn"})
                return
            self._send_json(200, turn.to_dict())
            return
        self._send_json(404, {"error": "no such endpoint"})

    def do_POST(self) -> None:
        if self.server.agent_setup.handle(self):
            return
        parts = self._parts()
        if parts == ["agent", "v1", "chat"]:
            self._sensitive = True
            if not self.server.agent_setup.guard_chat(self):
                return
            if urlparse(self.path).query or urlparse(self.path).fragment:
                self._send_json(400, {"error": "Chat query strings are not supported."})
                return
        if parts == ["agent", "v1", "chat"]:
            try:
                body = self.server.agent_setup._read_body(self)
            except _BodyError as exc:
                self.close_connection = True
                self.server.agent_setup._error(self, exc.status, exc.message)
                return
        else:
            try:
                body = self._read_json()
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return

        try:
            if parts == ["operations", "v1", "execution"]:
                try:
                    result = self.server.runtime.operations.configure_execution(
                        time_mode=body.get("time_mode"), completion_mode=body.get("completion_mode"))
                except ValueError as exc:
                    raise OperationsError(str(exc)) from exc
                self._send_json(200, result)
                return
            if parts == ["agent", "v1", "chat"]:
                message = body.get("message")
                if not isinstance(message, str) or not message.strip():
                    raise OperationsError("message is required")
                conversation_id = body.get("conversation_id", "default")
                if not isinstance(conversation_id, str) or not conversation_id.strip():
                    raise OperationsError("conversation_id must be a non-empty string")
                client_message_id = body.get("client_message_id")
                if client_message_id is not None and (not isinstance(client_message_id, str) or not 1 <= len(client_message_id) <= 128 or not client_message_id.isascii()):
                    raise OperationsError("client_message_id must be a short ASCII string")
                response = self.server.runtime.agent_runner.handle_message(
                    message.strip(), conversation_id=conversation_id.strip(), client_message_id=client_message_id
                )
                self._send_json(200, response.to_dict())
                return

            if len(parts) == 5 and parts[:3] == ["operations", "v1", "robots"] and parts[4] == "state":
                state_name = body.get("state")
                if not isinstance(state_name, str):
                    raise OperationsError("state is required")
                result = self.server.runtime.operations.set_robot_state(
                    unquote(parts[3]), state_name, str(body.get("reason") or "")
                )
                self._send_json(200, result)
                return

            if (
                len(parts) == 5
                and parts[:3] == ["operations", "v1", "robots"]
                and parts[4] == "fail-current-job"
            ):
                result = self.server.runtime.operations.force_current_job_fail(
                    unquote(parts[3]), str(body.get("reason") or ""),
                    expected_job_id=body.get('expected_job_id'), expected_generation=body.get('expected_generation'),
                )
                self._send_json(200, result)
                return

            if (
                len(parts) == 5
                and parts[:3] == ["operations", "v1", "lifts"]
                and parts[4] == "out-of-service"
            ):
                seconds = self._number(body.get("seconds"), "seconds")
                result = self.server.runtime.operations.take_lift_out_of_service(unquote(parts[3]), seconds)
                self._send_json(200, result)
                return

            if len(parts) == 5 and parts[:3] == ["operations", "v1", "lifts"] and parts[4] == "restore":
                result = self.server.runtime.operations.restore_lift(unquote(parts[3]))
                self._send_json(200, result)
                return

            if len(parts) == 5 and parts[:3] == ['operations', 'v1', 'robots'] and parts[4] == 'recover':
                result = self.server.runtime.operations.recover_robot(unquote(parts[3]), confirmed=body.get('confirmed'), note=str(body.get('note') or ''),
                    expected_job_id=body.get('expected_job_id'), expected_generation=body.get('expected_generation'),
                    recovery_id=body.get('recovery_id'), confirmed_by=str(body.get('confirmed_by') or ''))
                self._send_json(200, result)
                return

            if len(parts) == 5 and parts[:3] == ['operations', 'v1', 'robots'] and parts[4] == 'recover-from-lift':
                result = self.server.runtime.operations.recover_lift_robot(unquote(parts[3]),
                    reservation_id=body.get('reservation_id'), expected_job_id=body.get('expected_job_id'),
                    expected_generation=body.get('expected_generation'), level=body.get('level'),
                    confirmed=body.get('confirmed'), car_clear=body.get('car_clear'), cargo_removed=body.get('cargo_removed'),
                    recovered_by=str(body.get('recovered_by') or ''), note=str(body.get('note') or ''))
                self._send_json(200, result)
                return

            if parts == ["operations", "v1", "time", "advance"]:
                seconds = self._number(body.get("seconds"), "seconds")
                result = self.server.runtime.operations.advance_time(seconds)
                self._send_json(200, result)
                return

            if len(parts) == 5 and parts[:3] == ["operations", "v1", "jobs"] and parts[4] == "complete":
                completion = body.get("completion")
                if not isinstance(completion, str):
                    raise OperationsError("completion is required")
                result = self.server.runtime.operations.complete_job(unquote(parts[3]), completion)
                self._send_json(200, result)
                return

            if len(parts) == 5 and parts[:3] == ["operations", "v1", "jobs"] and parts[4] == "cancel":
                reason = body.get('reason')
                if not isinstance(reason, str) or not reason.strip():
                    raise OperationsError('cancellation reason is required')
                result = self.server.runtime.operations.cancel_job(unquote(parts[3]),
                    reason=reason.strip(), requested_by=str(body.get('requested_by') or 'staff'))
                self._send_json(200, result)
                return

            if len(parts) == 5 and parts[:3] == ["operations", "v1", "jobs"] and parts[4] == "loaded":
                result = self.server.runtime.operations.confirm_logistics_loaded(unquote(parts[3]))
                self._send_json(200, result)
                return
        except OperationsError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except Exception as exc:
            if getattr(self, "_sensitive", False):
                self._send_json(500, {"error": "Agent chat could not complete the request. Check the audit and live state before retrying."})
            else:
                self._send_json(502, {"error": str(exc)})
            return

        self._send_json(404, {"error": "no such endpoint"})

    def _parts(self) -> list[str]:
        return [part for part in urlparse(self.path).path.split("/") if part]

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError("body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("body must be a JSON object")
        return payload

    @staticmethod
    def _number(value, field: str) -> float:
        if isinstance(value, bool):
            raise OperationsError(f"{field} must be a number")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise OperationsError(f"{field} must be a number") from exc

    def _send_static(self, filename: str) -> None:
        if filename not in {"index.html", "styles.css", "app.js"}:
            self._send_json(404, {"error": "asset not found"})
            return
        path = STATIC_ROOT / filename
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self._send_json(404, {"error": "asset not found"})
            return
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if getattr(self, "_sensitive", False):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
        else:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()
        self.wfile.write(body)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8450,
    *,
    runtime: OperationsRuntime | None = None,
) -> OperationsHttpServer:
    return OperationsHttpServer((host, port), runtime or create_runtime(start_execution=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8450)
    parser.add_argument('--database', default=os.environ.get('HOTEL_STATE_DB', 'data/operations.sqlite3'))
    parser.add_argument('--time-mode', choices=['realtime', 'simulation'], default=None)
    parser.add_argument('--completion-mode', choices=['next_task', 'return_to_dock'], default=None)
    args = parser.parse_args()
    server = create_server(args.host, args.port, runtime=create_runtime(database_path=args.database,
        time_mode=args.time_mode, completion_mode=args.completion_mode, start_execution=True))
    print(f"Hotel robot operations UI listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
