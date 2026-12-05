from functools import lru_cache

from app.core.config import get_settings
from app.providers.ai.base import AIProvider

_override: AIProvider | None = None


def get_ai_provider() -> AIProvider:
    """The Gemini provider (created once per process). Tests inject a double with
    `set_ai_provider`; there is no fallback, so a missing key fails loudly."""
    return _override if _override is not None else _gemini()


@lru_cache
def _gemini() -> AIProvider:
    from app.providers.ai.gemini import GeminiProvider

    settings = get_settings()
    if not settings.gemini_api_key.get_secret_value():
        raise RuntimeError("GEMINI_API_KEY is not set; add it to .env")
    return GeminiProvider(settings)


def set_ai_provider(provider: AIProvider | None) -> None:
    """Replace the provider for this process (test seam); None restores Gemini."""
    global _override
    _override = provider
