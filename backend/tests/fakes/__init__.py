"""Test doubles. Importing this package registers every fake generator."""

from tests.fakes import analysis, wbs  # noqa: F401
from tests.fakes.ai import FakeAIProvider, hashed_embedding, register_fake

__all__ = ["FakeAIProvider", "hashed_embedding", "register_fake"]
