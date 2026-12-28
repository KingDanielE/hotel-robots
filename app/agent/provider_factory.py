"""Provider selection and canonical environment/model names."""

from app.agent.anthropic_model import AnthropicMessagesAgentModel
from app.agent.gemini_model import GeminiGenerateContentAgentModel
from app.agent.openai_model import OpenAIResponsesAgentModel, UnavailableAgentModel
from app.agent.provider_errors import ProviderError

# The first entry is the default. These are UI suggestions, not an allowlist.
PROVIDER_MODEL_CHOICES = {
    "openai": ("gpt-5.4-mini-2026-03-17", "gpt-5.4"),
    "gemini": ("gemini-3.8-flash", "gemini-3.7-flash"),
    "anthropic": ("claude-sonnet-5", "claude-sonnet-4-6"),
}
DEFAULT_MODELS = {provider: models[0] for provider, models in PROVIDER_MODEL_CHOICES.items()}
KEY_VARIABLES = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY",
                 "anthropic": "ANTHROPIC_API_KEY"}
MODEL_VARIABLES = {"openai": "OPENAI_MODEL", "gemini": "GEMINI_MODEL",
                   "anthropic": "ANTHROPIC_MODEL"}


def make_agent_model(selection, *, result_callback=None):
    if selection is None:
        return UnavailableAgentModel("Live chat is not configured. Set the selected provider's API key in the environment and restart the application.")
    provider, key, model, base_url = selection
    kwargs = {"api_key": key, "model": model}
    if provider == "openai":
        adapter = OpenAIResponsesAgentModel(**kwargs, base_url=base_url)
    elif provider == "gemini":
        adapter = GeminiGenerateContentAgentModel(**kwargs)
    elif provider == "anthropic":
        adapter = AnthropicMessagesAgentModel(**kwargs)
    else:
        raise ProviderError("configuration_rejected")
    return adapter

