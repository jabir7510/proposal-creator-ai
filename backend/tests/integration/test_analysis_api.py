"""HTTP surface of capabilities and analysis: RBAC, validation, idempotency, concurrency, query
counts. Results are seeded directly in PostgreSQL (no Milvus needed here)."""

import asyncio
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from app.models.analysis import AnalysisRun, AnalysisRunStatus
from app.models.jobs import Job, OutboxEvent
from app.models.prospects import ProspectStatus
from tests.integration.conftest import MakeMember, MakeWorkspace, QueryCounter, login
from tests.t2_support import make_prospect, seed_results

CAP = {
    "key": "icor-test",
    "name": "iCOR",
    "kind": "product",
    "category": "Product",
    "summary": "Listed in the product catalogue.",
    "source_urls": ["https://ainsurtek.com/icor/"],
}


async def _headers(
    client: AsyncClient, make_member: MakeMember, ws: uuid.UUID
) -> dict[Role, dict[str, str]]:
    out = {}
    for role in Role:
        out[role] = await login(client, await make_member(ws, role))
    return out


@pytest.mark.parametrize(
    ("role", "write_ok"),
    [(Role.ADMIN, True), (Role.SALES, False), (Role.APPROVER, False), (Role.REVIEWER, False)],
)
async def test_capability_rbac(
    client: AsyncClient,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    role: Role,
    write_ok: bool,
) -> None:
    ws = await make_workspace()
    admin = await login(client, await make_member(ws, Role.ADMIN))
    headers = admin if role == Role.ADMIN else await login(client, await make_member(ws, role))
    created = await client.post("/api/v1/admin/capabilities", json=CAP, headers=admin)
    assert created.status_code == 201, created.text
    cap_id, etag = created.json()["id"], created.headers["etag"]

    assert (await client.get("/api/v1/admin/capabilities", headers=headers)).status_code == 200
    second = await client.post(
        "/api/v1/admin/capabilities", json={**CAP, "key": "other"}, headers=headers
    )
    assert second.status_code == (201 if write_ok else 403)
    review = await client.post(
        f"/api/v1/admin/capabilities/{cap_id}/review",
        json={"decision": "approve"},
        headers={**headers, "If-Match": etag},
    )
    assert review.status_code == (200 if write_ok else 403)
    imported = await client.post("/api/v1/admin/capabilities/import-jobs", headers=headers)
    assert imported.status_code == (202 if write_ok else 403)


