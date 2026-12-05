"""Documents and crawl pages: another workspace or another prospect gets the same 404 as a
missing resource, on every T1 endpoint (track T1)."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from app.models.crawl import CrawlPage, CrawlPageStatus
from app.models.jobs import Job, JobStatus
from tests import sample_files as files
from tests.integration.conftest import MakeMember, MakeWorkspace, login
from tests.integration.test_t1_documents import API, Flow, api, storage  # noqa: F401

pytestmark = pytest.mark.usefixtures("database")


@pytest.fixture
def settings_override() -> dict[str, Any]:
    return {}


async def _setup(
    api: AsyncClient,  # noqa: F811
    session: AsyncSession,
    storage: files.FakeStorage,  # noqa: F811
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> tuple[Flow, str, str, str, dict[str, str], dict[str, str]]:
    ws = await make_workspace()
    owner = Flow(api, session, storage, await login(api, await make_member(ws, Role.STAFF)))
    pid = await owner.prospect()
    other_pid = await owner.prospect()
    doc_id, _ = await owner.upload(pid, "a.txt", b"confidential")
    job = Job(
        id=uuid.uuid4(),
        workspace_id=ws,
        prospect_id=pid,
        job_type="website_crawl",
        status=JobStatus.SUCCEEDED,
        progress_percent=100,
        retry_count=0,
        max_retries=1,
        result={},
    )
    session.add(job)
    await session.flush()
    session.add(
        CrawlPage(
            workspace_id=ws,
            prospect_id=uuid.UUID(pid),
            job_id=job.id,
            url="https://example.com/",
            status=CrawlPageStatus.FETCHED,
            depth=0,
        )
    )
    await session.commit()
    outsider = await login(api, await make_member(await make_workspace(), Role.SUPER_ADMIN))
    same_ws_admin = await login(api, await make_member(ws, Role.SUPER_ADMIN))
    return owner, pid, other_pid, doc_id, outsider, same_ws_admin


def _requests(pid: str, doc_id: str) -> list[tuple[str, str, dict[str, Any] | None]]:
    base = f"{API}/prospects/{pid}"
    return [
        ("GET", f"{base}/documents/{doc_id}", None),
        ("POST", f"{base}/documents/{doc_id}/download-url", None),
        ("DELETE", f"{base}/documents/{doc_id}", None),
        ("POST", f"{base}/uploads/complete", {"document_id": doc_id}),
    ]


async def test_other_workspace_gets_404_everywhere(
    api: AsyncClient,  # noqa: F811
    session: AsyncSession,
    storage: files.FakeStorage,  # noqa: F811
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    owner, pid, _, doc_id, outsider, _ = await _setup(
        api, session, storage, make_workspace, make_member
    )
    for method, url, body in _requests(pid, doc_id):
        r = await api.request(method, url, json=body, headers=outsider)
        assert r.status_code == 404, (method, url, r.text)
    base = f"{API}/prospects/{pid}"
    for method, url, body in [
        ("GET", f"{base}/documents", None),
        ("GET", f"{base}/crawl-pages", None),
        ("POST", f"{base}/crawl-jobs", {}),
        ("POST", f"{base}/uploads/presign", {"filename": "x.pdf", "size_bytes": 5}),
    ]:
        r = await api.request(method, url, json=body, headers=outsider)
        assert r.status_code == 404, (method, url, r.text)
    # Still intact for the owner.
    mine = await api.get(f"{base}/documents/{doc_id}", headers=owner.h)
    assert mine.status_code == 200


async def test_other_prospect_path_gets_404(
    api: AsyncClient,  # noqa: F811
    session: AsyncSession,
    storage: files.FakeStorage,  # noqa: F811
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    """A document ID used under a different prospect of the same workspace is not found."""
    _, pid, other_pid, doc_id, _, admin = await _setup(
        api, session, storage, make_workspace, make_member
    )
    for method, url, body in _requests(other_pid, doc_id):
        r = await api.request(method, url, json=body, headers=admin)
        assert r.status_code == 404, (method, url, r.text)
    listed = await api.get(f"{API}/prospects/{other_pid}/documents", headers=admin)
    assert listed.json()["items"] == []
    pages = await api.get(f"{API}/prospects/{other_pid}/crawl-pages", headers=admin)
    assert pages.json()["items"] == []
    own = await api.get(f"{API}/prospects/{pid}/crawl-pages", headers=admin)
    assert len(own.json()["items"]) == 1
