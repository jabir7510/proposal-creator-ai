"""Embeddings computed on this machine with fastembed (ONNX on the CPU): no key, no quota, no text
leaves the host. Used by every generation provider.

The model is loaded once per process, on first use (so Celery children load it after forking), and
runs in a worker thread so the event loop is never blocked.
"""

import asyncio
import threading
from functools import lru_cache
from typing import Protocol

from app.core.config import Settings, get_settings
from app.providers.ai.base import AIProviderError, EmbedKind

# Task prefixes required by nomic-embed-text.
PREFIXES = {EmbedKind.QUERY: "search_query: ", EmbedKind.DOCUMENT: "search_document: "}
# Padding makes memory grow with the batch: for 700-token chunks, batch 1 peaked near 650 MB and
# batch 16 near 2.6 GB, without being faster on a CPU.
INFERENCE_BATCH = 1


class EmbeddingModel(Protocol):
    def too_long(self, text: str) -> bool:
        """True when the model would silently cut the text."""

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class _FastEmbedModel:
    def __init__(self, settings: Settings) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(
            settings.local_embedding_model,
            cache_dir=settings.embedding_cache_dir or None,
            threads=settings.embedding_threads,
        )

    def too_long(self, text: str) -> bool:
        # The tokenizer truncates at the model limit and keeps the cut-off part as overflow.
        return bool(self._model.model.tokenizer.encode(text).overflowing)  # type: ignore[attr-defined]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(texts, batch_size=INFERENCE_BATCH)]


class LocalEmbedder:
    def __init__(self, settings: Settings, model: EmbeddingModel | None = None) -> None:
        self._settings = settings
        self.model_name = settings.local_embedding_model
        self.dimensions = settings.local_embedding_dimensions
        self._model = model
        # One inference at a time per process: bounds memory. Not asyncio: Celery runs each task
        # in a new event loop.
        self._lock = threading.Lock()

    def _embed_sync(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            if self._model is None:
                try:
                    self._model = _FastEmbedModel(self._settings)
                except Exception as exc:  # download, disk or model-name problems
                    raise AIProviderError("embedding_model_unavailable", retryable=True) from exc
            if any(self._model.too_long(t) for t in texts):
                raise AIProviderError("embedding_input_too_long", retryable=False)
            vectors = self._model.embed(texts)
        if len(vectors) != len(texts):
            raise AIProviderError("embedding_count_mismatch", retryable=False)
        if any(len(v) != self.dimensions for v in vectors):
            raise AIProviderError("embedding_dimension_mismatch", retryable=False)
        return vectors

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        """One vector per text, in order."""
        if not texts:
            return []
        return await asyncio.to_thread(self._embed_sync, [PREFIXES[kind] + t for t in texts])


@lru_cache
def get_local_embedder() -> LocalEmbedder:
    return LocalEmbedder(get_settings())


class LocalEmbeddings:
    """The embedding half of `AIProvider`, shared by the generation providers."""

    def __init__(self, embedder: LocalEmbedder | None = None) -> None:
        self._embedder = embedder or get_local_embedder()
        self.embedding_model = self._embedder.model_name
        self.embedding_dimensions = self._embedder.dimensions

    async def embed(
        self, texts: list[str], kind: EmbedKind, titles: list[str | None] | None = None
    ) -> list[list[float]]:
        # Titles are not embedded: the embedding cache is keyed by the text alone.
        return await self._embedder.embed(texts, kind)
