from functools import lru_cache

from app.core.config import get_settings
from app.providers.ai.base import AIProvider


@lru_cache
def get_ai_provider() -> AIProvider:
    """No silent fallback: the configured provider is used or startup fails."""
    settings = get_settings()
    if settings.ai_provider == "gemini":
        from app.providers.ai.gemini import GeminiProvider

        return GeminiProvider(settings)
    from app.providers.ai.fake import FakeAIProvider

    return FakeAIProvider(settings.gemini_embedding_dimensions)
