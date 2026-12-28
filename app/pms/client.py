"""Client facade for either the in-process mock or its real HTTP boundary."""

import json
import socket
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.pms.errors import PmsBadRequest, PmsError, PmsNotFound, PmsServerError, PmsTimeout
from app.pms.mock_service import MockPmsService


class PmsClient:
    def __init__(
        self,
        service: Optional[MockPmsService] = None,
        *,
        base_url: Optional[str] = None,
        timeout_s: float = 2.0,
    ) -> None:
        if (service is None) == (base_url is None):
            raise ValueError("provide exactly one of service or base_url")
        self.service = service
        self.base_url = base_url.rstrip("/") if base_url else None
        self.timeout_s = timeout_s

    def get_rooms(self) -> dict:
        if self.service:
            return self.service.get_rooms()
        return self._request("GET", "/pms/v1/rooms")

    def get_requests(self, since: Optional[str], limit: int) -> dict:
        if self.service:
            return self.service.get_requests(since=since, limit=limit)
        query = {"limit": limit}
        if since is not None:
            query["since"] = since
        return self._request("GET", f"/pms/v1/requests?{urlencode(query)}")

    def post_status(self, request_id: str, status: str, note: str) -> dict:
        if self.service:
            return self.service.post_status(request_id=request_id, status=status, note=note)
        return self._request(
            "POST",
            f"/pms/v1/requests/{request_id}/status",
            {"status": status, "note": note},
        )

    def set_clock(self, minutes: int) -> dict:
        """Set the mock partner clock for deterministic local simulation."""
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise PmsBadRequest("minutes must be a non-negative integer")
        if self.service:
            self.service.clock.now_minutes = minutes
            return {"now_minutes": minutes}
        return self._request("POST", "/simulation/clock", {"minutes": minutes})

    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.timeout_s) as response:
                body = response.read()
        except HTTPError as exc:
            detail = self._error_detail(exc)
            if exc.code == 400:
                raise PmsBadRequest(detail) from exc
            if exc.code == 404:
                raise PmsNotFound(detail) from exc
            raise PmsServerError(detail) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise PmsTimeout("PMS request timed out") from exc
        except (URLError, ConnectionError, OSError) as exc:
            raise PmsTimeout(f"PMS did not reply: {exc}") from exc
        if not body:
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise PmsError("PMS returned invalid JSON") from exc

    @staticmethod
    def _error_detail(exc: HTTPError) -> str:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
            return str(payload.get("error", raw))
        except json.JSONDecodeError:
            return raw or f"PMS HTTP {exc.code}"
