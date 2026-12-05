"""Proposal authoring API, immutable revisions, render jobs and the render worker."""

import hashlib
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from app.models.audit import AuditEvent
from app.models.jobs import Job, JobStatus, OutboxEvent
from app.models.proposals import (
    ApprovalDecision,
    ApprovalEvent,
    Proposal,
    ProposalArtifact,
    ProposalRevision,
    ProposalStatus,
)
from app.providers.storage import get_storage
from app.services import analysis_read, estimate_read, proposal_render
from app.services import proposals as proposal_service
from app.workers.base import run_job
from app.workers.tasks_proposals import render_proposal
from tests.integration.conftest import MakeMember, MakeWorkspace, Member, QueryCounter, login
from tests.proposal_samples import estimate, fake_pdf, summary

API = "/api/v1"
LEAD = {"company_name": "Northwind Mutual (fictional)", "problem_statement": "Slow quotes."}
EDIT = {"executive_summary": [{"text": "Faster quotes.", "basis": "recommendation"}]}


async def _lead(client: AsyncClient, headers: dict[str, str]) -> str:
    r = await client.post(f"{API}/prospects", json=LEAD, headers=headers)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def _proposal(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str, str]:
    pid = await _lead(client, headers)
    r = await client.post(f"{API}/prospects/{pid}/proposals", json={}, headers=headers)
    assert r.status_code == 201, r.text
    return pid, r.json()["id"], r.headers["etag"]


@pytest.fixture
async def sales(make_workspace: MakeWorkspace, make_member: MakeMember) -> Member:
    return await make_member(await make_workspace(), Role.SALES)


