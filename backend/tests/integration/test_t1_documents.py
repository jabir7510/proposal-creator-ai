"""Upload API, document pipeline and website crawl (track T1), against the real database.

Storage is an in-memory fake except in `test_real_storage_round_trip`, which uses Garage.
"""

import functools
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.domain.contracts import (
    INDEX_SOURCE_TASK,
    PURGE_SOURCE_TASK,
    ExtractedDocument,
    IndexSourceRequest,
    PurgeSourceRequest,
    SourceType,
)
from app.main import create_app
from app.models.audit import AuditEvent
from app.models.crawl import CrawlPage, CrawlPageStatus
from app.models.documents import Document, DocumentStatus
from app.models.jobs import Job, JobStatus, OutboxEvent
from app.providers.crawler import ip_allowed
from app.providers.malware import ScannerUnavailableError, ScanVerdict
from app.providers.storage import get_storage
from app.services import crawl as crawl_service
from app.services import document_pipeline
from app.services.documents import DELETE_DOCUMENT_FILES_TASK, PROCESS_DOCUMENT_TASK
from app.services.rate_limit import MemoryRateLimiter, get_rate_limiter
from app.workers.base import run_job
from tests import sample_files as files
from tests.integration.conftest import MakeMember, MakeWorkspace, Member, QueryCounter, login
from tests.unit.test_t1_crawler_ssrf import PUBLIC, Web, html

API = "/api/v1"


class Scanner:
    def __init__(self, verdict: ScanVerdict | None = ScanVerdict.CLEAN) -> None:
        self.verdict = verdict

    async def scan(self, data: bytes) -> ScanVerdict:
        if self.verdict is None:
            raise ScannerUnavailableError("down")
        return self.verdict


@pytest.fixture
def storage() -> files.FakeStorage:
    return files.FakeStorage()


@pytest.fixture
def settings_override() -> dict[str, Any]:
    return {}


@pytest.fixture
async def api(
    storage: files.FakeStorage, settings_override: dict[str, Any]
) -> AsyncIterator[AsyncClient]:
    app = create_app()
    limiter = MemoryRateLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    app.dependency_overrides[get_storage] = lambda: storage
    if settings_override:
        patched = get_settings().model_copy(update=settings_override)
        app.dependency_overrides[get_settings] = lambda: patched
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class Flow:
    """Drives the API and the worker for one member."""

    def __init__(
        self, api: AsyncClient, session: AsyncSession, storage: files.FakeStorage, h: dict[str, str]
    ) -> None:
        self.api, self.session, self.storage, self.h = api, session, storage, h

    async def prospect(self, website: str | None = "https://example.com") -> str:
        body: dict[str, Any] = {"company_name": f"Lead {uuid.uuid4().hex[:6]}"}
        if website:
            body["website"] = website
        r = await self.api.post(f"{API}/prospects", json=body, headers=self.h)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    async def presign(self, pid: str, name: str, data: bytes) -> httpx.Response:
        return await self.api.post(
            f"{API}/prospects/{pid}/uploads/presign",
            json={"filename": name, "size_bytes": len(data)},
            headers=self.h,
        )

    async def upload(
        self, pid: str, name: str, data: bytes, key: str | None = None
    ) -> tuple[str, httpx.Response]:
        pre = await self.presign(pid, name, data)
        assert pre.status_code == 201, pre.text
        doc_id = pre.json()["document_id"]
        object_key = pre.json()["upload_url"].split("/uploads/", 1)[1].split("?")[0]
        self.storage.objects[("uploads", object_key)] = data  # the browser's PUT
        done = await self.complete(pid, doc_id, key)
        return doc_id, done

    async def complete(self, pid: str, doc_id: str, key: str | None = None) -> httpx.Response:
        return await self.api.post(
            f"{API}/prospects/{pid}/uploads/complete",
            json={"document_id": doc_id},
            headers={**self.h, "Idempotency-Key": key or uuid.uuid4().hex},
        )

    async def run(self, job_id: str, scanner: Scanner | None = None) -> Job:
        event = await self.session.scalar(
            select(OutboxEvent).where(OutboxEvent.job_id == uuid.UUID(job_id))
        )
        assert event is not None
        kwargs = {k: v for k, v in event.payload.items() if k != "job_id"}
        handler: Callable[..., Any]
        if event.task_name == PROCESS_DOCUMENT_TASK:
            handler = functools.partial(
                document_pipeline.process_document,
                storage=cast(Any, self.storage),
                scanner=scanner or Scanner(),
            )
        else:
            assert event.task_name == DELETE_DOCUMENT_FILES_TASK
            handler = functools.partial(
                document_pipeline.delete_document_files, storage=cast(Any, self.storage)
            )
        await run_job(uuid.UUID(job_id), handler, kwargs)
        return await self.session.get_one(Job, uuid.UUID(job_id), populate_existing=True)

    async def document(self, doc_id: str) -> Document:
        return await self.session.get_one(Document, uuid.UUID(doc_id), populate_existing=True)

    async def events(self, task: str) -> list[OutboxEvent]:
        return list(
            await self.session.scalars(select(OutboxEvent).where(OutboxEvent.task_name == task))
        )


