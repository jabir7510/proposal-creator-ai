from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings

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
