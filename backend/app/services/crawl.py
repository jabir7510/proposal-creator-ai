"""Website crawl: job creation (request side) and the bounded crawl itself (worker side).

The crawl stays on the prospect's registrable domain, honours robots.txt, and is bounded by
pages, depth, bytes, per-request and total time, and per-host concurrency. Each HTML page is
extracted to an `ExtractedDocument` in object storage and gets its own indexing job; a page
whose content hash matches the previous crawl is recorded as `unchanged` and not re-indexed.
"""

import asyncio
import hashlib
import re
import uuid
from collections import deque
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import structlog
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ConflictError
from app.core.principal import Principal
from app.domain.contracts import INDEX_SOURCE_TASK, PURGE_SOURCE_TASK, SourceType
from app.ingestion.parsers.base import Caps, SourceMeta
from app.ingestion.parsers.html import parse_html
from app.ingestion.parsers.pdf import parse as parse_pdf
from app.models.crawl import CrawlPage, CrawlPageStatus
from app.models.jobs import Job, JobStatus
from app.models.prospects import ProspectStatus
from app.providers.crawler import (
    BlockedURLError,
    FetchResult,
    Resolver,
    SafeFetcher,
    canonical,
    check_url,
    fetch_rendered_html,
    registrable_domain,
    same_site,
    system_resolver,
)
from app.providers.storage import Keys, ObjectStorage, get_storage
from app.repositories import documents as repo
from app.schemas.documents import CrawlRequest
from app.schemas.jobs import JobAccepted
from app.services import audit, jobs
from app.services import prospects as prospect_service
from app.services.document_pipeline import index_payload
from app.services.idempotency import run_idempotent
from app.workers.base import JobContext, PermanentJobError, TransientJobError

CRAWL_TASK = "crawl.website"
CRAWL_JOB_TYPE = "website_crawl"
log = structlog.get_logger("crawler")
ROBOTS_MAX_BYTES = 512 * 1024
MAX_CRAWL_DELAY = 5.0
_SKIP_PATH = re.compile(
    r"/(log-?out|sign-?out|log-?in|sign-?in|register|account|my-account|cart|basket|checkout|"
    r"search|wp-admin|wp-login|feed|calendar)(/|$|\.)",
    re.IGNORECASE,
)
_ASSET = re.compile(
    r"\.(jpe?g|png|gif|webp|avif|svg|ico|bmp|css|js|mjs|json|xml|rss|pdf|zip|gz|tgz|rar|7z|tar|"
    r"mp3|mp4|m4a|avi|mov|webm|wav|woff2?|ttf|otf|eot|exe|msi|dmg|apk|docx?|xlsx?|pptx?|csv|txt)$",
    re.IGNORECASE,
)
SAFE_FAILURES = {
    "private_address": "The website address points to a private or reserved network and was "
    "not crawled.",
    "dns_failed": "The website address could not be resolved.",
    "scheme_not_allowed": "Only http and https websites can be crawled.",
    "port_not_allowed": "Only websites on the standard ports can be crawled.",
    "credentials_in_url": "Website addresses with credentials cannot be crawled.",
    "off_site": "The website redirected to a different domain, which is not crawled.",
    "invalid_url": "The website address is not valid.",
    "robots_disallowed": "The website's robots.txt does not allow crawling.",
    "unreachable": "The website could not be reached.",
}


# --------------------------------------------------------------------------- request side


async def start_crawl(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    body: CrawlRequest,
    idempotency_key: str | None,
    settings: Settings,
) -> JobAccepted:
    async def action() -> JobAccepted:
        prospect = await prospect_service.get_or_404(
            session, principal, prospect_id, for_update=True
        )
        if prospect.status == ProspectStatus.ARCHIVED:
            raise ConflictError("Archived leads cannot be crawled", code="prospect_archived")
        if not prospect.website:
            raise ConflictError("Add a website to this lead first", code="website_missing")
        try:
            check_url(prospect.website)  # static checks now; DNS is checked by the worker
        except BlockedURLError as exc:
            raise AppError(
                SAFE_FAILURES.get(exc.code, "This website address cannot be crawled."),
                code="crawl_target_not_allowed",
            ) from exc
        running = await session.scalar(
            select(Job.id)
            .where(
                Job.workspace_id == principal.workspace_id,
                Job.prospect_id == prospect_id,
                Job.job_type == CRAWL_JOB_TYPE,
                Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
            )
            .limit(1)
        )
        if running is not None:
            raise ConflictError(
                "A crawl is already running for this lead", code="crawl_in_progress"
            )
        job = jobs.create_job(
            session,
            workspace_id=principal.workspace_id,
            prospect_id=prospect_id,
            entity_id=prospect_id,
            job_type=CRAWL_JOB_TYPE,
            task_name=CRAWL_TASK,
            queue="crawl",
            created_by=principal.user_id,
            max_retries=2,
            payload={
                "start_url": prospect.website,
                "max_pages": min(
                    body.max_pages or settings.crawler_max_pages, settings.crawler_max_pages
                ),
                "max_depth": min(
                    settings.crawler_max_depth if body.max_depth is None else body.max_depth,
                    settings.crawler_max_depth,
                ),
            },
        )
        audit.record(
            session,
            principal=principal,
            action="crawl.requested",
            entity_type="job",
            entity_id=job.id,
            prospect_id=prospect_id,
        )
        return JobAccepted(job_id=job.id, status=job.status)

    return await run_idempotent(
        session,
        principal,
        scope=f"crawl:create:{prospect_id}",
        key=idempotency_key,
        body=body,
        response_model=JobAccepted,
        action=action,
    )