async def test_create_uses_analysis_and_estimate_when_available(
    client: AsyncClient, sales: Member, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_summary(*_: Any) -> Any:
        return summary()

    async def fake_estimate(*_: Any) -> Any:
        return estimate(priced=True)

    monkeypatch.setattr(analysis_read, "latest_analysis_summary", fake_summary)
    monkeypatch.setattr(estimate_read, "latest_estimate", fake_estimate)
    h = await login(client, sales)
    pid = await _lead(client, h)
    r = await client.post(f"{API}/prospects/{pid}/proposals", json={"title": " Q1 bid "}, headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    rev = body["current_revision"]
    assert body["title"] == "Q1 bid" and body["status"] == "draft" and r.headers["etag"] == 'W/"1"'
    assert rev["number"] == 1 and len(rev["content_hash"]) == 64
    assert rev["total_base"] == "241500.00" and rev["currency"] == "USD"
    assert rev["content"]["estimate"]["status"] == "priced"
    assert rev["content"]["references"][0]["label"] == "RFP.pdf p.1"
    assert rev["content"]["contact_email"] == sales.email


async def test_create_without_analysis_has_pending_sections(
    client: AsyncClient, sales: Member, session: AsyncSession
) -> None:
    h = await login(client, sales)
    _, prop_id, _ = await _proposal(client, h)
    body = (await client.get(f"{API}/proposals/{prop_id}", headers=h)).json()
    content = body["current_revision"]["content"]
    assert content["estimate"] is None
    assert content["executive_summary"][0]["text"].startswith("Analysis pending")
    assert content["demo_label"].startswith("Demonstration proposal")
    actions = (await session.scalars(select(AuditEvent.action))).all()
    assert "proposal.created" in actions


@pytest.mark.parametrize(
    ("role", "create", "read"),
    [
        (Role.ADMIN, 201, 200),
        (Role.SALES, 201, 200),
        (Role.APPROVER, 403, 200),
        (Role.REVIEWER, 403, 200),
    ],
)
async def test_rbac(
    client: AsyncClient,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    role: Role,
    create: int,
    read: int,
) -> None:
    ws = await make_workspace()
    owner = await login(client, await make_member(ws, Role.SALES))
    pid, prop_id, etag = await _proposal(client, owner)
    h = await login(client, await make_member(ws, role))
    assert (
        await client.post(f"{API}/prospects/{pid}/proposals", json={}, headers=h)
    ).status_code == create
    assert (await client.get(f"{API}/proposals/{prop_id}", headers=h)).status_code == read
    assert (await client.get(f"{API}/proposals/{prop_id}/revisions", headers=h)).status_code == read
    assert (await client.get(f"{API}/proposals/{prop_id}/artifacts", headers=h)).status_code == read
    edit = await client.patch(
        f"{API}/proposals/{prop_id}/draft", json=EDIT, headers={**h, "If-Match": etag}
    )
    assert edit.status_code == (200 if create == 201 else 403)
    render = await client.post(f"{API}/proposals/{prop_id}/generate-artifacts", headers=h)
    assert render.status_code == (202 if create == 201 else 403)


async def test_edit_requires_current_version_and_creates_immutable_revision(
    client: AsyncClient, sales: Member, session: AsyncSession
) -> None:
    h = await login(client, sales)
    _, prop_id, etag = await _proposal(client, h)
    url = f"{API}/proposals/{prop_id}/draft"
    assert (await client.patch(url, json=EDIT, headers=h)).status_code == 428
    stale = await client.patch(url, json=EDIT, headers={**h, "If-Match": 'W/"7"'})
    assert stale.status_code == 412
    r = await client.patch(
        url, json={**EDIT, "change_summary": "Shorter"}, headers={**h, "If-Match": etag}
    )
    assert r.status_code == 200, r.text
    assert r.headers["etag"] == 'W/"2"'
    rev = r.json()["current_revision"]
    assert rev["number"] == 2 and rev["change_summary"] == "Shorter"
    assert (await client.patch(url, json=EDIT, headers={**h, "If-Match": etag})).status_code == 412
    same = await client.patch(url, json=EDIT, headers={**h, "If-Match": r.headers["etag"]})
    assert same.status_code == 400 and same.json()["error"]["code"] == "no_changes"

    first = (await client.get(f"{API}/proposals/{prop_id}/revisions/1", headers=h)).json()
    assert first["content"]["executive_summary"][0]["text"].startswith("Analysis pending")
    listing = (await client.get(f"{API}/proposals/{prop_id}/revisions?limit=1", headers=h)).json()
    assert [i["number"] for i in listing["items"]] == [2] and listing["next_cursor"]
    nxt = await client.get(
        f"{API}/proposals/{prop_id}/revisions?limit=1&cursor={listing['next_cursor']}", headers=h
    )
    assert [i["number"] for i in nxt.json()["items"]] == [1]

    # Database-level immutability: the trigger rejects UPDATE and DELETE of a revision.
    for statement in (
        "UPDATE proposal_revisions SET change_summary = 'x' WHERE proposal_id = :p",
        "DELETE FROM proposal_revisions WHERE proposal_id = :p",
    ):
        with pytest.raises(DBAPIError, match="immutable"):
            await session.execute(text(statement), {"p": prop_id})
        await session.rollback()
    actions = (await session.scalars(select(AuditEvent.action))).all()
    assert "proposal.revised" in actions


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"estimate": {"status": "priced"}}, "validation_error"),
        ({"proposal_date": "2030-01-01"}, "validation_error"),
        ({"title": None}, "validation_error"),
        ({"executive_summary": []}, "invalid_proposal_content"),
        ({"pain_points": [{"text": "x", "basis": "evidence"}]}, "invalid_proposal_content"),
        ({"risks": ["x" * 601]}, "validation_error"),
        ({}, "no_changes"),
    ],
)
async def test_edit_rejects_money_dates_and_invalid_sections(
    client: AsyncClient, sales: Member, body: dict[str, Any], code: str
) -> None:
    h = await login(client, sales)
    _, prop_id, etag = await _proposal(client, h)
    r = await client.patch(
        f"{API}/proposals/{prop_id}/draft", json=body, headers={**h, "If-Match": etag}
    )
    assert r.status_code in (400, 422) and r.json()["error"]["code"] == code