@pytest.fixture
async def member(make_workspace: MakeWorkspace, make_member: MakeMember) -> Member:
    return await make_member(await make_workspace(), Role.SALES)


@pytest.fixture
async def flow(
    api: AsyncClient, session: AsyncSession, storage: files.FakeStorage, member: Member
) -> Flow:
    return Flow(api, session, storage, await login(api, member))


# --------------------------------------------------------------------------- uploads


async def test_upload_extracts_and_enqueues_indexing(flow: Flow) -> None:
    pid = await flow.prospect()
    data = files.pdf()
    doc_id, done = await flow.upload(pid, "../../RFP final.pdf", data)
    assert done.status_code == 202 and done.json()["status"] == "queued"
    doc = await flow.document(doc_id)
    assert doc.status == DocumentStatus.UPLOADED and doc.byte_size == len(data)
    assert doc.object_key.endswith(f"/uploads/{doc_id}/original.pdf") and ".." not in doc.object_key

    job = await flow.run(done.json()["job_id"])
    assert job.status == JobStatus.SUCCEEDED, job.safe_error_code
    doc = await flow.document(doc_id)
    assert doc.status == DocumentStatus.EXTRACTED and doc.parser_version == "pdf-1"
    assert doc.sha256 and doc.unit_count == 2 and doc.coverage == 1

    (event,) = await flow.events(INDEX_SOURCE_TASK)
    request = IndexSourceRequest.model_validate(event.payload)
    assert event.queue == "ingestion"
    assert (request.source_id, request.source_type) == (doc.id, SourceType.PDF)
    assert request.prospect_id == doc.prospect_id and request.workspace_id == doc.workspace_id
    stored = flow.storage.objects[("uploads", request.extracted_object_key)]
    extracted = ExtractedDocument.model_validate_json(stored)
    assert extracted.source_id == doc.id and extracted.blocks[0].location.page == 1
    index_job = await flow.session.get_one(Job, request.job_id)
    assert index_job.entity_id == doc.id and index_job.status == JobStatus.QUEUED

    detail = await flow.api.get(f"{API}/prospects/{pid}/documents/{doc_id}", headers=flow.h)
    assert detail.json()["status"] == "extracted" and detail.json()["reject_message"] is None
    actions = set(await flow.session.scalars(select(AuditEvent.action)))
    assert {"document.upload_requested", "document.uploaded", "document.extracted"} <= actions


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("invoice.pdf", files.EXE, "signature_mismatch"),
        ("sheet.xlsx", files.ooxml_with("xlsx", {"xl/vbaProject.bin": b"m"}), "macro_enabled"),
        ("locked.pdf", files.encrypted_pdf(), "encrypted_file"),
        ("locked.docx", files.encrypted_ooxml(), "encrypted_file"),
        (
            "bomb.xlsx",
            files.ooxml_with("xlsx", {"xl/a.xml": b"\x00" * 3_000_000}),
            "archive_too_large",
        ),
        ("trav.docx", files.ooxml_with("docx", {"../x.xml": b"x"}), "archive_unsafe_path"),
    ],
)
async def test_unsafe_files_are_rejected_permanently(
    flow: Flow, name: str, data: bytes, reason: str
) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, name, data)
    job = await flow.run(done.json()["job_id"])
    assert job.status == JobStatus.FAILED and job.safe_error_code == reason
    assert job.retry_count == 0  # never retried
    doc = await flow.document(doc_id)
    assert doc.status == DocumentStatus.REJECTED and doc.reject_reason == reason
    assert await flow.events(INDEX_SOURCE_TASK) == []
    listed = await flow.api.get(f"{API}/prospects/{pid}/documents", headers=flow.h)
    item = listed.json()["items"][0]
    assert item["reject_reason"] == reason and item["reject_message"]


