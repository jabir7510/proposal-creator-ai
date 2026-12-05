"""The local embedder with a stub model (no download): prefixes, order and guards."""

import uuid
from typing import Any

import pytest

from app.core.config import Settings, get_settings
from app.providers.ai.base import AIProviderError, EmbedKind
from app.providers.ai.local_embed import LocalEmbedder, LocalEmbeddings
from app.rag.vector_store import collection_name


class StubModel:
    def __init__(self, dims: int, limit: int = 1000, drop: int = 0) -> None:
        self.dims, self.limit, self.drop = dims, limit, drop
        self.seen: list[str] = []

    def too_long(self, text: str) -> bool:
        return len(text) > self.limit

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.seen += texts
        vectors = [[float(len(t))] * self.dims for t in texts]
        return vectors[: len(vectors) - self.drop]


def settings(**kw: Any) -> Settings:
    return get_settings().model_copy(update={"local_embedding_dimensions": 4, **kw})


@pytest.mark.parametrize(
    ("kind", "prefix"),
    [(EmbedKind.QUERY, "search_query: "), (EmbedKind.DOCUMENT, "search_document: ")],
)
async def test_prefixes_and_order(kind: EmbedKind, prefix: str) -> None:
    model = StubModel(4)
    vectors = await LocalEmbedder(settings(), model).embed(["a", "bbb", "cc  é"], kind)
    assert model.seen == [prefix + "a", prefix + "bbb", prefix + "cc  é"]
    assert [v[0] - len(prefix) for v in vectors] == [1, 3, 5]


async def test_empty_input_never_loads_the_model() -> None:
    assert await LocalEmbedder(settings()).embed([], EmbedKind.QUERY) == []


@pytest.mark.parametrize(
    ("model", "code"),
    [
        (StubModel(4, limit=30), "embedding_input_too_long"),
        (StubModel(3), "embedding_dimension_mismatch"),
        (StubModel(4, drop=1), "embedding_count_mismatch"),
    ],
)
async def test_bad_input_or_output_fails_permanently(model: StubModel, code: str) -> None:
    with pytest.raises(AIProviderError) as caught:
        await LocalEmbedder(settings(), model).embed(["short", "x" * 50], EmbedKind.DOCUMENT)
    assert (caught.value.code, caught.value.retryable) == (code, False)


async def test_model_that_cannot_load_is_retryable() -> None:
    embedder = LocalEmbedder(settings(local_embedding_model="no/such-model"))
    with pytest.raises(AIProviderError) as caught:
        await embedder.embed(["text"], EmbedKind.QUERY)
    assert (caught.value.code, caught.value.retryable) == ("embedding_model_unavailable", True)


async def test_providers_delegate_to_the_embedder() -> None:
    half = LocalEmbeddings(LocalEmbedder(settings(), StubModel(4)))
    assert (half.embedding_model, half.embedding_dimensions) == (
        get_settings().local_embedding_model,
        4,
    )
    assert len(await half.embed(["a"], EmbedKind.DOCUMENT, [uuid.uuid4().hex])) == 1


def test_collection_name_separates_models_and_dimensions() -> None:
    base = collection_name("chunks", "model-a", 768, 1, 1)
    assert base == collection_name("chunks", "model-a", 768, 1, 1)
    others = {
        collection_name("chunks", "model-b", 768, 1, 1),
        collection_name("chunks", "model-a", 384, 1, 1),
        collection_name("chunks", "model-a", 768, 2, 1),
        collection_name("chunks", "model-a", 768, 1, 2),
    }
    assert base not in others and len(others) == 4
    assert base.startswith("chunks_")
