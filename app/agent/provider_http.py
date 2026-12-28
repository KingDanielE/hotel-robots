"""Bounded, nonredirecting JSON transport for supported provider origins."""

import json
import socket
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.agent.provider_errors import ProviderError

MAX_RESPONSE = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _classify(provider: str, status: int, body: bytes) -> str:
    try:
        error = json.loads(body).get("error", {})
        if not isinstance(error, dict):
            error = {}
    except (ValueError, UnicodeError, AttributeError):
        error = {}
    machine = str(error.get("code") or error.get("status") or error.get("type") or "").upper()
    if status == 401 or (provider == "gemini" and status == 400 and machine in {"API_KEY_INVALID", "INVALID_API_KEY"}):
        return "credential_rejected"
    if status == 403:
        return "permission_denied"
    if status == 404 or machine in {"MODEL_NOT_FOUND", "NOT_FOUND"}:
        return "model_unavailable"
    if status == 429 or machine in {"RESOURCE_EXHAUSTED", "RATE_LIMIT_ERROR", "QUOTA_EXCEEDED"}:
        return "provider_limit"
    if status >= 500 or status in {301, 302, 303, 307, 308}:
        return "provider_unavailable"
    return "configuration_rejected"


def request_json(url: str, *, provider: str, headers: dict, payload: dict, timeout_s: float = 30.0) -> dict:
    request = Request(url, data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                      method="POST", headers={**headers, "Content-Type": "application/json"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=timeout_s) as response:
            body = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        try:
            body = exc.read(8192)
        except Exception:
            body = b""
        raise ProviderError(_classify(provider, exc.code, body)) from None
    except (socket.timeout, TimeoutError):
        raise ProviderError("provider_timeout") from None
    except (URLError, OSError):
        raise ProviderError("provider_unavailable") from None
    if len(body) > MAX_RESPONSE:
        raise ProviderError("provider_protocol_error") from None
    try:
        decoded = json.loads(body)
    except (ValueError, UnicodeError):
        raise ProviderError("provider_protocol_error") from None
    if not isinstance(decoded, dict) or decoded.get("error"):
        raise ProviderError("provider_protocol_error") from None
    return decoded
