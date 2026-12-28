"""Local-only setup and integrated chat request guard."""

import hmac
import ipaddress
import json
import secrets
import socket
from urllib.parse import urlsplit

from app.agent.provider_errors import ConfigurationError
from app.agent.provider_factory import DEFAULT_MODELS


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


class AgentSetupHttp:
    def __init__(self, server):
        self.server = server
        self.token = secrets.token_urlsafe(32)

    def _send(self, handler, code, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        handler.wfile.write(body)

    def _error(self, handler, code, message, retryable=False):
        codes = {400: "request_rejected", 403: "request_rejected", 408: "request_timeout",
                 411: "length_required", 413: "body_too_large", 415: "unsupported_media_type"}
        self._send(handler, code, {"error": message, "code": codes.get(code, "internal_error"),
                                   "retryable": retryable})

    def _guard(self, handler, *, token=False):
        bound = self.server.server_address[0]
        peer = handler.client_address[0]
        try:
            if not ipaddress.ip_address(bound).is_loopback or not ipaddress.ip_address(peer).is_loopback:
                raise ValueError
        except ValueError:
            self._error(handler, 403, "Agent setup and chat require a loopback server connection.")
            return False
        hosts = handler.headers.get_all("Host", [])
        host = hosts[0] if len(hosts) == 1 else ""
        port = self.server.server_address[1]
        if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self._error(handler, 403, "Local request origin was rejected.")
            return False
        origins = handler.headers.get_all("Origin", [])
        if len(origins) > 1 or origins and origins[0] != f"http://{host}":
            self._error(handler, 403, "Local request origin was rejected.")
            return False
        fetch_sites = handler.headers.get_all("Sec-Fetch-Site", [])
        if len(fetch_sites) > 1 or fetch_sites and fetch_sites[0] not in {"same-origin", "none"}:
            self._error(handler, 403, "Local request origin was rejected.")
            return False
        if token:
            supplied = handler.headers.get_all("X-Agent-Setup-Token", [])
            if len(supplied) != 1 or not hmac.compare_digest(supplied[0], self.token):
                self._error(handler, 403, "Agent setup token is missing or invalid.")
                return False
        return True

    def guard_chat(self, handler):
        return self._guard(handler, token=True)

    def _read_body(self, handler):
        if handler.headers.get_all("Transfer-Encoding", []):
            raise _BodyError(400, "Unsupported request framing.")
        lengths = handler.headers.get_all("Content-Length", [])
        if not lengths:
            raise _BodyError(411, "Content-Length is required.")
        if len(lengths) != 1 or not lengths[0].isdigit():
            raise _BodyError(400, "Invalid Content-Length.")
        length = int(lengths[0])
        if length > 16 * 1024:
            raise _BodyError(413, "Request body is too large.")
        media = handler.headers.get("Content-Type", "").lower().replace(" ", "")
        if media not in {"application/json", "application/json;charset=utf-8"}:
            raise _BodyError(415, "Use application/json.")
        previous = handler.connection.gettimeout()
        try:
            handler.connection.settimeout(5)
            raw = handler.rfile.read(length)
        except (socket.timeout, TimeoutError):
            raise _BodyError(408, "Request body timed out.") from None
        finally:
            handler.connection.settimeout(previous)
        if len(raw) != length:
            raise _BodyError(400, "Incomplete request body.")
        try:
            payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
        except (ValueError, UnicodeError):
            raise _BodyError(400, "Body must be a UTF-8 JSON object.") from None
        if not isinstance(payload, dict):
            raise _BodyError(400, "Body must be a JSON object.")
        return payload

    def _status(self):
        config = self.server.runtime.agent_configuration
        if config is None:
            return {"instance_id": self.server.agent_setup_instance,
                    "revision": 0, "status_sequence": 0, "mode": "injected", "managed": False,
                    "active_provider": None, "chat_available": True, "context_generation": 0,
                    "pending": None, "providers": {}}
        return config.public_status()

    def handle(self, handler):
        route = urlsplit(handler.path)
        parts = [x for x in route.path.split("/") if x]
        if parts[:3] != ["agent", "v1", "configuration"]:
            return False
        if not self._guard(handler, token=handler.command == "POST"):
            return True
        if route.query or route.fragment:
            self._error(handler, 400, "Query strings are not supported.")
            return True
        if handler.command == "GET" and len(parts) == 3:
            try:
                self._send(handler, 200, {**self._status(), "csrf_token": self.token})
            except Exception:
                self._send(handler, 500, {"error": "Agent configuration status is unavailable.",
                                          "code": "internal_error", "retryable": False})
            return True
        if handler.command == "OPTIONS":
            self._error(handler, 403, "Preflight is not supported.")
            return True
        if handler.command != "POST" or len(parts) != 4 or parts[3] not in {"model", "active"}:
            handler.close_connection = True
            self._send(handler, 404, {"error": "No such setup endpoint.", "code": "not_found", "retryable": False})
            return True
        try:
            body = self._read_body(handler)
            required = {"provider", "expected_revision"} | ({"model"} if parts[3] == "model" else set())
            if set(body) != required:
                raise _BodyError(400, "Body fields are invalid.")
            config = self.server.runtime.agent_configuration
            if config is None:
                raise ConfigurationError("configuration_unmanaged")
            action = parts[3]
            provider, expected = body["provider"], body["expected_revision"]
            if not isinstance(provider, str) or provider not in DEFAULT_MODELS or type(expected) is not int or expected < 0:
                raise _BodyError(400, "Provider or revision is invalid.")
            status = (config.set_model(provider, body["model"], expected_revision=expected)
                      if action == "model" else config.activate(provider, expected_revision=expected))
            self._send(handler, 200, {"ok": True, "configuration": {**status, "csrf_token": self.token}})
        except _BodyError as exc:
            handler.close_connection = True
            self._error(handler, exc.status, exc.message)
        except ConfigurationError as exc:
            self._send(handler, exc.http_status, {"error": str(exc), "code": exc.code, "retryable": exc.retryable})
        except Exception:
            self._send(handler, 500, {"error": "The agent configuration could not be updated. Existing configuration was not changed.",
                                      "code": "internal_error", "retryable": False})
        return True


class _BodyError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