# --------------------------------------------------------------------------- worker side


def _wanted(url: str, site: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.query:
        return False
    if not same_site(parts.hostname or "", site):
        return False
    return not (_SKIP_PATH.search(parts.path) or _ASSET.search(parts.path))


async def _robots(fetcher: SafeFetcher, start: str, user_agent: str) -> RobotFileParser:
    """RFC 9309: 4xx means no restrictions; 5xx or unreachable means do not crawl."""
    parts = urlsplit(start)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    parser = RobotFileParser(robots_url)
    result = await fetcher.fetch(robots_url, html_only=False)
    if result.blocked:
        raise BlockedURLError(result.error_code or "private_address")
    if result.status is None:
        raise TransientJobError("crawl_unreachable", SAFE_FAILURES["unreachable"])
    if 400 <= result.status < 500:
        parser.parse(["User-agent: *", "Disallow:"])
    elif result.body is not None and result.status == 200:
        text = result.body[:ROBOTS_MAX_BYTES].decode("utf-8", "replace")
        parser.parse(text.splitlines())
    else:
        parser.parse(["User-agent: *", "Disallow: /"])
    return parser


class CrawlRun:
    def __init__(
        self,
        ctx: JobContext,
        settings: Settings,
        storage: ObjectStorage,
        fetcher: SafeFetcher,
        site: str,
    ) -> None:
        self.ctx, self.settings, self.storage, self.fetcher, self.site = (
            ctx,
            settings,
            storage,
            fetcher,
            site,
        )
        self.counts: dict[str, int] = {}
        if ctx.prospect_id is None:
            raise PermanentJobError("invalid_job", "Crawl job has no lead")
        self.prospect_id: uuid.UUID = ctx.prospect_id

    async def record(
        self,
        url: str,
        depth: int,
        result: FetchResult,
        status: CrawlPageStatus,
        *,
        error_code: str | None = None,
        page_id: uuid.UUID | None = None,
        title: str | None = None,
        content_hash: str | None = None,
        key: str | None = None,
        index: bool = False,
        supersedes: uuid.UUID | None = None,
    ) -> bool:
        """Upserts the page row (one per URL per crawl; a retried attempt keeps the first) and,
        for new content, its indexing job, in one transaction."""
        page_id = page_id or uuid.uuid4()
        async with self.ctx.sessionmaker() as session:
            inserted = await session.scalar(
                insert(CrawlPage)
                .values(
                    id=page_id,
                    workspace_id=self.ctx.workspace_id,
                    prospect_id=self.prospect_id,
                    job_id=self.ctx.job_id,
                    url=url[:2048],
                    final_url=(result.final_url or "")[:2048] or None,
                    depth=depth,
                    status=status,
                    http_status=result.status,
                    content_type=(result.content_type or None) and result.content_type[:120],
                    title=title[:300] if title else None,
                    content_hash=content_hash,
                    byte_size=len(result.body) if result.body is not None else None,
                    extracted_object_key=key,
                    error_code=error_code or result.error_code,
                    fetched_at=datetime.now(UTC) if result.status is not None else None,
                )
                .on_conflict_do_nothing(index_elements=["job_id", "url"])
                .returning(CrawlPage.id)
            )
            if inserted is not None and index and key:
                jobs.create_job(
                    session,
                    workspace_id=self.ctx.workspace_id,
                    prospect_id=self.prospect_id,
                    entity_id=page_id,
                    job_type="source_index",
                    task_name=INDEX_SOURCE_TASK,
                    queue="ingestion",
                    payload=index_payload(
                        self.ctx.workspace_id,
                        self.prospect_id,
                        SourceType.WEBSITE.value,
                        page_id,
                        1,
                        key,
                    ),
                )
                if supersedes is not None:  # the old version of this page leaves the index
                    jobs.create_job(
                        session,
                        workspace_id=self.ctx.workspace_id,
                        prospect_id=self.prospect_id,
                        entity_id=supersedes,
                        job_type="source_purge",
                        task_name=PURGE_SOURCE_TASK,
                        queue="ingestion",
                        payload={
                            "workspace_id": str(self.ctx.workspace_id),
                            "prospect_id": str(self.prospect_id),
                            "source_id": str(supersedes),
                        },
                    )
            await session.commit()
        if inserted is not None:
            self.counts[status.value] = self.counts.get(status.value, 0) + 1
        return inserted is not None

    async def handle(self, url: str, depth: int, result: FetchResult) -> list[str]:
        """Stores one fetched URL. Returns raw links for the frontier."""
        pdf_bytes: bytes | None = None
        if result.body is None:
            rendered = (
                await fetch_rendered_html(
                    result.final_url or url,
                    site=self.site,
                    user_agent=self.fetcher.user_agent,
                    resolver=self.fetcher.resolver,
                )
                if not result.blocked
                and result.error_code in ("http_error", "timeout", "network_error")
                else None
            )
            if rendered is None:
                status = (
                    CrawlPageStatus.BLOCKED
                    if result.blocked
                    else (
                        CrawlPageStatus.SKIPPED
                        if result.error_code in ("not_html", "too_large")
                        else CrawlPageStatus.FAILED
                    )
                )
                await self.record(url, depth, result, status)
                return []
            final_url, html, pdf_bytes = rendered
            body_bytes = html.encode("utf-8")
            result = FetchResult(
                url=result.url,
                final_url=final_url,
                status=200,
                content_type="text/html",
                body=body_bytes,
            )
        else:
            body_bytes = result.body
            html = body_bytes.decode("utf-8", "replace")
            final_url = result.final_url or url

        content_hash = hashlib.sha256(body_bytes).hexdigest()
        page_id = uuid.uuid4()
        meta = SourceMeta(self.ctx.workspace_id, self.prospect_id, page_id, 1, url=final_url)
        extracted, links = await asyncio.to_thread(parse_html, html, meta)
        async with self.ctx.sessionmaker() as session:
            previous = await repo.previous_page(
                session, self.ctx.workspace_id, self.prospect_id, final_url, self.ctx.job_id
            )
        if previous is not None and previous.content_hash == content_hash:
            await self.record(
                url,
                depth,
                result,
                CrawlPageStatus.UNCHANGED,
                title=extracted.title,
                content_hash=content_hash,
                key=previous.extracted_object_key,
            )
            return links
        if not extracted.blocks:
            if pdf_bytes is None:
                rendered = await fetch_rendered_html(
                    final_url,
                    site=self.site,
                    user_agent=self.fetcher.user_agent,
                    resolver=self.fetcher.resolver,
                )
                if rendered is not None:
                    final_url, rendered_html, pdf_bytes = rendered
                    meta = SourceMeta(
                        self.ctx.workspace_id, self.prospect_id, page_id, 1, url=final_url
                    )
                    extracted, links = await asyncio.to_thread(parse_html, rendered_html, meta)
                    content_hash = hashlib.sha256(
                        rendered_html.encode("utf-8", "replace")
                    ).hexdigest()
            if not extracted.blocks and pdf_bytes:
                pdf_doc = await asyncio.to_thread(parse_pdf, pdf_bytes, meta, Caps())
                if pdf_doc.blocks:
                    extracted = pdf_doc.model_copy(
                        update={"source_type": SourceType.WEBSITE, "url": final_url}
                    )
                    content_hash = hashlib.sha256(pdf_bytes).hexdigest()
            log.info(
                "crawl_browser_fallback",
                url=final_url,
                blocks=len(extracted.blocks),
                links=len(links),
            )
        if not extracted.blocks:
            await self.record(
                url,
                depth,
                result,
                CrawlPageStatus.SKIPPED,
                error_code="no_text",
                title=extracted.title,
                content_hash=content_hash,
            )
            return links
        key = Keys.crawl_page(self.ctx.workspace_id, self.prospect_id, self.ctx.job_id, page_id)
        await self.storage.put_bytes(
            self.storage.uploads,
            key,
            extracted.model_dump_json().encode(),
            "application/json",
            metadata={"parser-version": extracted.parser_version},
        )
        stored = await self.record(
            url,
            depth,
            result,
            CrawlPageStatus.FETCHED,
            page_id=page_id,
            title=extracted.title,
            content_hash=content_hash,
            key=key,
            index=True,
            supersedes=previous.id if previous is not None else None,
        )
        if not stored:  # a previous attempt of this job already recorded the URL
            await self.storage.delete(self.storage.uploads, key)
        return links


async def run_crawl(
    ctx: JobContext,
    start_url: str,
    max_pages: int,
    max_depth: int,
    *,
    resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
    storage: ObjectStorage | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    storage = storage or get_storage()
    max_pages = min(max_pages, settings.crawler_max_pages)
    max_depth = min(max_depth, settings.crawler_max_depth)
    try:
        parts = check_url(start_url)
    except BlockedURLError as exc:
        raise PermanentJobError(
            f"crawl_{exc.code}", SAFE_FAILURES.get(exc.code, "Not allowed")
        ) from exc
    start = canonical(start_url)
    site = registrable_domain(parts.hostname or "")
    timeout = httpx.Timeout(settings.crawler_request_timeout_seconds)
    limits = httpx.Limits(max_connections=settings.crawler_per_host_concurrency * 2)
    async with httpx.AsyncClient(
        timeout=timeout,
        limits=limits,
        follow_redirects=False,
        trust_env=False,  # never route through an environment proxy
        transport=transport,
    ) as client:
        fetcher = SafeFetcher(
            client,
            site=site,
            user_agent=settings.crawler_user_agent,
            max_bytes=settings.crawler_max_page_bytes,
            max_retries=settings.crawler_max_retries,
            per_host_concurrency=settings.crawler_per_host_concurrency,
            resolver=resolver,
        )
        run = CrawlRun(ctx, settings, storage, fetcher, site)
        stopped = None
        try:
            async with asyncio.timeout(settings.crawler_total_timeout_seconds):
                stopped = await _crawl(ctx, run, fetcher, start, max_pages, max_depth, settings)
        except TimeoutError:
            stopped = "time_limit"
        except (BotoCoreError, ClientError) as exc:
            raise TransientJobError("storage_unavailable", "File storage unavailable") from exc
    return {"pages": run.counts, "stopped": stopped, "site": site}


async def _crawl(
    ctx: JobContext,
    run: CrawlRun,
    fetcher: SafeFetcher,
    start: str,
    max_pages: int,
    max_depth: int,
    settings: Settings,
) -> str | None:
    await ctx.progress(5, "robots")
    try:
        robots = await _robots(fetcher, start, settings.crawler_user_agent)
    except BlockedURLError as exc:
        raise PermanentJobError(
            f"crawl_{exc.code}", SAFE_FAILURES.get(exc.code, "Not allowed")
        ) from exc
    if not robots.can_fetch(settings.crawler_user_agent, start):
        raise PermanentJobError("crawl_robots_disallowed", SAFE_FAILURES["robots_disallowed"])
    delay = min(float(robots.crawl_delay(settings.crawler_user_agent) or 0), MAX_CRAWL_DELAY)
    batch_size = 1 if delay else settings.crawler_per_host_concurrency
    frontier: deque[tuple[str, int]] = deque([(start, 0)])
    seen = {start}
    attempted = 0
    first = True
    while frontier and attempted < max_pages:
        if await ctx.is_cancelled():
            return "cancelled"
        batch = [
            frontier.popleft() for _ in range(min(batch_size, len(frontier), max_pages - attempted))
        ]
        attempted += len(batch)
        async with asyncio.TaskGroup() as group:  # network only; no shared DB session
            tasks = [group.create_task(fetcher.fetch(url)) for url, _ in batch]
        for (url, depth), task in zip(batch, tasks, strict=True):
            result = task.result()
            if first:
                first = False
                if result.blocked:
                    code = result.error_code or "private_address"
                    await run.record(url, depth, result, CrawlPageStatus.BLOCKED)
                    raise PermanentJobError(f"crawl_{code}", SAFE_FAILURES.get(code, "Not allowed"))
                if result.body is None and result.status is None:
                    await run.record(url, depth, result, CrawlPageStatus.FAILED)
                    raise TransientJobError("crawl_unreachable", SAFE_FAILURES["unreachable"])
            links = await run.handle(url, depth, result)
            if depth >= max_depth:
                continue
            base = result.final_url or url
            for href in links:
                if href.startswith(("mailto:", "tel:", "javascript:", "data:", "#")):
                    continue
                try:
                    absolute = canonical(urljoin(base, href))
                except ValueError:
                    continue
                if absolute in seen or not _wanted(absolute, run.site):
                    continue
                if not robots.can_fetch(settings.crawler_user_agent, absolute):
                    continue
                seen.add(absolute)
                frontier.append((absolute, depth + 1))
        await ctx.progress(5 + int(90 * attempted / max_pages), "crawling")
        if delay:
            await asyncio.sleep(delay)
    return "max_pages" if frontier else None
