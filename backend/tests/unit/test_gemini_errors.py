"""Gemini failures become safe provider errors; the client never outlives its event loop."""

import asyncio
from typing import Any

import httpx
import pytest
from google.genai import errors
from pydantic import BaseModel, SecretStr

from app.core.config import get_settings
from app.providers.ai import gemini
from app.providers.ai.base import AIProviderError, StructuredRequest
from app.providers.ai.local_embed import LocalEmbedder

REQUEST = StructuredRequest(task="t.test", prompt_version="v1", instructions="Answer.")


class Answer(BaseModel):
    ok: bool


def provider(key: str = "test-key") -> gemini.GeminiProvider:
    settings = get_settings().model_copy(update={"gemini_api_key": SecretStr(key)})
    return gemini.GeminiProvider(settings, embedder=LocalEmbedder(settings))


def failing(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> tuple[gemini.GeminiProvider, list[Any]]:
    calls: list[Any] = []

    async def generate_content(**kwargs: Any) -> Any:
        calls.append(kwargs)
        raise exc

    async def no_sleep(_: float) -> None:
        return None

    p = provider()
    client = type("C", (), {})()
    client.aio = type("A", (), {})()
    client.aio.models = type("M", (), {"generate_content": staticmethod(generate_content)})()
    monkeypatch.setattr(p, "_api", lambda: client)
    monkeypatch.setattr("app.providers.ai.gemini.asyncio.sleep", no_sleep)
    return p, calls


def api_error(status: int, message: str = "x") -> errors.APIError:
    return errors.APIError(status, {"error": {"code": status, "message": message}})


@pytest.mark.parametrize(
    ("exc", "code", "retryable", "attempts"),
    [
        (httpx.ReadTimeout("slow"), "ai_unavailable", True, 4),
        (httpx.ConnectError("down"), "ai_unavailable", True, 4),
        (api_error(503), "gemini_503", True, 4),
        (api_error(429), "gemini_429", True, 4),
        (api_error(401), "ai_auth_failed", False, 1),
        (api_error(400, "API key not valid."), "ai_auth_failed", False, 1),
        (api_error(404), "ai_request_rejected", False, 1),
    ],
)
async def test_errors_are_mapped(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, code: str, retryable: bool, attempts: int
) -> None:
    p, calls = failing(monkeypatch, exc)
    with pytest.raises(AIProviderError) as caught:
        await p.generate(REQUEST, Answer)
    assert (caught.value.code, caught.value.retryable) == (code, retryable)
    assert len(calls) == attempts


async def test_missing_key_fails_safely() -> None:
    with pytest.raises(AIProviderError) as caught:
        await provider("").generate(REQUEST, Answer)
    assert caught.value.code == "ai_key_missing"


def test_each_event_loop_gets_its_own_client() -> None:
    p = provider()

    async def current() -> tuple[object, object]:
        return p._api(), p._api()

    first, again = asyncio.run(current())
    second, _ = asyncio.run(current())
    assert first is again and first is not second