async def test_infected_file_rejected(flow: Flow) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, "a.txt", b"EICAR-like test text")
    job = await flow.run(done.json()["job_id"], Scanner(ScanVerdict.INFECTED))
    assert job.safe_error_code == "malware_detected"
    assert (await flow.document(doc_id)).status == DocumentStatus.REJECTED


async def test_scanned_pdf_needs_ocr_and_is_not_indexed(flow: Flow) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, "scan.pdf", files.scanned_pdf())
    job = await flow.run(done.json()["job_id"])
    assert job.status == JobStatus.SUCCEEDED
    doc = await flow.document(doc_id)
    assert doc.status == DocumentStatus.OCR_REQUIRED and doc.extraction_status == "ocr_required"
    assert await flow.events(INDEX_SOURCE_TASK) == []


@pytest.mark.parametrize(
    ("name", "data", "source_type"),
    [
        ("a.docx", files.docx_file(), SourceType.DOCX),
        ("a.xlsx", files.xlsx_file(), SourceType.XLSX),
        ("a.pptx", files.pptx_file(), SourceType.PPTX),
        ("a.csv", files.csv_file(), SourceType.CSV),
        ("a.txt", b"Hello\n\nWorld", SourceType.TEXT),
    ],
)
async def test_every_format_is_extracted(
    flow: Flow, name: str, data: bytes, source_type: SourceType
) -> None:
    pid = await flow.prospect()
    _, done = await flow.upload(pid, name, data)
    assert (await flow.run(done.json()["job_id"])).status == JobStatus.SUCCEEDED
    (event,) = await flow.events(INDEX_SOURCE_TASK)
    assert IndexSourceRequest.model_validate(event.payload).source_type == source_type


async def test_checksum_dedupe_per_prospect(flow: Flow) -> None:
    pid = await flow.prospect()
    data = files.pdf()  # pymupdf output differs per call: reuse the same bytes
    first_id, first = await flow.upload(pid, "a.pdf", data)
    await flow.run(first.json()["job_id"])
    second_id, second = await flow.upload(pid, "copy.pdf", data)
    job = await flow.run(second.json()["job_id"])
    assert job.safe_error_code == "duplicate_file"
    assert (await flow.document(second_id)).reject_reason == "duplicate_file"

    other_pid = await flow.prospect()  # dedupe is per prospect
    _, other = await flow.upload(other_pid, "a.pdf", data)
    assert (await flow.run(other.json()["job_id"])).status == JobStatus.SUCCEEDED

    await flow.api.delete(f"{API}/prospects/{pid}/documents/{first_id}", headers=flow.h)
    _, again = await flow.upload(pid, "a.pdf", data)  # deleted rows never block
    assert (await flow.run(again.json()["job_id"])).status == JobStatus.SUCCEEDED


async def test_completion_is_idempotent(flow: Flow) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, "a.pdf", files.pdf(), key="k-1")
    replay = await flow.complete(pid, doc_id, key="k-1")
    assert replay.status_code == 202 and replay.json() == done.json()
    assert len(await flow.events(PROCESS_DOCUMENT_TASK)) == 1

    other_id, _ = await flow.upload(pid, "b.txt", b"other")
    conflict = await flow.complete(pid, other_id, key="k-1")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_key_reused"
    again = await flow.complete(pid, doc_id, key="k-2")  # new key, already completed
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "upload_already_completed"


