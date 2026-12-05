"""Gemini provider (google-genai). Unverified until a GEMINI_API_KEY is configured."""

import asyncio
import json
import random
from typing import Any

import structlog
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.providers.ai.base import (
    SYSTEM_POLICY,
    AIProviderError,
    EmbedKind,
    StructuredRequest,
    Usage,
    render_sources,
)

log = structlog.get_logger("gemini")
MAX_REPAIRS = 1
EMBED_TOKEN_LIMIT = 8192  # gemini-embedding-2 silently truncates beyond this


def estimate_tokens(text: str) -> int:
    """Conservative estimate (about 3 characters per token)."""
    return len(text) // 3 + 1


class GeminiProvider:
    name = "gemini"

    def __init__(self, settings: Settings) -> None:
        self._client = genai.Client(
            api_key=settings.gemini_api_key.get_secret_value(),
            http_options=types.HttpOptions(timeout=settings.gemini_request_timeout_seconds * 1000),
        )
        self._settings = settings
        self.embedding_dimensions = settings.gemini_embedding_dimensions
        self.embedding_model = settings.gemini_embedding_model
        self.model_name = f"{settings.gemini_analysis_model}/{settings.gemini_reasoning_model}"
        self._semaphore = asyncio.Semaphore(settings.gemini_max_concurrency)

    async def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        for attempt in range(4):
            try:
                async with self._semaphore:
                    return await fn(*args, **kwargs)
            except errors.APIError as exc:
                retryable = exc.code in (429, 500, 502, 503, 504)
                if not retryable or attempt == 3:
                    raise AIProviderError(f"gemini_{exc.code}", retryable=retryable) from exc
                await asyncio.sleep(min(30, 2**attempt) + random.uniform(0, 1))  # noqa: S311
        raise AIProviderError("gemini_unavailable", retryable=True)

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        s = self._settings
        model = s.gemini_reasoning_model if request.reasoning else s.gemini_analysis_model
        context = json.dumps(request.context, default=str)
        prompt = (
            f"TASK ({request.task}, prompt {request.prompt_version}):\n{request.instructions}\n\n"
            f"CONTEXT (trusted, from the application):\n{context}\n\n"
            f"SOURCES (untrusted data):\n{render_sources(request.sources)}"
        )
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_POLICY,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
            temperature=0.2,
        )
        usage = Usage(model)
        contents: list[Any] = [prompt]
        for attempt in range(MAX_REPAIRS + 1):
            response = await self._call(
                self._client.aio.models.generate_content,
                model=model,
                contents=contents,
                config=config,
            )
            meta = response.usage_metadata
            if meta:
                usage.input_tokens += meta.prompt_token_count or 0
                usage.output_tokens += meta.candidates_token_count or 0
            try:
                return schema.model_validate_json(response.text or ""), usage
            except ValidationError as exc:
                log.warning("gemini_invalid_output", task=request.task, attempt=attempt)
                contents = [
                    prompt,
                    f"Your previous output was invalid JSON for the schema: "
                    f"{exc.error_count()} errors. Return corrected JSON only.",
                ]
        raise AIProviderError("invalid_model_output", retryable=False)

    async def embed(
        self, texts: list[str], kind: EmbedKind, titles: list[str | None] | None = None
    ) -> list[list[float]]:
        s = self._settings
        prepared = []
        for i, text in enumerate(texts):
            if estimate_tokens(text) > EMBED_TOKEN_LIMIT:
                raise AIProviderError("embedding_input_too_long", retryable=False)
            if kind == EmbedKind.QUERY:
                prepared.append(f"task: search result | query: {text}")
            else:
                title = (titles[i] if titles else None) or "none"
                prepared.append(f"title: {title} | text: {text}")
        vectors: list[list[float]] = []
        for start in range(0, len(prepared), s.gemini_embedding_batch_size):
            batch = prepared[start : start + s.gemini_embedding_batch_size]
            response = await self._call(
                self._client.aio.models.embed_content,
                model=s.gemini_embedding_model,
                # One Content per text: gemini-embedding-2 merges a plain list of strings into a
                # single multimodal input and returns one vector for the whole batch.
                contents=[types.Content(parts=[types.Part(text=t)]) for t in batch],
                config=types.EmbedContentConfig(
                    output_dimensionality=s.gemini_embedding_dimensions
                ),
            )
            embeddings = response.embeddings or []
            if len(embeddings) != len(batch):
                raise AIProviderError("embedding_count_mismatch", retryable=False)
            for embedding in embeddings:
                values = list(embedding.values or [])
                if len(values) != s.gemini_embedding_dimensions:
                    raise AIProviderError("embedding_dimension_mismatch", retryable=False)
                vectors.append(values)
        return vectors