async def test_edit_invalidates_approval(
    client: AsyncClient, sales: Member, session: AsyncSession
) -> None:
    h = await login(client, sales)
    _, prop_id, etag = await _proposal(client, h)
    proposal = await session.get_one(Proposal, uuid.UUID(prop_id))
    proposal.status = ProposalStatus.APPROVED  # as if approved by the approval track
    await session.commit()
    etag = f'W/"{proposal.version}"'
    r = await client.patch(
        f"{API}/proposals/{prop_id}/draft", json=EDIT, headers={**h, "If-Match": etag}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft"
    event = await session.scalar(select(ApprovalEvent))
    assert event is not None and event.decision == ApprovalDecision.INVALIDATED
    rev1 = await session.scalar(select(ProposalRevision).where(ProposalRevision.number == 1))
    assert rev1 is not None and event.revision_id == rev1.id


async def test_archived_proposal_cannot_be_edited(
    client: AsyncClient, sales: Member, session: AsyncSession
) -> None:
    h = await login(client, sales)
    _, prop_id, _ = await _proposal(client, h)
    proposal = await session.get_one(Proposal, uuid.UUID(prop_id))
    proposal.status = ProposalStatus.ARCHIVED
    await session.commit()
    r = await client.patch(
        f"{API}/proposals/{prop_id}/draft",
        json=EDIT,
        headers={**h, "If-Match": f'W/"{proposal.version}"'},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_proposal_transition"


async def test_get_proposal_query_count(
    client: AsyncClient, sales: Member, query_counter: QueryCounter
) -> None:
    h = await login(client, sales)
    _, prop_id, _ = await _proposal(client, h)
    query_counter.count = 0
    r = await client.get(f"{API}/proposals/{prop_id}", headers=h)
    assert r.status_code == 200
    assert query_counter.count <= 2  # principal + proposal joined with its current revision


async def test_render_is_idempotent_and_queues_a_documents_job(
    client: AsyncClient, sales: Member, session: AsyncSession
) -> None:
    h = await login(client, sales)
    _, prop_id, _ = await _proposal(client, h)
    url = f"{API}/proposals/{prop_id}/generate-artifacts"
    key = {"Idempotency-Key": "render-1"}
    first = await client.post(url, json={}, headers={**h, **key})
    replay = await client.post(url, json={}, headers={**h, **key})
    assert first.status_code == replay.status_code == 202
    assert first.json() == replay.json()
    other = await client.post(url, json={"revision_number": 1}, headers={**h, **key})
    assert other.status_code == 409
    missing = await client.post(url, json={"revision_number": 9}, headers=h)
    assert missing.status_code == 404
    jobs = (await session.scalars(select(Job))).all()
    assert len(jobs) == 1 and jobs[0].job_type == "proposal_render"
    event = await session.scalar(select(OutboxEvent))
    assert event is not None and event.queue == "documents"
    assert event.task_name == "documents.render_proposal"
    assert set(event.payload) == {"job_id", "revision_id"}  # IDs only


async def test_render_worker_stores_artifacts_once(
    client: AsyncClient,
    sales: Member,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker path with the real renderer and storage; LibreOffice is replaced by a fake
    PDF with one page per slide (the real conversion is exercised in the documents image)."""
    calls: list[int] = []

    async def convert(pptx: bytes, **_: Any) -> bytes:
        from app.proposals.render.check import MIN_SLIDES

        calls.append(len(pptx))
        from io import BytesIO

        from pptx import Presentation

        count = len(Presentation(BytesIO(pptx)).slides)
        assert count >= MIN_SLIDES
        return fake_pdf(count)

    monkeypatch.setattr(proposal_render, "pptx_to_pdf", convert)
    h = await login(client, sales)
    _, prop_id, _ = await _proposal(client, h)
    job_id = uuid.UUID(
        (await client.post(f"{API}/proposals/{prop_id}/generate-artifacts", headers=h)).json()[
            "job_id"
        ]
    )
    job = await session.get_one(Job, job_id)
    revision_id = (await session.scalars(select(ProposalRevision.id))).one()
    await run_job(job_id, render_proposal.handler, {"revision_id": str(revision_id)})
    await session.refresh(job)
    assert job.status == JobStatus.SUCCEEDED, job.safe_error_code
    slides = job.result["slide_count"]
    assert isinstance(slides, int) and slides >= 8

    arts = (await client.get(f"{API}/proposals/{prop_id}/artifacts", headers=h)).json()
    assert arts["pptx"]["sha256"] == job.result["pptx_sha256"]
    assert arts["pdf"]["template_version"] == "ainsurtech-proposal-v1"
    assert len(arts["previews"]) == slides
    assert arts["url_expires_in_seconds"] == 300 and "X-Amz-Signature" in arts["pdf"]["url"]
    stored = await get_storage().get_bytes(
        get_storage().artifacts,
        (
            await session.scalars(
                select(ProposalArtifact.object_key).where(ProposalArtifact.kind == "pdf")
            )
        ).one(),
    )
    assert hashlib.sha256(stored).hexdigest() == arts["pdf"]["sha256"]

    # Re-render of the same revision reuses the artifacts (no second conversion).
    second = (await client.post(f"{API}/proposals/{prop_id}/generate-artifacts", headers=h)).json()
    await run_job(
        uuid.UUID(second["job_id"]), render_proposal.handler, {"revision_id": str(revision_id)}
    )
    again = await session.get_one(Job, uuid.UUID(second["job_id"]))
    await session.refresh(again)
    assert again.status == JobStatus.SUCCEEDED and again.result["reused"] is True
    assert len(calls) == 1
    count = len((await session.scalars(select(ProposalArtifact.id))).all())
    assert count == 2 + slides
    actions = (await session.scalars(select(AuditEvent.action))).all()
    assert actions.count("proposal.rendered") == 1 and "proposal_artifact.issued" in actions


async def test_render_worker_conversion_failures(
    client: AsyncClient,
    sales: Member,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.proposals.render.convert import ConversionError

    async def broken(*_: Any, **__: Any) -> bytes:
        raise ConversionError("pdf_conversion_failed", "PDF conversion failed")

    monkeypatch.setattr(proposal_render, "pptx_to_pdf", broken)
    h = await login(client, sales)
    _, prop_id, _ = await _proposal(client, h)
    job_id = uuid.UUID(
        (await client.post(f"{API}/proposals/{prop_id}/generate-artifacts", headers=h)).json()[
            "job_id"
        ]
    )
    revision_id = (await session.scalars(select(ProposalRevision.id))).one()
    assert await run_job(job_id, render_proposal.handler, {"revision_id": str(revision_id)}) is None
    job = await session.get_one(Job, job_id)
    await session.refresh(job)
    assert job.status == JobStatus.FAILED and job.safe_error_code == "pdf_conversion_failed"

    async def slow(*_: Any, **__: Any) -> bytes:
        raise ConversionError("renderer_timeout", "PDF conversion timed out")

    monkeypatch.setattr(proposal_render, "pptx_to_pdf", slow)
    retry_id = uuid.UUID(
        (await client.post(f"{API}/proposals/{prop_id}/generate-artifacts", headers=h)).json()[
            "job_id"
        ]
    )
    delay = await run_job(retry_id, render_proposal.handler, {"revision_id": str(revision_id)})
    assert delay is not None  # timeouts are retried
    retry = await session.get_one(Job, retry_id)
    await session.refresh(retry)
    assert retry.status == JobStatus.QUEUED and retry.safe_error_code == "renderer_timeout"
    assert (await session.scalars(select(ProposalArtifact.id))).all() == []


async def test_service_rejects_archived_prospect(
    client: AsyncClient, sales: Member, session: AsyncSession
) -> None:
    h = await login(client, sales)
    pid = await _lead(client, h)
    await session.execute(
        text("UPDATE prospects SET status = 'archived' WHERE id = :p"), {"p": pid}
    )
    await session.commit()
    r = await client.post(f"{API}/prospects/{pid}/proposals", json={}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "prospect_archived"
    assert proposal_service.RENDER_QUEUE == "documents"