async def test_completion_verifies_the_stored_object(flow: Flow) -> None:
    pid = await flow.prospect()
    pre = await flow.presign(pid, "a.pdf", files.pdf())
    doc_id = pre.json()["document_id"]
    missing = await flow.complete(pid, doc_id)
    assert missing.status_code == 409 and missing.json()["error"]["code"] == "upload_not_found"
    key = pre.json()["upload_url"].split("/uploads/", 1)[1].split("?")[0]
    flow.storage.objects[("uploads", key)] = files.pdf() + b"extra"
    wrong = await flow.complete(pid, doc_id)
    assert wrong.json()["error"]["code"] == "upload_size_mismatch"
    assert (await flow.document(doc_id)).status == DocumentStatus.PENDING_UPLOAD
    assert pre.json()["headers"] == {"Content-Type": "application/pdf"}


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"filename": "evil.exe", "size_bytes": 10}, "unsupported_type"),
        ({"filename": "macro.xlsm", "size_bytes": 10}, "unsupported_type"),
        ({"filename": "big.pdf", "size_bytes": 26 * 1024 * 1024}, "file_too_large"),
        ({"filename": "a.pdf", "size_bytes": 0}, "validation_error"),
        ({"filename": "", "size_bytes": 5}, "validation_error"),
        ({"filename": "a.pdf", "size_bytes": 5, "object_key": "x"}, "validation_error"),
        ({"filename": "a\x00.pdf", "size_bytes": 5}, "validation_error"),
    ],
)
async def test_presign_validation(flow: Flow, body: dict[str, Any], code: str) -> None:
    pid = await flow.prospect()
    r = await flow.api.post(f"{API}/prospects/{pid}/uploads/presign", json=body, headers=flow.h)
    assert r.status_code in (400, 422) and r.json()["error"]["code"] == code


@pytest.mark.parametrize("settings_override", [{"upload_max_files_per_prospect": 2}])
async def test_per_prospect_file_limit(flow: Flow) -> None:
    pid = await flow.prospect()
    for name in ("a.txt", "b.txt"):
        assert (await flow.presign(pid, name, b"x")).status_code == 201
    third = await flow.presign(pid, "c.txt", b"x")
    assert third.status_code == 409 and third.json()["error"]["code"] == "document_limit_reached"


async def test_archived_prospect_refuses_uploads(flow: Flow) -> None:
    pid = await flow.prospect()
    r = await flow.api.patch(
        f"{API}/prospects/{pid}",
        json={"status": "archived"},
        headers={**flow.h, "If-Match": '"1"'},
    )
    assert r.status_code == 200
    refused = await flow.presign(pid, "a.pdf", b"%PDF")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "prospect_archived"


async def test_worker_retries_then_fails_safely(flow: Flow) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, "a.txt", b"hello")
    job_id = uuid.UUID(done.json()["job_id"])
    down = Scanner(None)
    job = await flow.run(str(job_id), down)
    assert job.status == JobStatus.QUEUED and job.safe_error_code == "scanner_unavailable"
    assert (await flow.document(doc_id)).status == DocumentStatus.VALIDATING
    job.retry_count = job.max_retries  # last attempt
    await flow.session.commit()
    job = await flow.run(str(job_id), down)
    assert job.status == JobStatus.FAILED and "down" not in (job.safe_error_message or "")
    assert (await flow.document(doc_id)).status == DocumentStatus.FAILED
    # A duplicate delivery after the terminal state does nothing.
    assert (await flow.run(str(job_id))).status == JobStatus.FAILED


async def test_retry_after_crash_mid_extraction_completes(flow: Flow) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, "a.txt", b"hello world")
    doc = await flow.document(doc_id)
    doc.status = DocumentStatus.EXTRACTING  # the previous attempt died while extracting
    await flow.session.commit()
    assert (await flow.run(done.json()["job_id"])).status == JobStatus.SUCCEEDED
    assert (await flow.document(doc_id)).status == DocumentStatus.EXTRACTED


