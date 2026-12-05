from functools import lru_cache

from app.core.config import get_settings
from app.providers.ai.base import AIProvider

_override: AIProvider | None = None


def get_ai_provider() -> AIProvider:
    """The provider selected by AI_PROVIDER (created once per process). Embeddings run locally in
    both. Tests inject a double with `set_ai_provider`; there is no fallback between providers."""
    return _override if _override is not None else _selected()


@lru_cache
def _selected() -> AIProvider:
    settings = get_settings()
    if settings.ai_provider == "groq":
        from app.providers.ai.groq import GroqProvider

        return GroqProvider(settings)
    from app.providers.ai.gemini import GeminiProvider

    return GeminiProvider(settings)


def reset_ai_provider() -> None:
    """Forget the created provider (tests that change settings)."""
    _selected.cache_clear()


def set_ai_provider(provider: AIProvider | None) -> None:
    """Replace the provider for this process (test seam); None restores the configured one."""
    global _override
    _override = provider
