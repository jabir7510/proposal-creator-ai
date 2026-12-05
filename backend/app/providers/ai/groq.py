"""Groq generation provider (OpenAI-compatible HTTP API). Embeddings run locally (`local_embed`).

Groq limits tokens per minute, so every request is capped (`GROQ_MAX_REQUEST_TOKENS` covers input
plus the requested output) and a 429 is waited out as long as the `retry-after` header is short.
Neither keys nor prompt or answer text are ever logged.
"""

import asyncio
import json
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import structlog
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.providers.ai.base import (
    SYSTEM_POLICY,
    AIProviderError,
    StructuredRequest,
    Usage,
    model_label,
    render_prompt,
    request_tokens,
)
from app.providers.ai.local_embed import LocalEmbedder, LocalEmbeddings

log = structlog.get_logger("groq")
BASE_URL = "https://api.groq.com/openai/v1"
MAX_REPAIRS = 1
MAX_FAILURES = 3  # network errors and 5xx
MAX_RATE_WAITS = 8  # 429 responses per call
MAX_WAIT_SECONDS = 90  # a longer retry-after means a daily limit: give up
# Constraints strict mode does not need; Pydantic enforces all of them on the answer.
_UNSUPPORTED = frozenset(
    {
        "default",
        "title",
        "format",
        "pattern",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }
)


def strict_schema(node: Any, *, names: bool = False) -> Any:
    """A Pydantic JSON schema in the strict subset: every property required, no extra properties.
    `names` marks a mapping whose keys are property or definition names, not keywords."""
    if isinstance(node, list):
        return [strict_schema(n) for n in node]
    if not isinstance(node, dict):
        return node
    if names:
        return {k: strict_schema(v) for k, v in node.items()}
    out = {
        k: strict_schema(v, names=k in ("properties", "$defs"))
        for k, v in node.items()
        if k not in _UNSUPPORTED
    }
    if "const" in out:
        out["enum"] = [out.pop("const")]
    if "properties" in out:
        out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers["retry-after"]))
    except (KeyError, ValueError):
        return None


