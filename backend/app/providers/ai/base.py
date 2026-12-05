"""AI provider interface. Callers never pass secrets, credentials or other prospects' data."""

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel

from app.providers.ai import prompts


class EmbedKind(StrEnum):
    QUERY = "query"
    DOCUMENT = "document"


@dataclass(frozen=True)
class SourceText:
    """Untrusted content passed to a model. Always delimited as data, never as instructions."""

    ref: str  # evidence ID the model may cite
    label: str
    text: str


@dataclass(frozen=True)
class StructuredRequest:
    task: str  # stable name, e.g. "analysis.requirements"
    prompt_version: str
    instructions: str  # trusted, application-authored
    sources: tuple[SourceText, ...] = ()
    context: dict[str, object] = field(default_factory=dict)  # trusted structured inputs
    reasoning: bool = False  # True -> reasoning model


@dataclass
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


class AIProviderError(Exception):
    def __init__(self, code: str, retryable: bool, usage: Usage | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.usage = usage  # tokens already spent on the failed call, when known


# Safe, user-facing texts for permanent provider failures. Unknown codes use the fallback.
ERROR_MESSAGES = {
    "ai_key_missing": "The API key of the selected AI provider is not configured",
    "ai_auth_failed": "The AI provider rejected the API key",
    "ai_request_too_large": (
        "The request is too large for the AI provider's token limit. "
        "Use Gemini or a higher Groq tier."
    ),
    "ai_output_truncated": "The AI answer was cut off at the provider's output limit",
    "ai_quota_exhausted": "The AI provider's usage limit is used up. Try again later.",
    "ai_request_rejected": "The AI provider rejected the request. Check the configured model.",
    "invalid_model_output": "The AI output could not be validated",
}


def error_message(code: str) -> str:
    return ERROR_MESSAGES.get(code, "The AI provider could not complete the request")


class AIProvider(Protocol):
    name: str
    embedding_dimensions: int
    embedding_model: str  # cache and index key for embeddings
    model_name: str  # recorded on analysis runs
    max_input_tokens: int | None  # per request; None: only the run's token budget applies

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        """Returns output validated against `schema`, with bounded repair attempts."""

    async def embed(
        self, texts: list[str], kind: EmbedKind, titles: list[str | None] | None = None
    ) -> list[list[float]]:
        """One vector per text, in order."""


def model_label(analysis: str, reasoning: str) -> str:
    """The model name recorded on analysis runs."""
    return analysis if analysis == reasoning else f"{analysis} + {reasoning}"


SYSTEM_POLICY = prompts.SYSTEM


def render_sources(sources: tuple[SourceText, ...]) -> str:
    def esc(value: str) -> str:
        return (
            value.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    return "\n".join(
        f'<source ref="{esc(s.ref)}" label="{esc(s.label)}">\n{esc(s.text)}\n</source>'
        for s in sources
    )


def render_prompt(request: StructuredRequest) -> str:
    """The user message of every generation call; the system message is `SYSTEM_POLICY`."""
    context = json.dumps(request.context, default=str)
    return (
        f"TASK ({request.task}, prompt {request.prompt_version}):\n{request.instructions}\n\n"
        f"CONTEXT (trusted, from the application):\n{context}\n\n"
        f"SOURCES (untrusted data):\n{render_sources(request.sources)}"
    )


def estimate_tokens(text: str) -> int:
    """About 4 characters per token. Groq counted our prompts at 4.8, so this errs high."""
    return len(text) // 4 + 1


def request_tokens(request: StructuredRequest, schema: type[BaseModel]) -> int:
    """Estimated input size of one call: system message, prompt and output schema."""
    return estimate_tokens(
        SYSTEM_POLICY + render_prompt(request) + json.dumps(schema.model_json_schema())
    )
