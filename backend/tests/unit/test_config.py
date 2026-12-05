from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.providers import ai

STRONG = "x" * 40


def make(**kwargs: Any) -> Settings:
    return Settings(_env_file=None, **kwargs)


def test_safe_defaults() -> None:
    settings = make()
    assert settings.email_send_enabled is False
    assert settings.email_require_approval is True


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "app_env": "production",
            "gemini_api_key": "",
            "app_secret_key": STRONG,
            "jwt_secret_key": STRONG,
        },
        {"email_require_approval": False},
        {"cors_origins": "*"},
        {"estimation_contingency_low": "0.5", "estimation_contingency_base": "0.1"},
        {"app_env": "production", "app_secret_key": STRONG, "jwt_secret_key": STRONG},
        {
            "app_env": "production",
            "gemini_api_key": "k",
            "app_secret_key": "change-me",
            "jwt_secret_key": STRONG,
        },
    ],
)
def test_unsafe_configuration_is_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make(**overrides)


def test_secrets_are_not_printed() -> None:
    settings = make(smtp_password="hunter2-app-password", gemini_api_key="AIza-test")
    assert "hunter2" not in repr(settings)
    assert "AIza-test" not in repr(settings)


@pytest.mark.parametrize(
    ("overrides", "valid"),
    [
        ({"ai_provider": "groq", "groq_api_key": "gsk"}, True),  # no Gemini key needed
        ({"ai_provider": "gemini", "gemini_api_key": "k"}, True),
        ({"ai_provider": "groq", "gemini_api_key": "k"}, False),
        ({"ai_provider": "gemini", "groq_api_key": "gsk"}, False),
        ({"ai_provider": "other", "gemini_api_key": "k"}, False),
    ],
)
def test_only_the_selected_providers_key_is_required(
    overrides: dict[str, Any], valid: bool
) -> None:
    values = {
        "app_env": "production",
        "gemini_api_key": "",
        "groq_api_key": "",
        "app_secret_key": STRONG,
        "jwt_secret_key": STRONG,
        **overrides,
    }
    if valid:
        assert make(**values).ai_provider == overrides["ai_provider"]
    else:
        with pytest.raises(ValidationError):
            make(**values)


def test_groq_output_limit_must_leave_room_for_input() -> None:
    with pytest.raises(ValidationError):
        make(groq_max_request_tokens=5000, groq_max_output_tokens=4000)


@pytest.mark.parametrize("name", ["gemini", "groq"])
def test_provider_selection(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(ai, "get_settings", lambda: make(ai_provider=name))
    ai.reset_ai_provider()
    override, ai._override = ai._override, None
    try:
        provider = ai.get_ai_provider()  # no key: selection and embeddings still work
        assert provider.name == name
        assert (provider.max_input_tokens is None) == (name == "gemini")
    finally:
        ai._override = override
        ai.reset_ai_provider()
