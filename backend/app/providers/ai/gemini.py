"""Gemini generation provider (google-genai). Embeddings run locally (`local_embed`)."""

import asyncio
import random
import time
from typing import Any

import httpx
import structlog
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.providers.ai.base import (
    SYSTEM_POLICY,
    AIProviderError,
    StructuredRequest,
    Usage,
    model_label,
    render_prompt,
)
from app.providers.ai.local_embed import LocalEmbedder, LocalEmbeddings

log = structlog.get_logger("gemini")
MAX_REPAIRS = 1
MAX_ATTEMPTS = 4


def _error(exc: errors.APIError) -> AIProviderError:
    if exc.code in (401, 403) or (exc.code == 400 and "api key" in str(exc).lower()):
        return AIProviderError("ai_auth_failed", retryable=False)
    if exc.code in (429, 500, 502, 503, 504):
        return AIProviderError(f"gemini_{exc.code}", retryable=True)
    return AIProviderError("ai_request_rejected", retryable=False)


class GeminiProvider(LocalEmbeddings):
    name = "gemini"
    max_input_tokens: int | None = None

    def __init__(self, settings: Settings, embedder: LocalEmbedder | None = None) -> None:
        super().__init__(embedder)
        self._settings = settings
        self.model_name = model_label(
            settings.gemini_analysis_model, settings.gemini_reasoning_model
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: genai.Client | None = None
        self._semaphore = asyncio.Semaphore(settings.gemini_max_concurrency)

    def _api(self) -> genai.Client:
        """One client per event loop: Celery runs each task in a new loop, and async connections
        cannot move between loops."""
        key = self._settings.gemini_api_key.get_secret_value()
        if not key:
            raise AIProviderError("ai_key_missing", retryable=False)
        loop = asyncio.get_running_loop()
        if self._client is None or self._loop is not loop:
            self._client = genai.Client(
                api_key=key,
                http_options=types.HttpOptions(
                    timeout=self._settings.gemini_request_timeout_seconds * 1000
                ),
            )
            self._loop = loop
            self._semaphore = asyncio.Semaphore(self._settings.gemini_max_concurrency)
        return self._client

    async def _call(self, **kwargs: Any) -> Any:
        client = self._api()
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            try:
                async with self._semaphore:
                    return await client.aio.models.generate_content(**kwargs)
            except errors.APIError as exc:
                error = _error(exc)
                if not error.retryable or last:
                    log.warning("gemini_error", status=exc.code)
                    raise error from exc
            except (httpx.TransportError, TimeoutError, ConnectionError) as exc:
                log.warning("gemini_transport_error", attempt=attempt, error=type(exc).__name__)
                if last:
                    raise AIProviderError("ai_unavailable", retryable=True) from exc
            log.info("gemini_retrying", attempt=attempt + 1)
            await asyncio.sleep(min(30, 2**attempt) + random.uniform(0, 1))  # noqa: S311
        raise AIProviderError("ai_unavailable", retryable=True)  # pragma: no cover

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        s = self._settings
        model = s.gemini_reasoning_model if request.reasoning else s.gemini_analysis_model
        prompt = render_prompt(request)
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_POLICY,
            response_mime_type="application/json",
            response_json_schema=schema.model_json_schema(),
            temperature=0.2,
        )
        usage = Usage(model)
        contents: list[Any] = [prompt]
        started = time.monotonic()
        log.info(
            "gemini_request_started",
            task=request.task,
            model=model,
            sources=len(request.sources),
        )
        for attempt in range(MAX_REPAIRS + 1):
            response = await self._call(model=model, contents=contents, config=config)
            meta = response.usage_metadata
            if meta:
                usage.input_tokens += meta.prompt_token_count or 0
                usage.output_tokens += meta.candidates_token_count or 0
            try:
                parsed = schema.model_validate_json(response.text or "")
                log.info(
                    "gemini_request_finished",
                    task=request.task,
                    model=model,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    duration_ms=round((time.monotonic() - started) * 1000),
                )
                return parsed, usage
            except ValidationError as exc:
                log.warning("gemini_invalid_output", task=request.task, attempt=attempt)
                contents = [
                    prompt,
                    f"Your previous output was invalid JSON for the schema: "
                    f"{exc.error_count()} errors. Return corrected JSON only.",
                ]
        raise AIProviderError("invalid_model_output", retryable=False, usage=usage)