async def test_soft_delete_purges_and_audits(flow: Flow) -> None:
    pid = await flow.prospect()
    doc_id, done = await flow.upload(pid, "a.pdf", files.pdf())
    await flow.run(done.json()["job_id"])
    assert len(flow.storage.objects) == 2  # original + content.json

    deleted = await flow.api.delete(f"{API}/prospects/{pid}/documents/{doc_id}", headers=flow.h)
    assert deleted.status_code == 202
    (purge,) = await flow.events(PURGE_SOURCE_TASK)
    request = PurgeSourceRequest.model_validate(purge.payload)
    assert (
        request.source_id == uuid.UUID(doc_id) and str(request.job_id) == deleted.json()["job_id"]
    )
    (files_event,) = await flow.events(DELETE_DOCUMENT_FILES_TASK)
    assert files_event.job_id is not None
    assert (await flow.run(str(files_event.job_id))).status == JobStatus.SUCCEEDED
    assert flow.storage.objects == {}

    assert (await flow.document(doc_id)).deleted_at is not None
    gone = await flow.api.get(f"{API}/prospects/{pid}/documents/{doc_id}", headers=flow.h)
    assert gone.status_code == 404
    listed = await flow.api.get(f"{API}/prospects/{pid}/documents", headers=flow.h)
    assert listed.json()["items"] == []
    again = await flow.api.delete(f"{API}/prospects/{pid}/documents/{doc_id}", headers=flow.h)
    assert again.status_code == 404
    audit = await flow.session.scalar(
        select(AuditEvent).where(AuditEvent.action == "document.deleted")
    )
    assert audit is not None and audit.entity_id == doc_id


async def test_download_url_rules(flow: Flow) -> None:
    pid = await flow.prospect()
    good_id, good = await flow.upload(pid, "a.pdf", files.pdf())
    await flow.run(good.json()["job_id"])
    bad_id, bad = await flow.upload(pid, "x.pdf", files.EXE)
    await flow.run(bad.json()["job_id"])
    url = await flow.api.post(
        f"{API}/prospects/{pid}/documents/{good_id}/download-url", headers=flow.h
    )
    assert url.status_code == 200 and url.json()["url"].startswith("https://storage.test/")
    refused = await flow.api.post(
        f"{API}/prospects/{pid}/documents/{bad_id}/download-url", headers=flow.h
    )
    assert refused.status_code == 409


async def test_list_pagination_and_query_count(flow: Flow, query_counter: QueryCounter) -> None:
    pid = await flow.prospect()
    counts = []
    for total in (3, 30):
        while (
            len(
                (
                    await flow.api.get(f"{API}/prospects/{pid}/documents?limit=100", headers=flow.h)
                ).json()["items"]
            )
            < total
        ):
            await flow.presign(pid, f"{uuid.uuid4().hex}.txt", b"x")
        query_counter.count = 0
        page = await flow.api.get(f"{API}/prospects/{pid}/documents?limit=25", headers=flow.h)
        counts.append(query_counter.count)
    assert counts[0] == counts[1] <= 4  # auth + prospect check + page; nothing per row
    first = page.json()
    rest = await flow.api.get(
        f"{API}/prospects/{pid}/documents?limit=25&cursor={first['next_cursor']}", headers=flow.h
    )
    ids = [d["id"] for d in first["items"] + rest.json()["items"]]
    assert len(ids) == len(set(ids)) == 30 and rest.json()["next_cursor"] is None
    bad = await flow.api.get(f"{API}/prospects/{pid}/documents?cursor=bm9wZQ", headers=flow.h)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_cursor"


@pytest.mark.parametrize(
    ("role", "write_ok"),
    [(Role.ADMIN, True), (Role.SALES, True), (Role.APPROVER, False), (Role.REVIEWER, False)],
)
async def test_rbac(
    api: AsyncClient,
    session: AsyncSession,
    storage: files.FakeStorage,
    member: Member,
    make_member: MakeMember,
    role: Role,
    write_ok: bool,
) -> None:
    owner = Flow(api, session, storage, await login(api, member))
    pid = await owner.prospect()
    doc_id, _ = await owner.upload(pid, "a.txt", b"hello")
    h = await login(api, await make_member(member.workspace_id, role))
    base = f"{API}/prospects/{pid}"
    assert (await api.get(f"{base}/documents", headers=h)).status_code == 200
    assert (await api.get(f"{base}/documents/{doc_id}", headers=h)).status_code == 200
    assert (await api.get(f"{base}/crawl-pages", headers=h)).status_code == 200
    expected = (201, 202, 202) if write_ok else (403, 403, 403)
    presign = await api.post(
        f"{base}/uploads/presign", json={"filename": "b.txt", "size_bytes": 1}, headers=h
    )
    crawl = await api.post(f"{base}/crawl-jobs", headers=h)
    delete = await api.delete(f"{base}/documents/{doc_id}", headers=h)
    assert (presign.status_code, crawl.status_code, delete.status_code) == expected


