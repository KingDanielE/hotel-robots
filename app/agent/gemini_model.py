"""Native Gemini generateContent adapter with function-result correlation."""

import json

from app.agent.models import PlannedToolCall
from app.agent.prompts import SYSTEM_PROMPT
from app.agent.provider_errors import ProviderError
from app.agent.provider_http import request_json
from app.agent.tool_schemas import TOOL_DEFINITIONS


class GeminiGenerateContentAgentModel:
    def __init__(self, *, api_key: str, model: str = "gemini-3.8-flash", timeout_s: float = 30):
        self.api_key, self.model, self.timeout_s = api_key, model, timeout_s
        self._history, self._contents, self._tools = [], [], []
        self._model_content, self._correlation, self._direct = None, {}, None
        self._batch = 0

    def __repr__(self):
        return f"GeminiGenerateContentAgentModel(model={self.model!r}, key=[redacted])"

    def set_context(self, history):
        self._history = history[-12:]

    def _post(self, payload):
        return request_json(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                            provider="gemini", headers={"x-goog-api-key": self.api_key},
                            payload=payload, timeout_s=self.timeout_s)

    def _request(self):
        payload = {"contents": self._contents, "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                   "generationConfig": {"maxOutputTokens": 4096}}
        if self._tools:
            payload["tools"] = [{"functionDeclarations": self._tools}]
        return self._parse(self._post(payload))

    def _parse(self, response):
        if isinstance(response.get("promptFeedback"), dict) and response["promptFeedback"].get("blockReason"):
            raise ProviderError("verification_inconclusive")
        candidates = response.get("candidates")
        if not isinstance(candidates, list) or len(candidates) != 1:
            raise ProviderError("provider_protocol_error")
        candidate = candidates[0]
        if candidate.get("finishReason") in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}:
            raise ProviderError("verification_inconclusive")
        content = candidate.get("content") if isinstance(candidate, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise ProviderError("provider_protocol_error")
        seen, calls, correlation, texts = set(), [], {}, []
        self._batch += 1
        safe_parts = []
        for index, part in enumerate(parts):
            if not isinstance(part, dict):
                raise ProviderError("provider_protocol_error")
            if "functionCall" in part:
                if self.api_key in json.dumps(part, ensure_ascii=False):
                    raise ProviderError("provider_protocol_error")
                function = part["functionCall"]
                if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not isinstance(function.get("args"), dict):
                    raise ProviderError("provider_protocol_error")
                supplied = function.get("id")
                if supplied is not None and (not isinstance(supplied, str) or not supplied or supplied in seen):
                    raise ProviderError("provider_protocol_error")
                if supplied:
                    seen.add(supplied)
                internal = supplied or f"internal-{self._batch}-{index}"
                calls.append(PlannedToolCall(function["name"], function["args"], internal))
                correlation[internal] = (function["name"], supplied)
                safe_parts.append(part)
            elif isinstance(part.get("text"), str):
                safe = {**part, "text": part["text"].replace(self.api_key, "[redacted]")}
                texts.append(safe["text"])
                safe_parts.append(safe)
            else:
                raise ProviderError("provider_protocol_error")
        self._model_content = {**content, "parts": safe_parts}
        self._correlation = correlation
        answer = "\n".join(texts).strip()
        if not calls and not answer:
            raise ProviderError("provider_protocol_error")
        return calls, answer

    def plan(self, message, tool_names):
        self._tools = [{"name": t["name"], "description": t["description"],
                        "parametersJsonSchema": t["parameters"]}
                       for t in TOOL_DEFINITIONS if t["name"] in tool_names]
        self._contents = [{"role": "user" if h["role"] == "user" else "model",
                           "parts": [{"text": h["content"]}]} for h in self._history]
        self._contents.append({"role": "user", "parts": [{"text": message}]})
        calls, self._direct = self._request()
        return calls

    def continue_with_calls(self, calls):
        self._contents.append(self._model_content)
        parts = []
        for call in calls:
            pair = self._correlation.get(call.provider_call_id)
            if pair is None:
                raise ProviderError("provider_protocol_error")
            name, supplied = pair
            value = {"error": call.error} if call.error else call.result
            if not isinstance(value, dict):
                value = {"result": value}
            response = {"name": name, "response": value}
            if supplied:
                response["id"] = supplied
            parts.append({"functionResponse": response})
        self._contents.append({"role": "user", "parts": parts})
        planned, answer = self._request()
        return planned, None if planned else answer

    def answer_with_calls(self, message, calls):
        if self._direct is not None:
            return self._direct
        return self.continue_with_calls(calls)[1] or ""

    def answer(self, message, tool_results, errors):
        return self._direct or ""
