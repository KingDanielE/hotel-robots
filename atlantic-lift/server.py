#!/usr/bin/env python3
"""VC-200 lift controllers — Hotel Atlantic.

Runs Elevator 1 and Elevator 2 and exposes each through its address map over
HTTP. Standard library only.

    python3 server.py                 # http://127.0.0.1:8420

Read the accompanying README for the endpoints. The controller's behaviour is
not documented anywhere, by design.
"""

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import _core as vc

TICK = 0.05
LIFTS = {}
LOCK = threading.Lock()
STARTED = time.monotonic()


def _run_clock():
    """Advance both controllers in real time."""
    last = time.monotonic()
    while True:
        time.sleep(TICK)
        now = time.monotonic()
        dt = now - last
        last = now
        with LOCK:
            for lift in LIFTS.values():
                lift.tick(dt)


class Handler(BaseHTTPRequestHandler):
    server_version = "VC200/2.0"

    def log_message(self, fmt, *args):
        if os.environ.get("ATLANTIC_LIFT_VERBOSE"):
            super().log_message(fmt, *args)

    # ---- helpers -------------------------------------------------------
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _lift(self, name):
        lift = LIFTS.get(name)
        if lift is None:
            self._send(404, {"error": f"no lift '{name}'; try 1 or 2"})
        return lift

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    @staticmethod
    def _addr(text):
        return int(text, 16) if text.lower().startswith("0x") else int(text)

    def do_OPTIONS(self):
        self._send(204, {})

    # ---- routes --------------------------------------------------------
    def do_GET(self):
        parts = [p for p in urlparse(self.path).path.split("/") if p]

        if parts == ["health"]:
            return self._send(200, {"ok": True, "lifts": sorted(LIFTS),
                                    "uptime_s": round(time.monotonic() - STARTED, 1)})

        # /lift/<n>/register/<addr>  |  /lift/<n>/coil/<addr>
        if len(parts) == 4 and parts[0] == "lift" and parts[2] in ("register", "coil"):
            lift = self._lift(parts[1])
            if lift is None:
                return
            try:
                addr = self._addr(parts[3])
            except ValueError:
                return self._send(400, {"error": "address must be decimal or 0x-prefixed"})
            with LOCK:
                try:
                    port = lift.port_a
                    value = (port.read_register(addr) if parts[2] == "register"
                             else port.read_coil(addr))
                except vc.PortError as exc:
                    return self._send(404, {"error": str(exc)})
            return self._send(200, {"address": addr, "value": value})

        self._send(404, {"error": "no such endpoint; see the README"})

    def do_POST(self):
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        body = self._body()

        # /lift/<n>/coil/<addr>   {"value": 0|1}
        if len(parts) == 4 and parts[0] == "lift" and parts[2] == "coil":
            lift = self._lift(parts[1])
            if lift is None:
                return
            try:
                addr = self._addr(parts[3])
            except ValueError:
                return self._send(400, {"error": "address must be decimal or 0x-prefixed"})
            if "value" not in body:
                return self._send(400, {"error": "body must be {\"value\": 0 or 1}"})
            with LOCK:
                try:
                    lift.port_b.write_coil(addr, int(body["value"]))
                except (vc.PortError, ValueError, TypeError) as exc:
                    return self._send(400, {"error": str(exc)})
            # No acknowledgement of any kind is offered here, deliberately.
            return self._send(202, {})

        # --- maintenance channel: not part of the controller interface ---
        # Wire this to your fault controls. A real lift is taken out of service
        # by an engineer with a key, not over the bus.
        if len(parts) == 3 and parts[0] == "maintenance" and parts[2] == "out_of_service":
            lift = self._lift(parts[1])
            if lift is None:
                return
            seconds = float(body.get("seconds", 90))
            with LOCK:
                lift.inject_out_of_service(seconds)
            return self._send(200, {"lift": parts[1], "out_of_service_for_s": seconds})

        if len(parts) == 3 and parts[0] == "maintenance" and parts[2] == "restore":
            lift = self._lift(parts[1])
            if lift is None:
                return
            with LOCK:
                lift.status_flags &= ~vc.FLAG_OUT_OF_SERVICE
                lift._oos_until = None
            return self._send(200, {"lift": parts[1], "restored": True})

        if len(parts) == 3 and parts[0] == "maintenance" and parts[2] == "summon_guest":
            lift = self._lift(parts[1])
            if lift is None:
                return
            with LOCK:
                lift.summon_guest(body.get("at_floor"), body.get("to_floor"))
            return self._send(200, {"lift": parts[1], "guest": True})

        self._send(404, {"error": "no such endpoint; see the README"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("ATLANTIC_LIFT_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ATLANTIC_LIFT_PORT", 8420)))
    parser.add_argument("--seed", type=int, default=int(os.environ.get("ATLANTIC_LIFT_SEED", 7)))
    args = parser.parse_args()

    LIFTS["1"] = vc.VertiCore(seed=args.seed)
    LIFTS["2"] = vc.VertiCore(seed=args.seed + 101)

    threading.Thread(target=_run_clock, daemon=True).start()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"VC-200 lift controllers — Elevator 1 and Elevator 2")
    print(f"listening on http://{args.host}:{args.port}   (ctrl-c to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
