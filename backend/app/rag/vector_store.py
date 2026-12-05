"""Milvus vector repository: the ONLY place that builds vector filter expressions.

Callers pass typed scopes created on the server from a verified principal; filter strings are
assembled here from UUIDs and enums only. One collection holds a dense vector and a BM25 sparse
vector produced by a Milvus function; hybrid search fuses both with RRF.

pymilvus is synchronous, so calls run in a worker thread; one client per process.
"""

import asyncio
import hashlib
import threading
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import structlog
from pymilvus import (  # type: ignore[import-untyped]
    AnnSearchRequest,
    DataType,
    Function,
    FunctionType,
    MilvusClient,
    RRFRanker,
)

from app.core.config import get_settings
from app.domain.contracts import KnowledgeDomain, SourceType

log = structlog.get_logger("vector_store")
TEXT_MAX_BYTES = 32_768
RRF_K = 60
CALL_TIMEOUT = 20.0


class ScopeError(ValueError):
    """A search or delete was attempted without the mandatory tenant/prospect scope."""


@dataclass(frozen=True)
class ProspectScope:
    """Chunks of one prospect. The prospect must already be authorised in PostgreSQL."""

    workspace_id: uuid.UUID
    prospect_id: uuid.UUID

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, uuid.UUID):
            raise ScopeError("workspace_id is required")
        if not isinstance(self.prospect_id, uuid.UUID):
            raise ScopeError("A prospect search requires a prospect_id")


@dataclass(frozen=True)
class CatalogScope:
    """Approved provider capabilities of one workspace."""

    workspace_id: uuid.UUID

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, uuid.UUID):
            raise ScopeError("workspace_id is required")


@dataclass(frozen=True)
class WorkspaceScope:
    """Every chunk of one workspace. Used only by the scoped demo reset."""

    workspace_id: uuid.UUID

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, uuid.UUID):
            raise ScopeError("workspace_id is required")


SearchScope = ProspectScope | CatalogScope


def search_scope(
    domain: KnowledgeDomain, workspace_id: uuid.UUID, prospect_id: uuid.UUID | None
) -> SearchScope:
    if domain == KnowledgeDomain.PROSPECT:
        if prospect_id is None:
            raise ScopeError("A prospect search requires a prospect_id")
        return ProspectScope(workspace_id, prospect_id)
    return CatalogScope(workspace_id)


@dataclass(frozen=True)
class SourceScope:
    """Exact identity of one indexed source, used for replace and purge."""

    workspace_id: uuid.UUID
    source_id: uuid.UUID
    prospect_id: uuid.UUID | None

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, uuid.UUID) or not isinstance(
            self.source_id, uuid.UUID
        ):
            raise ScopeError("workspace_id and source_id are required")


@dataclass(frozen=True)
class VectorRow:
    chunk_id: uuid.UUID
    workspace_id: uuid.UUID
    prospect_id: uuid.UUID | None
    domain: KnowledgeDomain
    source_type: SourceType
    source_id: uuid.UUID
    source_revision: int
    catalog_status: str  # "approved" | "draft" | "rejected"; "n/a" for prospect chunks
    chunk_hash: str
    text: str
    dense: list[float]


@dataclass(frozen=True)
class VectorHit:
    chunk_id: uuid.UUID
    score: float


def _q(value: uuid.UUID | str) -> str:
    """Quotes a UUID or enum value for a Milvus expression. Free text is never accepted."""
    text = str(value)
    if isinstance(value, uuid.UUID) or text.replace("_", "").isalnum():
        return f'"{text}"'
    raise ScopeError("unsafe filter value")


def _scope_filter(scope: SearchScope) -> str:
    if isinstance(scope, ProspectScope):
        return (
            f"workspace_id == {_q(scope.workspace_id)} "
            f"and domain == {_q(KnowledgeDomain.PROSPECT.value)} "
            f"and prospect_id == {_q(scope.prospect_id)}"
        )
    if isinstance(scope, CatalogScope):
        return (
            f"workspace_id == {_q(scope.workspace_id)} "
            f"and domain == {_q(KnowledgeDomain.PROVIDER_CATALOG.value)} "
            f'and catalog_status == "approved"'
        )
    raise ScopeError("unknown scope")