async def test_capability_lifecycle_and_validation(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace()
    h = await login(client, await make_member(ws, Role.ADMIN))
    created = await client.post("/api/v1/admin/capabilities", json=CAP, headers=h)
    cap = created.json()
    assert cap["status"] == "draft" and cap["revision"] == 1
    dup = await client.post("/api/v1/admin/capabilities", json=CAP, headers=h)
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "duplicate_key"
    for bad in (
        {**CAP, "key": "x2", "source_urls": ["https://evil.example.com/"]},
        {**CAP, "key": "x3", "source_urls": ["http://ainsurtek.com/"]},
        {**CAP, "key": "x4", "source_urls": []},
        {**CAP, "key": "Bad Key"},
        {**CAP, "key": "x5", "workspace_id": str(uuid.uuid4())},
    ):
        assert (
            await client.post("/api/v1/admin/capabilities", json=bad, headers=h)
        ).status_code == 422
    url = f"/api/v1/admin/capabilities/{cap['id']}"
    assert (await client.patch(url, json={"name": "x"}, headers=h)).status_code == 428
    assert (
        await client.patch(url, json={"name": None}, headers={**h, "If-Match": 'W/"1"'})
    ).status_code == 422
    approved = await client.post(
        f"{url}/review",
        json={"decision": "approve", "note": "ok"},
        headers={**h, "If-Match": 'W/"1"'},
    )
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert approved.json()["reviewed_by"] is not None
    stale = await client.patch(url, json={"name": "x"}, headers={**h, "If-Match": 'W/"1"'})
    assert stale.status_code == 412
    again = await client.post(
        f"{url}/review",
        json={"decision": "reject"},
        headers={**h, "If-Match": approved.headers["etag"]},
    )
    assert again.status_code == 409
    edited = await client.patch(
        url, json={"summary": "Changed."}, headers={**h, "If-Match": approved.headers["etag"]}
    )
    body = edited.json()
    assert body["status"] == "draft" and body["revision"] == 2 and body["reviewed_by"] is None
    # Each change enqueued a re-index job through the outbox.
    jobs = await client.get("/api/v1/admin/capabilities?status=draft", headers=h)
    assert [c["id"] for c in jobs.json()["items"]] == [cap["id"]]
    assert (await client.get("/api/v1/admin/capabilities?cursor=%%%", headers=h)).status_code == 400


async def test_analysis_start_rbac_idempotency_and_conflict(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    ws = await make_workspace()
    headers = await _headers(client, make_member, ws)
    prospect = await make_prospect(session, ws, problem_statement="Claims are slow.")
    url = f"/api/v1/prospects/{prospect.id}/analysis-runs"
    for role in (Role.APPROVER, Role.REVIEWER):
        assert (await client.post(url, headers=headers[role])).status_code == 403

    key = {"Idempotency-Key": "run-1"}
    first = await client.post(url, headers={**headers[Role.SALES], **key})
    replay = await client.post(url, headers={**headers[Role.SALES], **key})
    assert first.status_code == replay.status_code == 202
    assert first.json() == replay.json()
    conflict = await client.post(url, headers=headers[Role.ADMIN])
    assert (
        conflict.status_code == 409 and conflict.json()["error"]["code"] == "analysis_in_progress"
    )

    runs = (
        await session.scalars(select(AnalysisRun).where(AnalysisRun.prospect_id == prospect.id))
    ).all()
    assert len(runs) == 1 and runs[0].job_id == uuid.UUID(first.json()["job_id"])
    events = await session.scalar(
        select(func.count()).select_from(OutboxEvent).where(OutboxEvent.task_name == "analysis.run")
    )
    assert events == 1
    await session.refresh(prospect)
    assert prospect.status == ProspectStatus.IN_ANALYSIS

    # When the job has ended (retries exhausted), a new run may start.
    job = await session.get_one(Job, runs[0].job_id)
    job.status = "failed"  # type: ignore[assignment]
    await session.commit()
    restarted = await client.post(url, headers=headers[Role.SALES])
    assert restarted.status_code == 202
    await session.refresh(runs[0])
    assert runs[0].status == AnalysisRunStatus.FAILED


async def test_analysis_start_concurrent_requests_create_one_run(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    ws = await make_workspace()
    h = await login(client, await make_member(ws, Role.SALES))
    prospect = await make_prospect(session, ws, problem_statement="x")
    url = f"/api/v1/prospects/{prospect.id}/analysis-runs"
    results = await asyncio.gather(*(client.post(url, headers=h) for _ in range(4)))
    codes = sorted(r.status_code for r in results)
    assert codes.count(202) == 1 and set(codes) <= {202, 409}


async def test_results_requirements_and_evidence(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    query_counter: QueryCounter,
) -> None:
    ws = await make_workspace()
    headers = await _headers(client, make_member, ws)
    prospect = await make_prospect(session, ws)
    none_yet = await client.get(
        f"/api/v1/prospects/{prospect.id}/analysis/latest", headers=headers[Role.REVIEWER]
    )
    assert none_yet.status_code == 404 and none_yet.json()["error"]["code"] == "no_analysis"
    empty = await client.get(
        f"/api/v1/prospects/{prospect.id}/requirements", headers=headers[Role.REVIEWER]
    )
    assert empty.json() == {"items": [], "next_cursor": None}
    _, req, evidence = await seed_results(session, ws, prospect.id)

    for role in Role:
        h = headers[role]
        query_counter.count = 0
        latest = await client.get(f"/api/v1/prospects/{prospect.id}/analysis/latest", headers=h)
        assert latest.status_code == 200
        assert query_counter.count <= 6, query_counter.count
        assert latest.json()["run"]["provider"] == "fake"
        query_counter.count = 0
        page = await client.get(f"/api/v1/prospects/{prospect.id}/requirements", headers=h)
        assert query_counter.count <= 7, query_counter.count
        item = page.json()["items"][0]
        assert item["evidence"] == [{"evidence_id": str(evidence.id), "label": "Seed.pdf p.1"}]
        ev = await client.get(f"/api/v1/evidence/{evidence.id}", headers=h)
        assert ev.status_code == 200 and ev.json()["quote"] == "Claims must be automated."

    url = f"/api/v1/requirements/{req.id}"
    rev = headers[Role.REVIEWER]
    assert (
        await client.patch(url, json={"user_status": "accepted"}, headers={**rev, "If-Match": "1"})
    ).status_code == 403
    sales = headers[Role.SALES]
    assert (
        await client.patch(url, json={"user_status": "accepted"}, headers=sales)
    ).status_code == 428
    for bad in (
        {"description": None},
        {"priority": "urgent"},
        {"code": "REQ-9"},
        {"description": ""},
    ):
        r = await client.patch(url, json=bad, headers={**sales, "If-Match": 'W/"1"'})
        assert r.status_code == 422, bad
    # Concurrent edits with the same version: exactly one wins, the other gets 412.
    results = await asyncio.gather(
        client.patch(url, json={"description": "A"}, headers={**sales, "If-Match": 'W/"1"'}),
        client.patch(url, json={"description": "B"}, headers={**sales, "If-Match": 'W/"1"'}),
    )
    assert sorted(r.status_code for r in results) == [200, 412]
    winner = next(r for r in results if r.status_code == 200).json()
    assert winner["user_status"] == "edited" and winner["version"] == 2
    accepted = await client.patch(
        url, json={"user_status": "accepted"}, headers={**sales, "If-Match": 'W/"2"'}
    )
    assert accepted.json()["user_status"] == "accepted"
    assert (await client.get("/api/v1/evidence/not-a-uuid", headers=sales)).status_code == 422
