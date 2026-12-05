"""Gemini request shape: one Content per text, one vector per text, or a clear error.

`gemini-embedding-2` merges a plain list of strings into one input and returns a single vector,
which broke live retrieval; the deterministic test double cannot catch that, so the request
shape is pinned here with a stub client (no network)."""

from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types
from pydantic import SecretStr

from app.core.config import get_settings
from app.providers.ai.base import AIProviderError, EmbedKind
from app.providers.ai.gemini import GeminiProvider


def provider(vectors_per_call: int | None) -> tuple[GeminiProvider, list[Any]]:
    settings = get_settings().model_copy(update={"gemini_embedding_batch_size": 2})
    calls: list[Any] = []
    dims = settings.gemini_embedding_dimensions

    async def embed_content(**kwargs: Any) -> Any:
        calls.append(kwargs["contents"])
        n = len(kwargs["contents"]) if vectors_per_call is None else vectors_per_call
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * dims)] * n)

    p = GeminiProvider(settings.model_copy(update={"gemini_api_key": SecretStr("test-key")}))
    p._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(embed_content=embed_content))
    )  # type: ignore[assignment]
    return p, calls


async def test_each_text_is_its_own_content_and_batches_are_split() -> None:
    p, calls = provider(None)
    vectors = await p.embed(["a", "b", "c"], EmbedKind.QUERY)
    assert len(vectors) == 3
    assert [len(c) for c in calls] == [2, 1]
    assert all(isinstance(item, types.Content) for batch in calls for item in batch)


async def test_fewer_vectors_than_texts_is_an_error() -> None:
    p, _ = provider(1)
    with pytest.raises(AIProviderError, match="embedding_count_mismatch"):
        await p.embed(["a", "b"], EmbedKind.DOCUMENT)
