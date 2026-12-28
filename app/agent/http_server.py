#!/usr/bin/env python3
"""Standard-library HTTP staff chat surface for the agent runner."""

from __future__ import annotations

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from app.agent.audit import AgentAuditLog
from app.agent.openai_model import OpenAIResponsesAgentModel
from app.agent.configuration import AgentConfiguration
from app.agent.runner import AgentRunner, HeuristicAgentModel
from app.agent.tools import AgentTools
from app.dispatch import DispatchEngine
from app.domain.state import SystemState
from app.robots.service import RobotService


class AgentChatServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address, runner: AgentRunner) -> None:
        super().__init__(server_address, AgentChatRequestHandler)
        self.runner = runner
        self.audit_log = runner.audit_log


class AgentChatRequestHandler(BaseHTTPRequestHandler):
    server: AgentChatServer
    server_version = "HotelRobotAgent/1.0"

    def log_message(self, fmt: str, *args) -> None:
        if os.environ.get("AGENT_CHAT_VERBOSE"):
            super().log_message(fmt, *args)

    def do_GET(self) -> None:
        parts = [part for part in self.path.split("/") if part]
        if parts == ["agent", "v1", "audit"]:
            self._send(200, {"turns": self.server.audit_log.list_turns()})
            return
        if len(parts) == 4 and parts[:3] == ["agent", "v1", "audit"]:
            try:
                turn = self.server.audit_log.get_turn(unquote(parts[3]))
            except KeyError:
                self._send(404, {"error": "unknown turn"})
                return
            self._send(200, turn.to_dict())
            return
        self._send(404, {"error": "no such endpoint"})

    def do_POST(self) -> None:
        if self.path != "/agent/v1/chat":
            self._send(404, {"error": "no such endpoint"})
            return
        try:
            body = self._read_json()
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
            return
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            self._send(400, {"error": "message is required"})
            return
        conversation_id = body.get("conversation_id", "default")
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            self._send(400, {"error": "conversation_id must be a non-empty string"})
            return
        client_message_id = body.get("client_message_id")
        if client_message_id is not None and (not isinstance(client_message_id, str) or not 1 <= len(client_message_id) <= 128 or not client_message_id.isascii()):
            self._send(400, {"error": "client_message_id must be a short ASCII string"})
            return
        response = self.server.runner.handle_message(message.strip(), conversation_id=conversation_id.strip(),
                                                     client_message_id=client_message_id)
        self._send(200, response.to_dict())

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError("body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("body must be a JSON object")
        return payload

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)


def create_server(host: str = "127.0.0.1", port: int = 8440, *, runner: AgentRunner | None = None) -> AgentChatServer:
    if runner is None:
        state = SystemState()
        robot_service = RobotService()
        dispatch = DispatchEngine(state, robot_service)
        config = AgentConfiguration.from_environment(os.environ)
        runner = AgentRunner(AgentTools(state, dispatch, robot_service), AgentAuditLog(),
                             model_factory=config.capture_turn, result_callback=config.record_call_result)
    return AgentChatServer((host, port), runner)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8440)
    args = parser.parse_args()
    server = create_server(args.host, args.port)
    print(f"Hotel robot staff chat listening on http://{args.host}:{args.port}/agent/v1/chat")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