async def test_real_storage_round_trip(
    client: AsyncClient, member: Member, session: AsyncSession
) -> None:
    """Presign -> real PUT to Garage -> completion HEAD check (no fake storage)."""
    h = await login(client, member)
    pid = (
        await client.post(f"{API}/prospects", json={"company_name": "Real S3"}, headers=h)
    ).json()["id"]
    data = files.pdf()
    pre = (
        await client.post(
            f"{API}/prospects/{pid}/uploads/presign",
            json={"filename": "real.pdf", "size_bytes": len(data)},
            headers=h,
        )
    ).json()
    async with httpx.AsyncClient() as raw:
        put = await raw.put(pre["upload_url"], content=data, headers=pre["headers"])
        assert put.status_code == 200
        unsigned = await raw.put(pre["upload_url"], content=data, headers={"Content-Type": "x/y"})
        assert unsigned.status_code == 403  # the content type is part of the signature
    done = await client.post(
        f"{API}/prospects/{pid}/uploads/complete",
        json={"document_id": pre["document_id"]},
        headers={**h, "Idempotency-Key": "real-1"},
    )
    assert done.status_code == 202, done.text
    doc = await session.get_one(Document, uuid.UUID(pre["document_id"]))
    await get_storage().delete(get_storage().uploads, doc.object_key)


# --------------------------------------------------------------------------- crawl


SITE = {
    "example.com/robots.txt": lambda r: httpx.Response(
        200, text="User-agent: *\nDisallow: /private\n"
    ),
    "example.com/": html(
        "<title>Home</title><main><h1>Northwind</h1><p>We insure boats.</p>"
        '<a href="/about#team">About</a><a href="/private/x">P</a><a href="/logo.png">L</a>'
        '<a href="/search?q=1">S</a><a href="https://other.test/">O</a>'
        '<a href="mailto:a@b.c">M</a><a href="/cart">C</a></main>'
    ),
    "example.com/about": html('<h1>About</h1><p>Founded 1990.</p><a href="/team">T</a>'),
    "example.com/team": html('<h1>Team</h1><p>Ten people.</p><a href="/deeper">D</a>'),
    "example.com/deeper": html("<p>too deep</p>"),
}


async def _crawl(flow: Flow, pid: str, web: Web) -> Job:
    r = await flow.api.post(f"{API}/prospects/{pid}/crawl-jobs", headers=flow.h, json={})
    assert r.status_code == 202, r.text
    job_id = uuid.UUID(r.json()["job_id"])
    event = await flow.session.scalar(select(OutboxEvent).where(OutboxEvent.job_id == job_id))
    assert event is not None and event.queue == "crawl"
    kwargs = {k: v for k, v in event.payload.items() if k != "job_id"}
    handler = functools.partial(
        crawl_service.run_crawl,
        resolver=web.resolve,
        transport=httpx.MockTransport(web.handler),
        storage=cast(Any, flow.storage),
    )
    await run_job(job_id, handler, kwargs)
    return await flow.session.get_one(Job, job_id, populate_existing=True)


