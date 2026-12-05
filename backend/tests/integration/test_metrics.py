"""Admin metrics endpoint and correlation of logs through the worker path."""

import re
import uuid
from typing import Any

import pytest
import structlog
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs

from app.core.permissions import Role
from app.models.jobs import Job
from app.services.jobs import create_job
from app.workers.base import JobContext, run_job
from tests.integration.conftest import MakeMember, MakeWorkspace, Member, QueryCounter, login

API = "/api/v1"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
LEAD = {"company_name": "Acme Mutual", "problem_statement": "Slow quotes."}


@pytest.fixture
async def admin(make_workspace: MakeWorkspace, make_member: MakeMember) -> Member:
    return await make_member(await make_workspace(), Role.SUPER_ADMIN)


async def _scrape(client: AsyncClient, member: Member) -> str:
    r = await client.get(f"{API}/admin/metrics", headers=await login(client, member))
    assert r.status_code == 200, r.text
    return r.text


async def _lead(client: AsyncClient, headers: dict[str, str]) -> uuid.UUID:
    r = await client.post(f"{API}/prospects", json=LEAD, headers=headers)
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


async def test_admin_gets_prometheus_text(client: AsyncClient, admin: Member) -> None:
    r = await client.get(f"{API}/admin/metrics", headers=await login(client, admin))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    for family in ("http_requests_total", "jobs_total", "outbox_pending_events"):
        assert f"# TYPE {family}" in r.text


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.STAFF])
async def test_metrics_accessible_to_workspace_roles(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember, role: Role
) -> None:
    member = await make_member(await make_workspace(), role)
    r = await client.get(f"{API}/admin/metrics", headers=await login(client, member))
    assert r.status_code == 200
    assert (await client.get(f"{API}/admin/metrics")).status_code == 401


async def test_counters_use_route_templates_and_no_identifiers(
    client: AsyncClient, admin: Member, session: AsyncSession
) -> None:
    headers = await login(client, admin)
    pid = await _lead(client, headers)
    create_job(
        session,
        workspace_id=admin.workspace_id,
        job_type="demo.type",
        task_name="demo.task",
        queue="default",
        prospect_id=pid,
    )
    await session.commit()
    first = await _scrape(client, admin)
    for _ in range(2):
        assert (await client.get(f"{API}/prospects/{pid}", headers=headers)).status_code == 200
    second = await _scrape(client, admin)

    def count(text: str) -> int:
        m = re.search(
            r'http_requests_total\{method="GET",route="/prospects/\{prospect_id\}",'
            r'status_class="2xx"\} (\d+)',
            text,
        )
        return int(m.group(1)) if m else 0

    assert count(second) == count(first) + 2
    assert 'jobs_total{job_type="demo.type",status="queued"} 1' in second
    assert "outbox_pending_events 1" in second
    assert 'jobs_oldest_queued_age_seconds{job_type="demo.type"}' in second
    assert not UUID_RE.search(second)
    assert "@" not in second and "Acme" not in second


async def test_metrics_query_count_is_bounded(
    client: AsyncClient, admin: Member, query_counter: QueryCounter
) -> None:
    headers = await login(client, admin)
    query_counter.count = 0
    r = await client.get(f"{API}/admin/metrics", headers=headers)
    assert r.status_code == 200
    # auth lookups plus one aggregate per family (jobs, oldest queued, outbox, email, tokens)
    assert query_counter.count <= 8


async def test_worker_logs_carry_correlation_fields(
    session: AsyncSession, client: AsyncClient, admin: Member
) -> None:
    pid = await _lead(client, await login(client, admin))
    with structlog.contextvars.bound_contextvars(correlation_id="corr-abc12345"):
        job = create_job(
            session,
            workspace_id=admin.workspace_id,
            job_type="demo.type",
            task_name="demo.task",
            queue="default",
            prospect_id=pid,
        )
    await session.commit()

    async def handler(ctx: JobContext, **_: Any) -> None:
        structlog.get_logger("test").info("inside_handler")

    before = structlog.contextvars.get_contextvars()
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as logs:
        await run_job(job.id, handler, {}, task_name="demo.task")
    event = next(e for e in logs if e["event"] == "inside_handler")
    assert event["correlation_id"] == "corr-abc12345"
    assert event["job_id"] == str(job.id)
    assert event["workspace_id"] == str(admin.workspace_id)
    assert event["prospect_id"] == str(pid)
    assert event["task_name"] == "demo.task"
    assert structlog.contextvars.get_contextvars() == before  # cleared afterwards
    assert (await session.get_one(Job, job.id, populate_existing=True)).status.value == "succeeded"
