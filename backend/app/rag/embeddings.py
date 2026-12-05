"""Embeddings with a PostgreSQL cache keyed by (model, dimensions, kind, normalised text hash).

Cache reads and writes use short transactions of their own; no transaction is held while the
provider is called.
"""

import array
from collections.abc import Sequence

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.models.knowledge import EmbeddingCacheEntry
from app.providers.ai import get_ai_provider
from app.providers.ai.base import AIProvider, EmbedKind
from app.rag.chunker import normalise, text_hash

FAKE_EMBEDDING_MODEL = "fake-hashed-v1"


def embedding_model_id(provider: AIProvider) -> str:
    if provider.name == "fake":
        return FAKE_EMBEDDING_MODEL
    return get_settings().gemini_embedding_model


def pack(vector: Sequence[float]) -> bytes:
    return array.array("f", vector).tobytes()


def unpack(data: bytes) -> list[float]:
    values = array.array("f")
    values.frombytes(data)
    return values.tolist()


class EmbeddingService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        provider: AIProvider | None = None,
        batch_size: int | None = None,
    ) -> None:
        self._sm = sessionmaker
        self.provider = provider or get_ai_provider()
        self.model = embedding_model_id(self.provider)
        self.dimensions = self.provider.embedding_dimensions
        self.batch_size = batch_size or get_settings().gemini_embedding_batch_size
        self.cache_hits = 0
        self.cache_misses = 0

    async def embed(
        self, texts: list[str], kind: EmbedKind, titles: list[str | None] | None = None
    ) -> list[list[float]]:
        """One vector per input text, in order. Identical texts are embedded once."""
        if not texts:
            return []
        hashes = [text_hash(t) for t in texts]
        found = await self._lookup(set(hashes), kind)
        self.cache_hits += sum(1 for h in hashes if h in found)
        missing: dict[str, tuple[str, str | None]] = {}
        for i, h in enumerate(hashes):
            if h not in found and h not in missing:
                missing[h] = (normalise(texts[i]), titles[i] if titles else None)
        self.cache_misses += len(missing)
        items = list(missing.items())
        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            vectors = await self.provider.embed(
                [text for _, (text, _) in batch], kind, [title for _, (_, title) in batch]
            )
            if len(vectors) != len(batch):
                raise ValueError("provider returned a different number of vectors")
            # float32 round trip: fresh and cached vectors are bit-identical (deterministic).
            new = {h: unpack(pack(v)) for (h, _), v in zip(batch, vectors, strict=True)}
            await self._store(new, kind)
            found.update(new)
        return [found[h] for h in hashes]

    async def _lookup(self, hashes: set[str], kind: EmbedKind) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        ordered = sorted(hashes)
        async with self._sm() as session:
            for start in range(0, len(ordered), 500):
                part = ordered[start : start + 500]
                rows = await session.execute(
                    select(EmbeddingCacheEntry.text_hash, EmbeddingCacheEntry.vector).where(
                        tuple_(
                            EmbeddingCacheEntry.model,
                            EmbeddingCacheEntry.dimensions,
                            EmbeddingCacheEntry.kind,
                        )
                        == tuple_(self.model, self.dimensions, kind.value),
                        EmbeddingCacheEntry.text_hash.in_(part),
                    )
                )
                out.update({h: unpack(v) for h, v in rows})
        return out

    async def _store(self, vectors: dict[str, list[float]], kind: EmbedKind) -> None:
        if not vectors:
            return
        async with self._sm() as session:
            await session.execute(
                insert(EmbeddingCacheEntry)
                .values(
                    [
                        {
                            "model": self.model,
                            "dimensions": self.dimensions,
                            "kind": kind.value,
                            "text_hash": h,
                            "vector": pack(v),
                        }
                        for h, v in vectors.items()
                    ]
                )
                .on_conflict_do_nothing()
            )
            await session.commit()
