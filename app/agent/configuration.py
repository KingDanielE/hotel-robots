"""Startup environment credentials and revisioned, non-secret chat settings."""

import ipaddress
import re
import threading
from datetime import datetime, timezone
from uuid import uuid4
from urllib.parse import urlsplit

from app.agent.provider_errors import ConfigurationError
from app.agent.provider_factory import (DEFAULT_MODELS, PROVIDER_MODEL_CHOICES, KEY_VARIABLES, MODEL_VARIABLES,
                                        make_agent_model)
from app.agent.openai_model import UnavailableAgentModel
from app.agent.runner import HeuristicAgentModel

MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


def valid_key(value):
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in value.strip(" ")):
        raise ConfigurationError("invalid_key_format")
    key = value.strip(" ")
    if not 8 <= len(key) <= 4096:
        raise ConfigurationError("invalid_key_format")
    return key


def valid_model(value):
    if not isinstance(value, str) or not MODEL_PATTERN.fullmatch(value):
        raise ConfigurationError("invalid_model")
    return value


def valid_base_url(value):
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid OPENAI_BASE_URL")
    try:
        parsed = urlsplit(value)
        parsed.port
    except ValueError:
        raise ValueError("invalid OPENAI_BASE_URL") from None
    if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname or parsed.path not in {"", "/v1", "/v1/"}:
        raise ValueError("invalid OPENAI_BASE_URL")
    if parsed.scheme != "https":
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = parsed.hostname == "localhost"
        if parsed.scheme != "http" or not loopback:
            raise ValueError("invalid OPENAI_BASE_URL")
    return value.rstrip("/")


class _Record:
    def __init__(self, key, model, base_url):
        self.key, self.model, self.base_url = key, model, base_url
        self.verification = "unchecked"
        self.last_checked_at = None
        self.last_call_code = None

    def __repr__(self):
        return f"_Record(model={self.model!r}, key=[redacted])"

    def selection(self, provider):
        return (provider, self.key, self.model, self.base_url)


class TurnModelContext:
    def __init__(self, adapter, provider, model, credential_version, history_namespace):
        self.adapter, self.provider, self.model = adapter, provider, model
        self.credential_version, self.history_namespace = credential_version, history_namespace

    def __repr__(self):
        return f"TurnModelContext(provider={self.provider!r}, model={self.model!r}, key=[redacted])"


