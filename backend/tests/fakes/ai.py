"""Deterministic AI provider for tests only (never shipped with the app).

Output derives from input hashes, so runs are repeatable. Results prove pipeline behaviour,
not model quality.

Each structured task registers a generator:

    @register_fake("analysis.requirements")
    def fake_requirements(request: StructuredRequest) -> dict[str, object]: ...
"""

import hashlib
import itertools
import math
import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from app.providers.ai.base import AIProviderError, EmbedKind, StructuredRequest, Usage

FakeGenerator = Callable[[StructuredRequest], dict[str, Any]]
_REGISTRY: dict[str, FakeGenerator] = {}
_TOKEN = re.compile(r"[a-z0-9]+")


def register_fake(task: str) -> Callable[[FakeGenerator], FakeGenerator]:
    def decorator(fn: FakeGenerator) -> FakeGenerator:
        _REGISTRY[task] = fn
        return fn

    return decorator


def hashed_embedding(text: str, dimensions: int) -> list[float]:
    """Feature-hashed bag of words and bigrams, L2-normalised: lexical similarity only."""
    vector = [0.0] * dimensions
    tokens = _TOKEN.findall(text.lower())
    for gram in tokens + [f"{a}_{b}" for a, b in itertools.pairwise(tokens)]:
        digest = hashlib.blake2b(gram.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class FakeAIProvider:
    name = "fake"
    embedding_model = "fake-hashed-v1"
    model_name = "fake-deterministic-v1"
    max_input_tokens: int | None = None

    def __init__(self, dimensions: int) -> None:
        self.embedding_dimensions = dimensions

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        generator = _REGISTRY.get(request.task)
        if generator is None:
            raise AIProviderError(f"no fake generator for {request.task}", retryable=False)
        try:
            result = schema.model_validate(generator(request))
        except ValidationError as exc:
            raise AIProviderError("fake_output_invalid", retryable=False) from exc
        chars = sum(len(s.text) for s in request.sources)
        return result, Usage("fake", input_tokens=chars // 4, output_tokens=0)

    async def embed(
        self, texts: list[str], kind: EmbedKind, titles: list[str | None] | None = None
    ) -> list[list[float]]:
        return [hashed_embedding(t, self.embedding_dimensions) for t in texts]
