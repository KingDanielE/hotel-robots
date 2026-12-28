"""Native Claude Messages adapter; hotel tools remain application controlled."""

import json

from app.agent.models import PlannedToolCall
from app.agent.prompts import SYSTEM_PROMPT
from app.agent.provider_errors import ProviderError
from app.agent.provider_http import request_json
from app.agent.tool_schemas import TOOL_DEFINITIONS


class AnthropicMessagesAgentModel:
    def __init__(self, *, api_key: str, model: str = "claude-sonnet-5", timeout_s: float = 30):
        self.api_key, self.model, self.timeout_s = api_key, model, timeout_s
        self._history = []
        self._messages = []
        self._tools = []
        self._content = []
        self._direct = None

    def __repr__(self):
        return f"AnthropicMessagesAgentModel(model={self.model!r}, key=[redacted])"

    def set_context(self, history):
        self._history = history[-12:]

    def _post(self, payload):
        return request_json("https://api.anthropic.com/v1/messages", provider="anthropic",
                            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
                            payload=payload, timeout_s=self.timeout_s)

    def _request(self, *, tools=True):
        payload = {"model": self.model, "system": SYSTEM_PROMPT,
                   "messages": self._messages, "max_tokens": 4096}
        if tools and self._tools:
            payload["tools"] = self._tools
        return self._parse(self._post(payload))

    def _parse(self, response):
        content = response.get("content")
        if not isinstance(content, list):
            raise ProviderError("provider_protocol_error")
        calls, seen, texts, safe_content = [], set(), [], []
        for block in content:
            if not isinstance(block, dict):
                raise ProviderError("provider_protocol_error")
            if self.api_key in json.dumps(block, ensure_ascii=False):
                if block.get("type") == "tool_use":
                    raise ProviderError("provider_protocol_error")
                block = {**block, "text": str(block.get("text", "")).replace(self.api_key, "[redacted]")}
            kind = block.get("type")
            if kind == "tool_use":
                call_id, name, arguments = block.get("id"), block.get("name"), block.get("input")
                if not isinstance(call_id, str) or not call_id or call_id in seen or not isinstance(name, str) or not isinstance(arguments, dict):
                    raise ProviderError("provider_protocol_error")
                seen.add(call_id)
                calls.append(PlannedToolCall(name, arguments, call_id))
            elif kind == "text":
                if not isinstance(block.get("text"), str):
                    raise ProviderError("provider_protocol_error")
                texts.append(block["text"])
            else:
                raise ProviderError("provider_protocol_error")
            safe_content.append(block)
        if response.get("stop_reason") == "max_tokens" and calls:
            raise ProviderError("provider_protocol_error")
        self._content = safe_content
        answer = "\n".join(texts).strip()
        if not calls and not answer:
            raise ProviderError("provider_protocol_error")
        return calls, answer

    def plan(self, message, tool_names):
        self._tools = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                       for t in TOOL_DEFINITIONS if t["name"] in tool_names]
        self._messages = [{"role": "user" if h["role"] == "user" else "assistant", "content": h["content"]}
                          for h in self._history]
        self._messages.append({"role": "user", "content": message})
        calls, self._direct = self._request()
        return calls

    def continue_with_calls(self, calls):
        self._messages.append({"role": "assistant", "content": self._content})
        blocks = []
        for call in calls:
            if not call.provider_call_id:
                raise ProviderError("provider_protocol_error")
            value = {"error": call.error} if call.error else call.result
            blocks.append({"type": "tool_result", "tool_use_id": call.provider_call_id,
                           "content": json.dumps(value, ensure_ascii=True), "is_error": bool(call.error)})
        self._messages.append({"role": "user", "content": blocks})
        planned, answer = self._request()
        return planned, None if planned else answer

    def answer_with_calls(self, message, calls):
        if self._direct is not None:
            return self._direct
        return self.continue_with_calls(calls)[1] or ""

    def answer(self, message, tool_results, errors):
        return self._direct or ""