class AgentConfiguration:
    def __init__(self, *, mode="live", active_provider="openai", factory=None):
        if active_provider not in DEFAULT_MODELS:
            raise ValueError("invalid HOTEL_AGENT_PROVIDER")
        self._lock = threading.RLock()
        self.mode, self.active_provider = mode, active_provider
        self._factory = factory or make_agent_model
        self._environment = {p: None for p in DEFAULT_MODELS}
        self._models = dict(DEFAULT_MODELS)
        self._version = {p: 0 for p in DEFAULT_MODELS}
        self._env_invalid = set()
        self.instance_id = str(uuid4())
        self.revision = 0
        self.status_sequence = 0
        self.context_generation = 0

    @classmethod
    def from_environment(cls, environ, *, factory=None):
        mode = "offline" if environ.get("HOTEL_AGENT_MODE", "").strip().lower() == "offline" else "live"
        active = environ.get("HOTEL_AGENT_PROVIDER", "openai") or "openai"
        base = valid_base_url(environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))
        config = cls(mode=mode, active_provider=active, factory=factory)
        for provider in DEFAULT_MODELS:
            raw = environ.get(KEY_VARIABLES[provider], "")
            try:
                model = valid_model(environ.get(MODEL_VARIABLES[provider]) or DEFAULT_MODELS[provider])
                config._models[provider] = model
                if not raw:
                    continue
                key = valid_key(raw)
            except ConfigurationError:
                config._env_invalid.add(provider)
                continue
            config._environment[provider] = _Record(key, model, base if provider == "openai" else "")
        return config

    def _effective(self, provider):
        return self._environment[provider]

    def public_status(self):
        with self._lock:
            self.status_sequence += 1
            providers = {}
            for provider in DEFAULT_MODELS:
                record = self._effective(provider)
                providers[provider] = {
                    "configured": bool(record), "environment_variable": KEY_VARIABLES[provider],
                    "model": self._models[provider],
                    "model_options": list(PROVIDER_MODEL_CHOICES[provider]),
                    "verification": record.verification if record else "unchecked",
                    "last_checked_at": record.last_checked_at if record else None,
                    "last_attempt_code": "invalid_environment_configuration" if provider in self._env_invalid else None,
                    "last_call_code": record.last_call_code if record else None,
                    "endpoint_kind": "custom" if record and provider == "openai" and record.base_url != "https://api.openai.com/v1" else "official",
                }
            active = self._effective(self.active_provider)
            return {"instance_id": self.instance_id, "revision": self.revision,
                    "status_sequence": self.status_sequence, "mode": self.mode, "managed": True,
                    "active_provider": self.active_provider,
                    "chat_available": self.mode == "offline" or bool(active and active.verification != "rejected"),
                    "context_generation": self.context_generation,
                    "providers": providers}

    def capture_turn(self):
        with self._lock:
            if self.mode == "offline":
                return TurnModelContext(HeuristicAgentModel(), "offline", HeuristicAgentModel.model, 0, ("offline",))
            provider = self.active_provider
            record = self._effective(provider)
            if not record or record.verification == "rejected":
                reason = (f"{provider.title()} is not configured. Set {KEY_VARIABLES[provider]} in the "
                          "environment and restart the application." if not record else
                          "The selected provider rejected its environment configuration. Check its key and model.")
                adapter = UnavailableAgentModel(reason)
                return TurnModelContext(adapter, provider, self._models[provider], self._version[provider],
                                        (provider, self._models[provider], self._version[provider]))
            selection, version, model = record.selection(provider), self._version[provider], record.model
        try:
            adapter = self._factory(selection)
        except Exception:
            adapter = UnavailableAgentModel("The selected provider could not be initialized. Check its environment configuration.")
        return TurnModelContext(adapter, provider, model, version, (provider, model, version))

    def _begin(self, provider, expected_revision):
        with self._lock:
            if not isinstance(provider, str) or provider not in DEFAULT_MODELS:
                raise ConfigurationError("configuration_rejected")
            if type(expected_revision) is not int or expected_revision < 0 or expected_revision != self.revision:
                raise ConfigurationError("configuration_conflict")
            self.revision += 1
            return self.revision

    def set_model(self, provider, model, *, expected_revision):
        model = valid_model(model)
        with self._lock:
            self._begin(provider, expected_revision)
            if self._models[provider] != model:
                self._models[provider] = model
                record = self._environment[provider]
                if record:
                    record.model = model
                    record.verification = "unchecked"
                    record.last_call_code = None
                self._version[provider] += 1
                self.context_generation += 1
            return self.public_status()

    def activate(self, provider, *, expected_revision):
        with self._lock:
            self._begin(provider, expected_revision)
            if self.active_provider != provider:
                self.active_provider = provider
                self.context_generation += 1
            return self.public_status()

    def record_call_result(self, provider, credential_version, result_code):
        with self._lock:
            if provider not in DEFAULT_MODELS or self._version[provider] != credential_version:
                return
            record = self._effective(provider)
            if record:
                record.last_call_code = result_code
                if result_code in {"credential_rejected", "permission_denied", "model_unavailable"}:
                    record.verification = "rejected"
                elif result_code in {"provider_limit", "provider_unavailable", "provider_timeout"}:
                    record.verification = "unavailable"
                elif result_code is None:
                    record.verification = "verified"
                    record.last_checked_at = datetime.now(timezone.utc).isoformat()
