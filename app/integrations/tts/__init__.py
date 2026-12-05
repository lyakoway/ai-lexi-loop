"""TTS (text-to-speech) provider integrations.

Mirrors the LLM integrations layout: a provider protocol, an
OpenAI-compatible implementation with retries, a factory bound to
application settings, and best-effort call telemetry. Nothing here
knows about Telegram or the database cache (that lives in
``app.services.tts``).
"""

import httpx

from app.core.config import Settings
from app.integrations.tts.exceptions import (
    TtsConfigurationError,
    TtsError,
    TtsProviderError,
    TtsTransportError,
)
from app.integrations.tts.openai_compatible import OpenAiTtsProvider
from app.integrations.tts.provider import NullTtsProvider, TtsProvider

__all__ = [
    "NullTtsProvider",
    "OpenAiTtsProvider",
    "TtsConfigurationError",
    "TtsError",
    "TtsProvider",
    "TtsProviderError",
    "TtsTransportError",
    "build_tts_provider",
]


def build_tts_provider(
    settings: Settings, http_client: httpx.AsyncClient
) -> TtsProvider:
    """Compose the configured TTS provider from application settings.

    Called only when ``settings.tts_enabled`` is true and the settings
    have passed validation; the HTTP client lifecycle is owned by the
    application lifespan, not by this factory.
    """
    return OpenAiTtsProvider(
        http_client=http_client,
        base_url=settings.tts_base_url,
        api_key=settings.tts_api_key.get_secret_value(),
        model=settings.tts_model,
        default_voice=settings.tts_voice,
        timeout_seconds=settings.tts_timeout_seconds,
        retry_attempts=settings.tts_retry_attempts,
    )
