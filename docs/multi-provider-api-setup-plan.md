# Multi-provider chat configuration

The earlier plan for entering API keys in the browser was superseded. The implemented credential path is environment-only.

| Provider | Credential variable | Startup model variable | Default model |
| --- | --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | `OPENAI_MODEL` | `gpt-5.4-mini-2026-03-17` |
| Google Gemini | `GEMINI_API_KEY` | `GEMINI_MODEL` | `gemini-3.8-flash` |
| Anthropic / Claude | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` | `claude-sonnet-5` |

`app/agent/configuration.py` captures credentials from these variables when the process starts. `app/agent/provider_factory.py` owns the recommended model lists. The browser can select a provider and model, including a custom model ID; it cannot submit or replace a credential. The setup status exposes only whether a provider is configured and the name of its environment variable.

Only `POST /agent/v1/configuration/active` and `POST /agent/v1/configuration/model` mutate chat settings. Both require the local setup token and a revision. Unknown fields, including `api_key`, are rejected without echoing values. Selecting an unconfigured provider leaves live chat unavailable and never triggers a provider fallback. `HOTEL_AGENT_MODE=offline` remains an explicit deterministic demo mode.

The runner constructs a fresh provider adapter for each chat turn using the selected model and that provider's captured environment key. Provider/model choices are process-local; keys and choices are not persisted by the application. Changing a key requires restarting the process.
