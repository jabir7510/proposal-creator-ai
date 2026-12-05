import os

# Tests never read a developer's .env values for these safety-relevant settings.
os.environ["APP_ENV"] = "test"
os.environ["EMAIL_SEND_ENABLED"] = "false"
os.environ["GEMINI_API_KEY"] = ""  # tests never call the real model
os.environ["EMAIL_TRANSPORT"] = "smtp"  # tests capture mail with a local SMTP sink
os.environ["MAILTRAP_API_TOKEN"] = ""

from app.core.config import get_settings
from app.providers.ai import set_ai_provider
from tests.fakes import FakeAIProvider

# Every test runs against the deterministic test double, never the live AI provider.
set_ai_provider(FakeAIProvider(get_settings().gemini_embedding_dimensions))
