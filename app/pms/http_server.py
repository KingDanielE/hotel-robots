#!/usr/bin/env python3
"""Standard-library HTTP wrapper exposing the required PMS Partner API v1."""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

from app.pms.errors import PmsBadRequest, PmsNotFound, PmsServerError, PmsTimeout
from app.pms.mock_service import MockPmsService, PmsMockClock


class PmsHttpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address,
        service: MockPmsService,
        *,
        seconds_per_simulated_minute: Optional[float] = None,
    ) -> None:
        super().__init__(server_address, PmsRequestHandler)
        self.service = service
        self.seconds_per_simulated_minute = seconds_per_simulated_minute
        self._clock_stop = threading.Event()
        self._clock_thread: Optional[threading.Thread] = None
        if seconds_per_simulated_minute is not None:
            if seconds_per_simulated_minute <= 0:
                raise ValueError("seconds_per_simulated_minute must be positive")
            self._clock_thread = threading.Thread(target=self._advance_clock, daemon=True)
            self._clock_thread.start()

    def server_close(self) -> None:
        self._clock_stop.set()
        super().server_close()

    def _advance_clock(self) -> None:
        assert self.seconds_per_simulated_minute is not None
        while not self._clock_stop.wait(self.seconds_per_simulated_minute):
            self.service.clock.advance(1)


class PmsRequestHandler(BaseHTTPRequestHandler):
    server: PmsHttpServer
    server_version = "HotelAtlanticPMS/1.0"

    def log_message(self, fmt: str, *args) -> None:
        if os.environ.get("PMS_VERBOSE"):
            super().log_message(fmt, *args)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/pms/v1/rooms":
                self._send(200, self.server.service.get_rooms())
                return
            if parsed.path == "/pms/v1/requests":
                query = parse_qs(parsed.query, keep_blank_values=True)
                since = query.get("since", [None])[0]
                try:
                    limit = int(query.get("limit", ["50"])[0])
                except ValueError as exc:
                    raise PmsBadRequest("limit must be an integer") from exc
                self._send(200, self.server.service.get_requests(since=since, limit=limit))
                return
            self._send(404, {"error": "no such endpoint"})
        except Exception as exc:
            self._handle_service_error(exc)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        parts = [part for part in parsed.path.split("/") if part]
        try:
            if parts == ["simulation", "clock"]:
                body = self._read_json()
                minutes = body.get("minutes")
                if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
                    raise PmsBadRequest("minutes must be a non-negative integer")
                self.server.service.clock.now_minutes = minutes
                self._send(200, {"now_minutes": minutes})
                return
            if len(parts) == 5 and parts[:3] == ["pms", "v1", "requests"] and parts[4] == "status":
                body = self._read_json()
                if "status" not in body or "note" not in body:
                    raise PmsBadRequest("body must include status and note")
                result = self.server.service.post_status(
                    request_id=unquote(parts[3]),
                    status=str(body["status"]),
                    note=str(body["note"]),
                )
                self._send(200, result)
                return
            self._send(404, {"error": "no such endpoint"})
        except Exception as exc:
            self._handle_service_error(exc)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError) as exc:
            raise PmsBadRequest("body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise PmsBadRequest("body must be a JSON object")
        return payload

    def _handle_service_error(self, exc: Exception) -> None:
        if isinstance(exc, PmsTimeout):
            # A field timeout has no HTTP response at all. Closing the socket
            # lets the real HTTP client exercise that behavior quickly.
            self.close_connection = True
            return
        if isinstance(exc, PmsBadRequest):
            self._send(400, {"error": str(exc)})
            return
        if isinstance(exc, PmsNotFound):
            self._send(404, {"error": str(exc)})
            return
        if isinstance(exc, PmsServerError):
            self._send(500, {"error": str(exc)})
            return
        self._send(500, {"error": f"unexpected mock PMS error: {exc}"})

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8430,
    *,
    service: Optional[MockPmsService] = None,
    seconds_per_simulated_minute: Optional[float] = 1.0,
) -> PmsHttpServer:
    return PmsHttpServer(
        (host, port),
        service or MockPmsService(),
        seconds_per_simulated_minute=seconds_per_simulated_minute,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8430)
    parser.add_argument("--seconds-per-minute", type=float, default=1.0)
    parser.add_argument("--manual-clock", action="store_true", help="advance only through dashboard simulation controls")
    parser.add_argument("--failure-rate", type=float, default=0.05)
    parser.add_argument("--timeout-rate", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    service = MockPmsService(
        clock=PmsMockClock(),
        failure_rate=args.failure_rate,
        timeout_rate=args.timeout_rate,
        seed=args.seed,
    )
    server = create_server(
        args.host,
        args.port,
        service=service,
        seconds_per_simulated_minute=None if args.manual_clock else args.seconds_per_minute,
    )
    print(f"Hotel Atlantic PMS listening on http://{args.host}:{args.port}")
    print("Manual simulation clock" if args.manual_clock else f"One simulated minute advances every {args.seconds_per_minute:g} real seconds")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
