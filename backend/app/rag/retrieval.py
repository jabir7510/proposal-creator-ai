"""Hybrid retrieval: several focused queries -> Milvus hybrid search per query -> RRF across
queries -> dedupe by text hash -> hydrate from PostgreSQL under the same scope.

Hydration re-checks scope in SQL (workspace, domain, prospect; approved capabilities for the
catalogue), so a stale or wrong vector can never surface another tenant's text.
"""

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.domain.contracts import KnowledgeDomain, SourceType
from app.models.knowledge import Capability, CapabilityStatus, KnowledgeChunk
from app.providers.ai.base import EmbedKind
from app.rag.embeddings import EmbeddingService
from app.rag.vector_store import (
    CatalogScope,
    ProspectScope,
    SearchScope,
    VectorHit,
    VectorRepository,
    get_vector_repository,
)

RRF_K = 60
MAX_QUERIES = 8


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    domain: KnowledgeDomain
    source_type: SourceType
    source_id: uuid.UUID
    title: str | None
    text: str
    text_hash: str
    location: dict[str, object]
    score: float
    capability_key: str | None = None
    capability_name: str | None = None

    @property
    def label(self) -> str:
        return citation_label(self.title, self.source_type, self.location)


def citation_label(title: str | None, source_type: SourceType, location: dict[str, object]) -> str:
    """Short human citation, e.g. "RFP.pdf p.3" or "Sheet Requirements rows 2-9"."""
    name = (title or source_type.value).strip()[:120]
    parts = [name]
    if location.get("page"):
        parts.append(f"p.{location['page']}")
    if location.get("slide"):
        parts.append(f"slide {location['slide']}")
    if location.get("sheet"):
        parts.append(f"sheet {location['sheet']}")
    if location.get("row_start") is not None:
        end = location.get("row_end")
        parts.append(
            f"rows {location['row_start']}-{end}"
            if end not in (None, location["row_start"])
            else f"row {location['row_start']}"
        )
    elif location.get("url") and not title:
        parts = [str(location["url"])[:160]]
    return " ".join(parts)


def rrf_fuse(
    ranked_lists: Sequence[Sequence[uuid.UUID]], k: int = RRF_K
) -> list[tuple[uuid.UUID, float]]:
    """Reciprocal Rank Fusion; ties break on first appearance, so output is deterministic."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in ranked_lists:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    order = {item: i for i, item in enumerate(dict.fromkeys(x for r in ranked_lists for x in r))}
    return sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))


async def _hydrate(
    session: AsyncSession, scope: SearchScope, ids: list[uuid.UUID]
) -> dict[uuid.UUID, RetrievedChunk]:
    if not ids:
        return {}
    if isinstance(scope, ProspectScope):
        chunks = await session.scalars(
            select(KnowledgeChunk).where(
                KnowledgeChunk.workspace_id == scope.workspace_id,
                KnowledgeChunk.domain == KnowledgeDomain.PROSPECT,
                KnowledgeChunk.prospect_id == scope.prospect_id,
                KnowledgeChunk.id.in_(ids),
            )
        )
        rows: list[tuple[KnowledgeChunk, str | None, str | None]] = [
            (c, None, None) for c in chunks
        ]
    else:
        result = (
            await session.execute(
                select(KnowledgeChunk, Capability.key, Capability.name)
                .join(
                    Capability,
                    (Capability.workspace_id == KnowledgeChunk.workspace_id)
                    & (Capability.id == KnowledgeChunk.source_id)
                    & (Capability.revision == KnowledgeChunk.source_revision),
                )
                .where(
                    KnowledgeChunk.workspace_id == scope.workspace_id,
                    KnowledgeChunk.domain == KnowledgeDomain.PROVIDER_CATALOG,
                    Capability.status == CapabilityStatus.APPROVED,
                    KnowledgeChunk.id.in_(ids),
                )
            )
        ).all()
        rows = [(c, key, name) for c, key, name in result]
    return {
        c.id: RetrievedChunk(
            chunk_id=c.id,
            domain=c.domain,
            source_type=c.source_type,
            source_id=c.source_id,
            title=c.title,
            text=c.text,
            text_hash=c.text_hash,
            location=c.location,
            score=0.0,
            capability_key=key,
            capability_name=name,
        )
        for c, key, name in rows
    }


class Retriever:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        embeddings: EmbeddingService,
        vectors: VectorRepository | None = None,
    ) -> None:
        self._sm = sessionmaker
        self.embeddings = embeddings
        self.vectors = vectors or get_vector_repository()

    async def search(
        self, scope: SearchScope, queries: Sequence[str], top_k: int | None = None
    ) -> list[RetrievedChunk]:
        settings = get_settings()
        top_k = top_k or settings.rag_top_k
        queries = [q.strip() for q in dict.fromkeys(queries) if q and q.strip()][:MAX_QUERIES]
        if not queries:
            return []
        if not isinstance(scope, ProspectScope | CatalogScope):
            raise TypeError("typed scope required")
        vectors = await self.embeddings.embed(list(queries), EmbedKind.QUERY)
        semaphore = asyncio.Semaphore(4)

        async def one(text: str, vector: list[float]) -> list[VectorHit]:
            async with semaphore:
                return await self.vectors.hybrid_search(
                    scope,
                    text,
                    vector,
                    limit=settings.rag_candidate_k,
                    candidate_k=settings.rag_candidate_k,
                )

        results = await asyncio.gather(*(one(q, v) for q, v in zip(queries, vectors, strict=True)))
        fused = rrf_fuse([[h.chunk_id for h in hits] for hits in results])
        candidates = [cid for cid, _ in fused[: max(top_k * 3, top_k)]]
        async with self._sm() as session:
            chunks = await _hydrate(session, scope, candidates)
        out: list[RetrievedChunk] = []
        seen_hashes: set[str] = set()
        scores = dict(fused)
        for cid in candidates:
            chunk = chunks.get(cid)
            if chunk is None or chunk.text_hash in seen_hashes:
                continue
            seen_hashes.add(chunk.text_hash)
            out.append(RetrievedChunk(**{**chunk.__dict__, "score": round(scores[cid], 6)}))
            if len(out) >= top_k:
                break
        return out