def _source_filter(scope: SourceScope) -> str:
    prospect = _q(scope.prospect_id) if scope.prospect_id else '""'
    return (
        f"workspace_id == {_q(scope.workspace_id)} and source_id == {_q(scope.source_id)} "
        f"and prospect_id == {prospect}"
    )


def _truncate(text: str) -> str:
    data = text.encode()
    if len(data) <= TEXT_MAX_BYTES:
        return text
    return data[:TEXT_MAX_BYTES].decode(errors="ignore")


class VectorRepository:
    def __init__(self, client: MilvusClient, collection: str, dimensions: int) -> None:
        self._client = client
        self.collection = collection
        self.dimensions = dimensions
        self._ready = False
        self._lock = threading.Lock()  # not asyncio: Celery runs each task in a new loop

    # ------------------------------------------------------------------ collection lifecycle

    def _create_sync(self) -> None:
        c = self._client
        if c.has_collection(self.collection, timeout=CALL_TIMEOUT):
            info = c.describe_collection(self.collection, timeout=CALL_TIMEOUT)
            dims = {f["name"]: f.get("params", {}).get("dim") for f in info.get("fields", [])}
            if int(dims.get("dense") or 0) != self.dimensions:
                raise RuntimeError(
                    f"Milvus collection {self.collection} has a different embedding dimension; "
                    "create a new collection version"
                )
            c.load_collection(self.collection, timeout=CALL_TIMEOUT)
            return
        schema = c.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=36)
        for name in ("workspace_id", "prospect_id", "source_id"):
            schema.add_field(name, DataType.VARCHAR, max_length=36)
        schema.add_field("domain", DataType.VARCHAR, max_length=32)
        schema.add_field("source_type", DataType.VARCHAR, max_length=32)
        schema.add_field("source_revision", DataType.INT64)
        schema.add_field("catalog_status", DataType.VARCHAR, max_length=16)
        schema.add_field("chunk_hash", DataType.VARCHAR, max_length=64)
        schema.add_field("created_at", DataType.INT64)
        schema.add_field("text", DataType.VARCHAR, max_length=TEXT_MAX_BYTES, enable_analyzer=True)
        schema.add_field("dense", DataType.FLOAT_VECTOR, dim=self.dimensions)
        schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_function(
            Function(
                name="text_bm25",
                function_type=FunctionType.BM25,
                input_field_names=["text"],
                output_field_names=["sparse"],
            )
        )
        index = c.prepare_index_params()
        index.add_index("dense", index_type="AUTOINDEX", metric_type="COSINE")
        index.add_index("sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
        for name in ("workspace_id", "prospect_id", "source_id", "domain", "catalog_status"):
            index.add_index(name, index_type="INVERTED")
        c.create_collection(
            self.collection,
            schema=schema,
            index_params=index,
            consistency_level="Strong",
            timeout=CALL_TIMEOUT,
        )
        log.info("milvus_collection_created", collection=self.collection)

    def _ensure_sync(self) -> None:
        with self._lock:
            if not self._ready:
                self._create_sync()
                self._ready = True

    async def ensure_collection(self) -> None:
        if not self._ready:
            await asyncio.to_thread(self._ensure_sync)

    async def drop_collection(self) -> None:
        await asyncio.to_thread(self._client.drop_collection, self.collection)
        self._ready = False

    # ------------------------------------------------------------------ writes

    async def upsert(self, rows: list[VectorRow]) -> None:
        if not rows:
            return
        await self.ensure_collection()
        now = int(time.time())
        data: list[dict[str, Any]] = [
            {
                "id": str(r.chunk_id),
                "workspace_id": str(r.workspace_id),
                "prospect_id": str(r.prospect_id) if r.prospect_id else "",
                "source_id": str(r.source_id),
                "domain": r.domain.value,
                "source_type": r.source_type.value,
                "source_revision": r.source_revision,
                "catalog_status": r.catalog_status,
                "chunk_hash": r.chunk_hash,
                "created_at": now,
                "text": _truncate(r.text),
                "dense": r.dense,
            }
            for r in rows
        ]
        for start in range(0, len(data), 200):
            await asyncio.to_thread(
                self._client.upsert,
                self.collection,
                data[start : start + 200],
                timeout=CALL_TIMEOUT,
            )

    async def delete_source(
        self, scope: SourceScope, keep_ids: list[uuid.UUID] | None = None
    ) -> int:
        """Deletes a source's vectors by exact filter, except `keep_ids` (the new revision)."""
        await self.ensure_collection()
        expr = _source_filter(scope)
        if keep_ids:
            expr += " and not (id in [" + ", ".join(_q(i) for i in keep_ids) + "])"
        result = await asyncio.to_thread(
            self._client.delete, self.collection, filter=expr, timeout=CALL_TIMEOUT
        )
        return int(result.get("delete_count", 0)) if isinstance(result, dict) else 0

    async def delete_workspace_prospect(
        self, workspace_id: uuid.UUID, prospect_id: uuid.UUID
    ) -> None:
        """Retention purge of one prospect's vectors."""
        scope = ProspectScope(workspace_id, prospect_id)
        await self.ensure_collection()
        await asyncio.to_thread(
            self._client.delete,
            self.collection,
            filter=_scope_filter(scope),
            timeout=CALL_TIMEOUT,
        )

    async def delete_workspace(self, scope: WorkspaceScope) -> None:
        """Deletes all vectors of one workspace (demo reset); the filter is built here."""
        if not isinstance(scope, WorkspaceScope):
            raise ScopeError("A typed workspace scope is required")
        await self.ensure_collection()
        await asyncio.to_thread(
            self._client.delete,
            self.collection,
            filter=f"workspace_id == {_q(scope.workspace_id)}",
            timeout=CALL_TIMEOUT,
        )

    async def count_workspace(self, scope: WorkspaceScope) -> int:
        """Number of vectors of one workspace (reset dry run and tests)."""
        await self.ensure_collection()
        rows = await asyncio.to_thread(
            self._client.query,
            self.collection,
            filter=f"workspace_id == {_q(scope.workspace_id)}",
            output_fields=["id"],
            timeout=CALL_TIMEOUT,
        )
        return len(rows)

    # ------------------------------------------------------------------ reads

    async def hybrid_search(
        self,
        scope: SearchScope,
        query_text: str,
        query_vector: list[float],
        limit: int,
        candidate_k: int,
    ) -> list[VectorHit]:
        """Dense + BM25 search under the scope filter, fused with RRF."""
        if not isinstance(scope, ProspectScope | CatalogScope):
            raise ScopeError("A typed search scope is required")
        await self.ensure_collection()
        expr = _scope_filter(scope)
        requests = [
            AnnSearchRequest(
                [query_vector], "dense", {"metric_type": "COSINE"}, limit=candidate_k, expr=expr
            ),
            AnnSearchRequest(
                [query_text], "sparse", {"metric_type": "BM25"}, limit=candidate_k, expr=expr
            ),
        ]
        result = await asyncio.to_thread(
            self._client.hybrid_search,
            self.collection,
            requests,
            RRFRanker(RRF_K),
            limit=limit,
            output_fields=["id"],
            timeout=CALL_TIMEOUT,
        )
        hits = result[0] if result else []
        return [VectorHit(uuid.UUID(str(h["id"])), float(h["distance"])) for h in hits]

    async def count_source(self, scope: SourceScope) -> int:
        """Number of vectors stored for one source (tests and diagnostics)."""
        await self.ensure_collection()
        rows = await asyncio.to_thread(
            self._client.query,
            self.collection,
            filter=_source_filter(scope),
            output_fields=["id"],
            timeout=CALL_TIMEOUT,
        )
        return len(rows)


@lru_cache
def _client(uri: str) -> MilvusClient:
    settings = get_settings()
    token = settings.milvus_token.get_secret_value()
    return MilvusClient(uri=uri, token=token, timeout=CALL_TIMEOUT)


def collection_name(base: str, model: str, dimensions: int, *versions: int) -> str:
    """`<base>_<hash of model, dimensions and schema versions>`: vectors of different embedding
    models can never share a collection. Older collections are left untouched."""
    key = "|".join([model, str(dimensions), *map(str, versions)])
    return f"{base}_{hashlib.sha256(key.encode()).hexdigest()[:8]}"


@lru_cache
def get_vector_repository() -> VectorRepository:
    from app.providers.ai import get_ai_provider

    settings = get_settings()
    provider = get_ai_provider()
    return VectorRepository(
        _client(settings.milvus_uri),
        collection_name(
            settings.milvus_collection,
            provider.embedding_model,
            provider.embedding_dimensions,
            settings.milvus_schema_version,
            settings.embedding_schema_version,
        ),
        provider.embedding_dimensions,
    )
