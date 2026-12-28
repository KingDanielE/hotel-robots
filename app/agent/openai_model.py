"""OpenAI Responses API adapter for the staff operations agent."""

from __future__ import annotations

import os
import json

from app.agent.models import AgentToolCall, PlannedToolCall
from app.agent.prompts import SYSTEM_PROMPT
from app.agent.provider_errors import AgentModelError, ProviderError
from app.agent.provider_http import request_json
from app.agent.tool_schemas import TOOL_DEFINITIONS


DEFAULT_MODEL = "gpt-5.4-mini-2026-03-17"


class UnavailableAgentModel:
    """Clear runtime failure used when no provider key is configured."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def plan(self, message: str, tool_names: list[str]) -> list[PlannedToolCall]:
        raise AgentModelError(self.reason)

    def answer(self, message: str, tool_results: list[dict], errors: list[str]) -> str:
        raise AgentModelError(self.reason)


class OpenAIResponsesAgentModel:
    """Two-stage function-calling loop grounded in application tool results.

    The first response selects zero or more controlled functions. After the
    application executes them, their exact outputs are returned using
    ``function_call_output`` items and the model writes the staff reply.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = "https://api.openai.com/v1",
        timeout_s: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("api_key is required")
        if not model.strip():
            raise ValueError("model is required")
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._previous_response_id: str | None = None
        self._direct_answer: str | None = None
        self._context: list[dict] = []
        self._tools: list[dict] = []

    @classmethod
    def from_environment(cls) -> "OpenAIResponsesAgentModel | UnavailableAgentModel":
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            return UnavailableAgentModel(
                "Agent chat is not configured. Set OPENAI_API_KEY and restart the app; "
                "all dashboard and deterministic operations controls remain available."
            )
        return cls(
            api_key=api_key,
            model=os.environ.get("OPENAI_MODEL", DEFAULT_MODEL),
            base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        )

    def plan(self, message: str, tool_names: list[str]) -> list[PlannedToolCall]:
        self._previous_response_id = None
        self._direct_answer = None
        definitions = [item for item in TOOL_DEFINITIONS if item["name"] in tool_names]
        self._tools = definitions
        payload = {
            "model": self.model,
            "instructions": SYSTEM_PROMPT,
            "input": [*self._context, {"role": "user", "content": message}],
            "tools": definitions,
            "tool_choice": "auto",
            "parallel_tool_calls": True,
        }
        response = self._post(payload)
        self._previous_response_id = response.get("id")
        calls = _planned_calls(response, self.api_key)
        if not calls:
            self._direct_answer = _output_text(response).replace(self.api_key, "[redacted]")
        return calls

    def set_context(self, history: list[dict]) -> None:
        self._context = history[-12:]

    def continue_with_calls(self, calls: list[AgentToolCall]) -> tuple[list[PlannedToolCall], str | None]:
        if not self._previous_response_id:
            raise AgentModelError("model response did not include a response id")
        outputs = _call_outputs(calls)
        response = self._post(
            {
                "model": self.model,
                "instructions": SYSTEM_PROMPT,
                "previous_response_id": self._previous_response_id,
                "input": outputs,
                "tools": self._tools,
                "tool_choice": "auto",
                "parallel_tool_calls": True,
            }
        )
        self._previous_response_id = response.get("id")
        planned = _planned_calls(response, self.api_key)
        if planned:
            return planned, None
        answer = _output_text(response).replace(self.api_key, "[redacted]")
        if not answer:
            raise AgentModelError("model returned no staff-facing answer")
        return [], answer

    def answer_with_calls(self, message: str, calls: list[AgentToolCall]) -> str:
        if self._direct_answer is not None:
            return self._direct_answer
        if not self._previous_response_id:
            raise AgentModelError("model response did not include a response id")
        outputs = _call_outputs(calls)
        response = self._post(
            {
                "model": self.model,
                "instructions": SYSTEM_PROMPT,
                "previous_response_id": self._previous_response_id,
                "input": outputs,
            }
        )
        answer = _output_text(response).replace(self.api_key, "[redacted]")
        if not answer:
            raise AgentModelError("model returned no staff-facing answer")
        return answer

    def answer(self, message: str, tool_results: list[dict], errors: list[str]) -> str:
        # Compatibility for simple AgentModel implementations. AgentRunner uses
        # answer_with_calls() for this adapter so call IDs stay exact.
        if self._direct_answer is not None:
            return self._direct_answer
        raise AgentModelError("tool-call metadata was not available for the final response")

    def _post(self, payload: dict) -> dict:
        return request_json(f"{self.base_url}/responses", provider="openai",
                            headers={"Authorization": f"Bearer {self.api_key}"},
                            payload=payload, timeout_s=self.timeout_s)

    def __repr__(self) -> str:
        return f"OpenAIResponsesAgentModel(model={self.model!r}, key=[redacted])"


def _output_text(response: dict) -> str:
    direct = response.get("output_text")
    if isinstance(direct, str):
        return direct.strip()
    parts = []
    for item in response.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") == "output_text" and content.get("text"):
                parts.append(str(content["text"]))
    return "\n".join(parts).strip()


def _planned_calls(response: dict, api_key: str = "") -> list[PlannedToolCall]:
    calls = []
    seen = set()
    for item in response.get("output", []):
        if item.get("type") != "function_call":
            continue
        if api_key and api_key in json.dumps(item, ensure_ascii=False):
            raise ProviderError("provider_protocol_error") from None
        try:
            arguments = json.loads(item.get("arguments") or "{}")
        except json.JSONDecodeError as exc:
            raise ProviderError("provider_protocol_error") from None
        if not isinstance(arguments, dict):
            raise ProviderError("provider_protocol_error") from None
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or not call_id or call_id in seen or not isinstance(item.get("name"), str):
            raise ProviderError("provider_protocol_error") from None
        seen.add(call_id)
        calls.append(
            PlannedToolCall(
                name=str(item.get("name") or ""),
                arguments=arguments,
                call_id=call_id,
            )
        )
    return calls


def _call_outputs(calls: list[AgentToolCall]) -> list[dict]:
    outputs = []
    for call in calls:
        if not call.provider_call_id:
            continue
        value = {"error": call.error} if call.error else call.result
        outputs.append(
            {
                "type": "function_call_output",
                "call_id": call.provider_call_id,
                "output": json.dumps(value, separators=(",", ":"), ensure_ascii=True),
            }
        )
    return outputs


