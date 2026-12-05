from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.observability.logging import scrub
from app.services.health import Check, default_checks


async def healthy() -> None:
    return None


async def broken() -> None:
    raise ConnectionError("postgresql://user:topsecret@host/db")


async def client_with(checks: dict[str, Check]) -> AsyncIterator[AsyncClient]:
    app = create_app()
    app.dependency_overrides[default_checks] = lambda: checks
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.parametrize(("check", "status"), [(healthy, 200), (broken, 503)])
async def test_readiness_reflects_dependencies(check: Check, status: int) -> None:
    async for client in client_with({"database": check}):
        response = await client.get("/api/v1/health/ready")
        assert response.status_code == status
        assert "topsecret" not in response.text


async def test_request_id_and_security_headers() -> None:
    async for client in client_with({}):
        good = await client.get("/api/v1/health/live", headers={"X-Request-ID": "abcdef123456"})
        bad = await client.get("/api/v1/health/live", headers={"X-Request-ID": "bad id\t<>"})
        assert good.headers["X-Request-ID"] == "abcdef123456"
        assert bad.headers["X-Request-ID"] != "bad id\t<>"
        assert good.headers["X-Content-Type-Options"] == "nosniff"


def test_log_scrubbing() -> None:
    event = scrub(None, "info", {"smtp_password": "a", "refresh_token": "b", "path": "/x"})
    assert event == {"smtp_password": "[redacted]", "refresh_token": "[redacted]", "path": "/x"}


async def test_unknown_route_and_method_use_envelope() -> None:
    async for client in client_with({}):
        missing = await client.get("/api/v1/nope")
        wrong = await client.delete("/api/v1/health/live")
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
        assert wrong.status_code == 405 and wrong.json()["error"]["code"] == "method_not_allowed"