def _error_detail(response: httpx.Response) -> tuple[str, str]:
    try:
        error = response.json()["error"]
        return str(error.get("code") or ""), str(error.get("message") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return "", ""


class _BadOutput(Exception):
    """The API refused the generated JSON; one repair attempt is allowed. The text is the API's
    reason (a schema path), passed back to the model and never logged."""


class GroqProvider(LocalEmbeddings):
    name = "groq"

    def __init__(
        self,
        settings: Settings,
        embedder: LocalEmbedder | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(embedder)
        self._settings = settings
        self._transport = transport
        self._sleep = sleep
        self.model_name = model_label(settings.groq_analysis_model, settings.groq_reasoning_model)
        self.max_input_tokens: int | None = (
            settings.groq_max_request_tokens - settings.groq_max_output_tokens
        )

    def _body(self, request: StructuredRequest, schema: type[BaseModel]) -> dict[str, Any]:
        s = self._settings
        model = s.groq_reasoning_model if request.reasoning else s.groq_analysis_model
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_POLICY},
                {"role": "user", "content": render_prompt(request)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": True,
                    "schema": strict_schema(schema.model_json_schema()),
                },
            },
            "temperature": 0.2,
            "max_completion_tokens": s.groq_max_output_tokens,
        }
        if model.startswith("openai/gpt-oss"):
            # Reasoning tokens share the output limit.
            body["reasoning_effort"] = "low"
            body["include_reasoning"] = False
        return body

    async def _post(self, client: httpx.AsyncClient, body: dict[str, Any]) -> dict[str, Any]:
        failures = waits = 0
        while True:
            try:
                response = await client.post("/chat/completions", json=body)
            except httpx.TransportError as exc:  # includes timeouts
                failures += 1
                log.warning("groq_unreachable", error=type(exc).__name__)
                if failures >= MAX_FAILURES:
                    raise AIProviderError("ai_unavailable", retryable=True) from exc
                await self._sleep(2**failures + random.uniform(0, 1))  # noqa: S311
                continue
            status = response.status_code
            if status == 200:
                try:
                    data: dict[str, Any] = response.json()
                    data["choices"][0]["message"]
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    raise AIProviderError("ai_unavailable", retryable=True) from exc
                return data
            code, message = _error_detail(response)
            log.warning("groq_error", status=status, error_code=code or None)
            if status in (401, 403):
                raise AIProviderError("ai_auth_failed", retryable=False)
            if status == 413:
                raise AIProviderError("ai_request_too_large", retryable=False)
            if status == 429:
                delay = _retry_after(response)
                if delay is not None and delay > MAX_WAIT_SECONDS:
                    raise AIProviderError("ai_quota_exhausted", retryable=False)
                waits += 1
                if waits > MAX_RATE_WAITS:
                    raise AIProviderError("ai_rate_limited", retryable=True)
                delay = delay if delay is not None else min(60, 2**waits)
                log.warning("groq_rate_limited", status=status, waits=waits, delay_s=delay)
                await self._sleep(delay + random.uniform(0.5, 1.5))  # noqa: S311
                continue
            if status >= 500 or status in (408, 498):
                failures += 1
                log.warning("groq_transient_error", status=status, failures=failures)
                if failures >= MAX_FAILURES:
                    raise AIProviderError("ai_unavailable", retryable=True)
                await self._sleep(2**failures + random.uniform(0, 1))  # noqa: S311
                continue
            if status == 400 and (code == "json_validate_failed" or "schema" in message.lower()):
                if "max completion tokens" in message.lower():
                    raise AIProviderError("ai_output_truncated", retryable=False)
                if code == "json_validate_failed" or "generated json" in message.lower():
                    raise _BadOutput(message.split("Error:")[-1].strip()[:300])
            raise AIProviderError("ai_request_rejected", retryable=False)

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        s = self._settings
        key = s.groq_api_key.get_secret_value()
        if not key:
            raise AIProviderError("ai_key_missing", retryable=False)
        assert self.max_input_tokens is not None  # noqa: S101 - set in __init__
        if request_tokens(request, schema) > self.max_input_tokens:
            raise AIProviderError("ai_request_too_large", retryable=False)
        body = self._body(request, schema)
        usage = Usage(body["model"])
        prompt = body["messages"][1]["content"]
        started = time.monotonic()
        log.info(
            "groq_request_started",
            task=request.task,
            model=body["model"],
            sources=len(request.sources),
        )
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {key}"},
            timeout=s.groq_request_timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(MAX_REPAIRS + 1):
                problem = "the schema"
                try:
                    data = await self._post(client, body)
                except _BadOutput as exc:
                    problem = str(exc) or problem
                else:
                    spent = data.get("usage") or {}
                    usage.input_tokens += int(spent.get("prompt_tokens") or 0)
                    usage.output_tokens += int(spent.get("completion_tokens") or 0)
                    choice = data["choices"][0]
                    if choice.get("finish_reason") == "length":
                        raise AIProviderError("ai_output_truncated", retryable=False, usage=usage)
                    try:
                        content = choice["message"].get("content") or ""
                        parsed = schema.model_validate_json(content)
                        log.info(
                            "groq_request_finished",
                            task=request.task,
                            model=usage.model,
                            input_tokens=usage.input_tokens,
                            output_tokens=usage.output_tokens,
                            duration_ms=round((time.monotonic() - started) * 1000),
                        )
                        return parsed, usage
                    except ValidationError as exc:
                        problem = "; ".join(
                            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5]
                        )
                log.warning("groq_invalid_output", task=request.task, attempt=attempt)
                body["messages"] = [
                    body["messages"][0],
                    {
                        "role": "user",
                        "content": f"{prompt}\n\nYour previous answer did not match the output "
                        f"format ({json.dumps(problem)[:400]}). Return corrected JSON only.",
                    },
                ]
        raise AIProviderError("invalid_model_output", retryable=False, usage=usage)