async def test_crawl_is_bounded_and_records_provenance(flow: Flow) -> None:
    pid = await flow.prospect("https://example.com")
    web = Web({"example.com": [[PUBLIC]]}, dict(SITE))
    job = await _crawl(flow, pid, web)
    assert job.status == JobStatus.SUCCEEDED, job.safe_error_code
    pages = {
        p.url: p
        for p in await flow.session.scalars(select(CrawlPage).where(CrawlPage.job_id == job.id))
    }
    assert set(pages) == {
        "https://example.com/",
        "https://example.com/about",
        "https://example.com/team",
    }  # robots, depth 2, assets, queries, account paths and other sites are skipped
    home = pages["https://example.com/"]
    assert home.status == CrawlPageStatus.FETCHED and home.title == "Home"
    assert home.http_status == 200 and home.content_hash and home.fetched_at
    paths = [r.url.path for r in web.requests]
    assert "/private/x" not in paths and "/deeper" not in paths
    assert all(r.headers["user-agent"] == get_settings().crawler_user_agent for r in web.requests)

    events = await flow.events(INDEX_SOURCE_TASK)
    assert len(events) == 3
    request = IndexSourceRequest.model_validate(events[0].payload)
    assert request.source_type == SourceType.WEBSITE
    extracted = ExtractedDocument.model_validate_json(
        flow.storage.objects[("uploads", request.extracted_object_key)]
    )
    assert extracted.url and all(b.location.url == extracted.url for b in extracted.blocks)

    listed = await flow.api.get(
        f"{API}/prospects/{pid}/crawl-pages?job_id={job.id}", headers=flow.h
    )
    assert len(listed.json()["items"]) == 3

    # Second crawl: unchanged pages are recorded but not re-indexed.
    web2 = Web({"example.com": [[PUBLIC]]}, dict(SITE))
    job2 = await _crawl(flow, pid, web2)
    assert job2.status == JobStatus.SUCCEEDED
    statuses = set(
        await flow.session.scalars(select(CrawlPage.status).where(CrawlPage.job_id == job2.id))
    )
    assert statuses == {CrawlPageStatus.UNCHANGED}
    assert len(await flow.events(INDEX_SOURCE_TASK)) == 3


@pytest.mark.parametrize(
    ("dns", "routes", "code"),
    [
        ({"example.com": [["10.0.0.1"]]}, {}, "crawl_private_address"),
        ({"example.com": [["::ffff:127.0.0.1"]]}, {}, "crawl_private_address"),
        ({}, {}, "crawl_dns_failed"),
        (
            {"example.com": [[PUBLIC]]},
            {
                "example.com/robots.txt": lambda r: httpx.Response(
                    200, text="User-agent: *\nDisallow: /"
                )
            },
            "crawl_robots_disallowed",
        ),
        (
            {"example.com": [[PUBLIC]], "meta.example.com": [["169.254.169.254"]]},
            {
                "example.com/": lambda r: httpx.Response(
                    302, headers={"Location": "http://meta.example.com/"}
                )
            },
            "crawl_private_address",
        ),
    ],
)
async def test_crawl_fails_safely(
    flow: Flow, dns: dict[str, list[list[str]]], routes: dict[str, Any], code: str
) -> None:
    pid = await flow.prospect("https://example.com")
    web = Web(dns, routes)
    job = await _crawl(flow, pid, web)
    assert job.status == JobStatus.FAILED and job.safe_error_code == code
    assert job.safe_error_message and "169.254" not in job.safe_error_message
    assert all(r.headers["host"] != "meta.example.com" for r in web.requests)
    assert all(ip_allowed(r.url.host) for r in web.requests)  # nothing internal was contacted


async def test_crawl_request_rules(flow: Flow) -> None:
    no_site = await flow.prospect(None)
    r = await flow.api.post(f"{API}/prospects/{no_site}/crawl-jobs", headers=flow.h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "website_missing"

    pid = await flow.prospect()
    key = {"Idempotency-Key": "crawl-1"}
    first = await flow.api.post(f"{API}/prospects/{pid}/crawl-jobs", headers={**flow.h, **key})
    replay = await flow.api.post(f"{API}/prospects/{pid}/crawl-jobs", headers={**flow.h, **key})
    assert first.status_code == replay.status_code == 202 and first.json() == replay.json()
    busy = await flow.api.post(f"{API}/prospects/{pid}/crawl-jobs", headers=flow.h)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "crawl_in_progress"
    other_body = await flow.api.post(
        f"{API}/prospects/{pid}/crawl-jobs", headers={**flow.h, **key}, json={"max_pages": 3}
    )
    assert other_body.status_code == 409
    event = await flow.session.scalar(
        select(OutboxEvent).where(OutboxEvent.job_id == uuid.UUID(first.json()["job_id"]))
    )
    assert (
        event is not None
        and int(str(event.payload["max_pages"])) <= get_settings().crawler_max_pages
    )
