"""Safe, fixed provider and configuration failures."""

class AgentModelError(RuntimeError):
    """A model could not produce a usable response."""


MESSAGES = {
    "credential_rejected": "The provider rejected its environment API key. Check the key and restart the application after changing it.",
    "permission_denied": "This key cannot access the selected model. Check the model and account permissions.",
    "model_unavailable": "This key cannot access the selected model. Check the model and account permissions.",
    "provider_limit": "Provider limit reached. Check account quota or retry later. Existing configuration was not changed.",
    "provider_unavailable": "Connection could not be verified. Existing configuration was not changed.",
    "provider_timeout": "Connection timed out. Existing configuration was not changed.",
    "provider_protocol_error": "The provider returned an invalid response. Existing configuration was not changed.",
    "verification_inconclusive": "Connection could not be verified. Existing configuration was not changed.",
    "configuration_rejected": "The provider rejected this configuration. Check the model and account settings.",
    "configuration_conflict": "Configuration changed in another request. Review the current status and submit again.",
    "configuration_unmanaged": "This agent uses an injected model; setup is unavailable.",
    "offline_mode": "Offline mode active. Restart without HOTEL_AGENT_MODE=offline to enable live chat.",
    "invalid_key_format": "The environment API key is invalid. Correct it and restart the application.",
    "invalid_model": "Enter a valid model ID and try again. Existing configuration was not changed.",
    "not_configured": "Set this provider's API key in the environment and restart the application.",
    "internal_error": "The agent configuration could not be updated. Existing configuration was not changed.",
}

HTTP_STATUS = {
    "credential_rejected": 422, "permission_denied": 422, "model_unavailable": 422,
    "configuration_rejected": 422, "verification_inconclusive": 422,
    "provider_limit": 429, "provider_unavailable": 503, "provider_timeout": 504,
    "provider_protocol_error": 502, "configuration_conflict": 409,
    "configuration_unmanaged": 409, "offline_mode": 409, "not_configured": 409,
    "invalid_key_format": 400, "invalid_model": 400, "internal_error": 500,
}


class ProviderError(AgentModelError):
    def __init__(self, code: str):
        self.code = code if code in MESSAGES else "provider_unavailable"
        self.retryable = self.code in {"provider_limit", "provider_unavailable", "provider_timeout"}
        super().__init__(MESSAGES[self.code])


class ConfigurationError(ValueError):
    def __init__(self, code: str):
        self.code = code if code in MESSAGES else "internal_error"
        self.http_status = HTTP_STATUS[self.code]
        self.retryable = self.code in {"provider_limit", "provider_unavailable", "provider_timeout"}
        super().__init__(MESSAGES[self.code])
