"""Live scraper for the company knowledge base on https://ainsurtek.com/."""

import html
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.principal import Principal
from app.models.jobs import Job
from app.models.knowledge import Capability, CapabilityKind, CapabilityStatus
from app.providers.crawler import (
    BlockedURLError,
    FetchResult,
    SafeFetcher,
    check_url,
    registrable_domain,
)
from app.schemas.knowledge import CapabilityCreate, CapabilityScrapeRequest
from app.services import audit, jobs
from app.services.capabilities import index_capability, transition

SCRAPE_CATALOG_TASK = "catalog.scrape"
_SKIP_SLUGS = frozenset({"about-us", "contact-us", "our-team", "products", "services"})
_ALIF_DEFAULT_SUMMARY = (
    "Alif & Mehr is AInsurtech's 3D interactive AI assistant / virtual chatbot for digital "
    "customer engagement. Official website capabilities include Advanced NLP for natural "
    "conversation understanding, Interactive Animation (lifelike 3D characters with realistic "
    "movements), Voice Recognition (accurate processing of spoken commands and dynamic, "
    "interactive responses), Web Navigation (responding and redirecting users to web "
    "applications based on input), and Customizable and Continuous Training (tailorable "
    "responses, ongoing learning, and brand alignment)."
)


class CatalogScrapeError(Exception):
    """Safe, user-displayable error raised by live catalogue scraping."""

    def __init__(self, code: str, safe_message: str) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


@dataclass(frozen=True)
class _WpSpec:
    key: str
    kind: CapabilityKind
    category: str
    industries: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()


_ALL_INSURANCE = (
    "General insurance",
    "Takaful",
    "Life insurance",
    "Medical insurance",
    "Insurance broking",
)
_ALL_BFSI = (*_ALL_INSURANCE, "Banking and financial services (BFSI)")

_WP_SPECS: dict[str, _WpSpec] = {
    "icor": _WpSpec(
        "icor", CapabilityKind.PRODUCT, "Product", ("General insurance", "Insurance broking")
    ),
    "zeos": _WpSpec(
        "zeos",
        CapabilityKind.PRODUCT,
        "Product",
        ("Banking and financial services (BFSI)", "General insurance", "Life insurance"),
    ),
    "adpt": _WpSpec("adpt", CapabilityKind.PRODUCT, "Product", _ALL_INSURANCE[:4]),
    "cecl": _WpSpec(
        "cecl",
        CapabilityKind.PRODUCT,
        "Product",
        (*_ALL_INSURANCE[:4], "Banking and financial services (BFSI)"),
    ),
    "smrt": _WpSpec(
        "smrt",
        CapabilityKind.PRODUCT,
        "Product",
        ("General insurance", "Medical insurance", "Takaful", "Insurance broking"),
    ),
    "rapd": _WpSpec("rapd", CapabilityKind.PRODUCT, "Product", _ALL_INSURANCE),
    "imap": _WpSpec("imap", CapabilityKind.PRODUCT, "Product", _ALL_INSURANCE),
    "dg": _WpSpec(
        "dg",
        CapabilityKind.PRODUCT,
        "Product",
        (*_ALL_INSURANCE[:4], "Banking and financial services (BFSI)"),
    ),
    "ai-connect": _WpSpec(
        "ai-connect",
        CapabilityKind.PRODUCT,
        "Product",
        _ALL_BFSI,
        (
            "Not an external customer chatbot or website API connector (use Alif & Mehr for "
            "customer-facing AI assistant or Custom Development / OZCO for integrations)",
        ),
    ),
    "ctax": _WpSpec(
        "ctax",
        CapabilityKind.PRODUCT,
        "Product",
        (*_ALL_INSURANCE[:4], "Banking and financial services (BFSI)"),
    ),
    "cris": _WpSpec(
        "cris",
        CapabilityKind.PRODUCT,
        "Product",
        ("Banking and financial services (BFSI)", "General insurance", "Takaful"),
    ),
    "ozco": _WpSpec("ozco", CapabilityKind.PRODUCT, "Product", _ALL_BFSI),
    "management-consulting": _WpSpec(
        "service-management-consulting", CapabilityKind.SERVICE, "Service", _ALL_INSURANCE
    ),
    "actuarial": _WpSpec(
        "service-actuarial", CapabilityKind.SERVICE, "Service", _ALL_INSURANCE[:4]
    ),
    "tax": _WpSpec("service-tax", CapabilityKind.SERVICE, "Service"),
    "technology": _WpSpec("service-technology", CapabilityKind.SERVICE, "Service", _ALL_BFSI),
    "grc": _WpSpec("service-grc", CapabilityKind.SERVICE, "Service"),
    "bps": _WpSpec("service-business-process", CapabilityKind.SERVICE, "Service", _ALL_INSURANCE),
    "esg": _WpSpec("service-esg", CapabilityKind.SERVICE, "Service"),
}

_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("segment-general-insurance", "General insurance"),
    ("segment-takaful", "Takaful"),
    ("segment-life-insurance", "Life insurance"),
    ("segment-medical-insurance", "Medical insurance"),
    ("segment-insurance-broking", "Insurance broking"),
)

_TECH_CAPABILITIES: tuple[tuple[str, str, str], ...] = (
    ("tech-core-insurance-broking", "Insurance core and broking systems", "icor"),
    ("tech-compliance", "Compliance solutions", "compliance"),
    ("tech-payment-solutions", "Payment solutions", "payment"),
    ("tech-erp", "ERP", "erp"),
    ("tech-business-intelligence", "Business intelligence", "business intelligence"),
    ("tech-ifrs-9-17", "IFRS 9 and IFRS 17", "ifrs"),
    ("tech-digitalisation", "Digitalisation", "digital"),
    ("tech-mobility", "Mobility", "mobility"),
    ("tech-ai", "Artificial intelligence", "ai"),
)


@dataclass
class ScrapedSources:
    base_url: str
    wp_pages: list[dict[str, Any]]
    html_pages: dict[str, str]


def create_scrape_job(
    session: AsyncSession, principal: Principal, data: CapabilityScrapeRequest
) -> Job:
    payload = {"base_url": str(data.base_url), "update_existing": data.update_existing}
    job = jobs.create_job(
        session,
        workspace_id=principal.workspace_id,
        job_type="catalog.scrape",
        task_name=SCRAPE_CATALOG_TASK,
        queue="ingestion",
        created_by=principal.user_id,
        payload=payload,
    )
    audit.record(
        session,
        principal=principal,
        action="capability_scrape.requested",
        entity_type="job",
        entity_id=job.id,
        details=payload,
    )
    return job


def _clean_text(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return " ".join(html.unescape(soup.get_text(" ", strip=True)).split())


def _extract_sections(raw_html: str) -> dict[str, str]:
    """Extracts heading -> paragraph/list text from rendered WordPress template pages."""
    soup = BeautifulSoup(raw_html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    sections: dict[str, list[str]] = {}
    for heading in soup.find_all(["h2", "h3"]):
        title = " ".join(heading.get_text(" ", strip=True).split())
        if not title:
            continue
        container: Tag | None = heading.parent if isinstance(heading.parent, Tag) else None
        # Walk up once to row/section container if the heading sits in a small column wrapper.
        if container is not None and isinstance(container.parent, Tag):
            parent_text = " ".join(container.get_text(" ", strip=True).split())
            if len(parent_text) <= len(title) + 20:
                container = container.parent
        body = " ".join(container.get_text(" ", strip=True).split()) if container else title
        if body.startswith(title):
            body = body[len(title) :].strip()
        if body:
            sections.setdefault(title.lower(), []).append(body)
    return {k: " ".join(dict.fromkeys(v)) for k, v in sections.items()}


def _truncate(text: str, limit: int = 3500) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3].rsplit(" ", 1)[0] + "..."


def _site_url(base_url: str, path: str) -> str:
    parts = urlsplit(base_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    return urljoin(origin, path)


async def fetch_catalog_sources(
    base_url: str, *, fetcher: SafeFetcher | None = None
) -> ScrapedSources:
    """Fetches public pages from https://ainsurtek.com/ through the SSRF-safe fetcher."""
    parts = check_url(base_url)
    site = registrable_domain(parts.hostname or "ainsurtek.com")
    settings = get_settings()

    async def _fetch_all(active: SafeFetcher) -> ScrapedSources:
        targets = {
            "wp_pages": _site_url(base_url, "/wp-json/wp/v2/pages?per_page=100"),
            "home": _site_url(base_url, "/"),
            "about": _site_url(base_url, "/about-us/"),
            "services": _site_url(base_url, "/services/"),
            "technology": _site_url(base_url, "/technology/"),
        }
        results: dict[str, FetchResult] = {}
        for name, url in targets.items():
            results[name] = await active.fetch(url, html_only=(name != "wp_pages"))

        wp_pages: list[dict[str, Any]] = []
        wp_res = results["wp_pages"]
        if wp_res.body and wp_res.status == 200:
            try:
                loaded = json.loads(wp_res.body.decode("utf-8", errors="ignore"))
                if isinstance(loaded, list):
                    wp_pages = [p for p in loaded if isinstance(p, dict)]
            except json.JSONDecodeError:
                wp_pages = []

        html_pages: dict[str, str] = {}
        for key in ("home", "about", "services", "technology"):
            res = results[key]
            if res.body and res.status == 200:
                html_pages[key] = res.body.decode("utf-8", errors="ignore")

        if not wp_pages and not html_pages:
            raise CatalogScrapeError(
                "scrape_unreachable",
                "Could not retrieve any pages from the official website.",
            )
        return ScrapedSources(base_url=base_url, wp_pages=wp_pages, html_pages=html_pages)

    if fetcher is not None:
        return await _fetch_all(fetcher)

    async with httpx.AsyncClient(
        timeout=settings.crawler_request_timeout_seconds, verify=True
    ) as client:
        safe_fetcher = SafeFetcher(
            client,
            site=site,
            user_agent=settings.crawler_user_agent,
            max_bytes=settings.crawler_max_page_bytes,
            max_retries=settings.crawler_max_retries,
            per_host_concurrency=settings.crawler_per_host_concurrency,
        )
        return await _fetch_all(safe_fetcher)


def parse_scraped_catalog(
    sources: ScrapedSources, *, evidence_date: date | None = None
) -> list[CapabilityCreate]:
    """Turns fetched ainsurtek.com pages into validated CapabilityCreate records."""
    today = evidence_date or datetime.now(UTC).date()
    entries: dict[str, CapabilityCreate] = {}
    base = sources.base_url
    home_url = _site_url(base, "/")
    about_url = _site_url(base, "/about-us/")
    services_url = _site_url(base, "/services/")
    tech_url = _site_url(base, "/technology/")

    def put(payload: dict[str, Any]) -> None:
        try:
            item = CapabilityCreate.model_validate({"evidence_date": today, **payload})
        except ValidationError:
            return
        entries[item.key] = item

    # 1. Company profile (/about-us/)
    about_html = sources.html_pages.get("about", "")
    about_sections = _extract_sections(about_html) if about_html else {}
    about_text = _clean_text(about_html) if about_html else ""
    if "about us" in about_sections or "ajms" in about_text.lower():
        who = about_sections.get("who we are?", "")
        mission = about_sections.get("our mission", "")
        vision = about_sections.get("our vision", "")
        intro = about_sections.get("about us", "")
        parts = [p for p in (intro, who, mission, vision) if p]
        summary = _truncate(" ".join(parts) or about_text)
        put(
            {
                "key": "company-ainsurtech-overview",
                "name": "AInsurtech (AJMS Group) Company Profile",
                "kind": CapabilityKind.SERVICE,
                "category": "Company profile",
                "summary": summary,
                "industries": list(_ALL_BFSI),
                "source_urls": [home_url, about_url],
            }
        )

    # 2. Insurance segments from homepage / about-us
    home_html = sources.html_pages.get("home", "")
    combined_intro = (_clean_text(home_html) + " " + about_text).lower()
    for seg_key, seg_name in _SEGMENTS:
        if seg_name.lower() in combined_intro:
            put(
                {
                    "key": seg_key,
                    "name": seg_name,
                    "kind": CapabilityKind.SEGMENT,
                    "category": "Insurance segment",
                    "summary": (
                        f"AInsurtech lists {seg_name.lower()} among the insurance segments it "
                        "serves."
                    ),
                    "industries": [seg_name],
                    "source_urls": [home_url, about_url] if about_html else [home_url],
                }
            )

    # 3. Alif & Mehr on homepage (3D Interactive AI Assistant + ai-features.png)
    if home_html and ("alif" in home_html.lower() and "mehr" in home_html.lower()):
        has_feature_graphic = "ai-features.png" in home_html.lower()
        summary = (
            _ALIF_DEFAULT_SUMMARY
            if has_feature_graphic
            else (
                "Alif & Mehr is AInsurtech's Interactive AI Assistant featured on the official "
                "website."
            )
        )
        put(
            {
                "key": "alif-and-mehr",
                "name": "Alif & Mehr",
                "kind": CapabilityKind.PRODUCT,
                "category": "Product",
                "summary": summary,
                "use_cases": [
                    "3D interactive virtual AI assistant and conversational chatbot for websites",
                    "Voice-enabled spoken command recognition with dynamic interactive responses",
                    "Automated web application navigation and user redirection based on input",
                    (
                        "Brand-aligned customer engagement with continuous training and custom "
                        "responses"
                    ),
                ],
                "industries": list(_ALL_BFSI),
                "integration_needs": [
                    "Web application embedding and navigation/redirect endpoints",
                    "Domain knowledge base and brand training configuration",
                ],
                "exclusions": [
                    (
                        "Supported language list, hosting model, and licensing terms to be "
                        "confirmed with the product owner"
                    )
                ],
                "source_urls": [home_url],
            }
        )

    # 4. WordPress REST pages (products + dedicated service pages + any new pages)
    for page in sources.wp_pages:
        slug = str(page.get("slug") or "").strip().lower()
        if not slug or slug in _SKIP_SLUGS:
            continue
        rendered = str((page.get("content") or {}).get("rendered") or "")
        text = _clean_text(rendered)
        if not text:
            continue
        raw_title = html.unescape(str((page.get("title") or {}).get("rendered") or slug))
        title = " ".join(raw_title.split())
        link = str(page.get("link") or _site_url(base, f"/{slug}/"))
        spec = _WP_SPECS.get(slug)
        if spec is None:
            safe_key = re.sub(r"[^a-z0-9-]+", "-", slug).strip("-")[:80]
            if not safe_key:
                continue
            spec = _WpSpec(safe_key, CapabilityKind.PRODUCT, "Product", _ALL_INSURANCE)
        put(
            {
                "key": spec.key,
                "name": title,
                "kind": spec.kind,
                "category": spec.category,
                "summary": _truncate(text),
                "industries": list(spec.industries),
                "exclusions": list(spec.exclusions),
                "source_urls": [link],
            }
        )

    # 5. Services page sections (/services/)
    services_html = sources.html_pages.get("services", "")
    if services_html:
        sec = _extract_sections(services_html)
        if "ifrs 17 implementations" in sec:
            impl_text = sec["ifrs 17 implementations"]
            integ_text = sec.get("integration", "")
            put(
                {
                    "key": "service-ifrs17-implementation",
                    "name": "IFRS 17 Implementations",
                    "kind": CapabilityKind.SERVICE,
                    "category": "Service",
                    "summary": _truncate(f"{impl_text} {integ_text}".strip()),
                    "industries": list(_ALL_INSURANCE[:4]),
                    "source_urls": [services_url, _site_url(base, "/adpt/")],
                }
            )
        if "custom development" in sec:
            why_custom = sec.get("why custom development", "")
            put(
                {
                    "key": "service-custom-development",
                    "name": "Custom Software & Report Development",
                    "kind": CapabilityKind.SERVICE,
                    "category": "Service",
                    "summary": _truncate(f"{sec['custom development']} {why_custom}".strip()),
                    "industries": list(_ALL_BFSI),
                    "source_urls": [services_url],
                }
            )
        if "aml product rollout" in sec:
            put(
                {
                    "key": "service-aml-rollout",
                    "name": "AML Product Rollout (DIGI Suite)",
                    "kind": CapabilityKind.SERVICE,
                    "category": "Service",
                    "summary": _truncate(sec["aml product rollout"]),
                    "industries": [
                        *list(_ALL_INSURANCE[:4]),
                        "Banking and financial services (BFSI)",
                    ],
                    "source_urls": [services_url, _site_url(base, "/dg/")],
                }
            )
        if "bps" in sec:
            put(
                {
                    "key": "service-business-process",
                    "name": "Business process solutions",
                    "kind": CapabilityKind.SERVICE,
                    "category": "Service",
                    "summary": _truncate(sec["bps"]),
                    "industries": list(_ALL_INSURANCE),
                    "source_urls": [services_url, _site_url(base, "/bps/")],
                }
            )

    # 6. Technology capabilities (/technology/)
    tech_html = sources.html_pages.get("technology", "")
    tech_text = _clean_text(tech_html) if tech_html else ""
    if not tech_text and "service-technology" in entries:
        tech_text = entries["service-technology"].summary
    if tech_text:
        lowered = tech_text.lower()
        for tech_key, tech_name, marker in _TECH_CAPABILITIES:
            if marker in lowered:
                put(
                    {
                        "key": tech_key,
                        "name": tech_name,
                        "kind": CapabilityKind.TECHNOLOGY,
                        "category": "Technology capability",
                        "summary": (
                            f"The AInsurtech technology page describes {tech_name.lower()} as a "
                            "technology capability."
                        ),
                        "industries": list(_ALL_INSURANCE),
                        "source_urls": [tech_url],
                    }
                )

    return list(entries.values())


async def sync_scraped_capabilities(
    sm: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    actor: uuid.UUID | None,
    entries: list[CapabilityCreate],
    *,
    update_existing: bool = False,
) -> dict[str, int]:
    """Inserts new capabilities as drafts; optionally updates changed existing records as drafts."""
    now = datetime.now(UTC)
    rows = [
        {
            "id": uuid.uuid4(),
            "workspace_id": workspace_id,
            "created_by": actor,
            "status": CapabilityStatus.DRAFT,
            "revision": 1,
            "version": 1,
            **e.model_dump(mode="json", exclude={"evidence_date"}),
            "evidence_date": e.evidence_date or now.date(),
        }
        for e in entries
    ]

    inserted_ids: list[uuid.UUID] = []
    updated_ids: list[uuid.UUID] = []

    async with sm() as session:
        if rows:
            inserted_ids = list(
                (
                    await session.scalars(
                        insert(Capability)
                        .values(rows)
                        .on_conflict_do_nothing(index_elements=["workspace_id", "key"])
                        .returning(Capability.id)
                    )
                ).all()
            )

        if update_existing and entries:
            inserted_set = set(inserted_ids)
            existing = {
                c.key: c
                for c in (
                    await session.scalars(
                        select(Capability)
                        .where(
                            Capability.workspace_id == workspace_id,
                            Capability.key.in_([e.key for e in entries]),
                        )
                        .with_for_update()
                    )
                ).all()
            }
            for e in entries:
                cap = existing.get(e.key)
                if cap is None or cap.id in inserted_set:
                    continue
                data = e.model_dump(mode="json", exclude={"key", "evidence_date"})
                changed = False
                for field, value in data.items():
                    current = getattr(cap, field)
                    current_val = current.value if hasattr(current, "value") else current
                    if current_val != value:
                        setattr(cap, field, value)
                        changed = True
                if changed:
                    cap.evidence_date = e.evidence_date or now.date()
                    cap.revision += 1
                    if cap.status != CapabilityStatus.DRAFT:
                        transition(cap, CapabilityStatus.DRAFT)
                        cap.reviewed_by = None
                        cap.reviewed_at = None
                    updated_ids.append(cap.id)

        skipped = len(entries) - len(inserted_ids) - len(updated_ids)
        audit.record(
            session,
            workspace_id=workspace_id,
            action="capability_scrape.completed",
            entity_type="job",
            entity_id=job_id,
            details={
                "scraped": len(entries),
                "inserted": len(inserted_ids),
                "updated": len(updated_ids),
                "skipped": skipped,
            },
        )
        await session.commit()

    chunks = 0
    for cap_id in [*inserted_ids, *updated_ids]:
        chunks += (await index_capability(sm, job_id, workspace_id, cap_id)).chunks

    return {
        "scraped": len(entries),
        "inserted": len(inserted_ids),
        "updated": len(updated_ids),
        "skipped": skipped,
        "chunks": chunks,
    }


async def run_scrape(
    sm: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    base_url: str,
    *,
    update_existing: bool = False,
) -> dict[str, int]:
    try:
        sources = await fetch_catalog_sources(base_url)
    except BlockedURLError as exc:
        raise CatalogScrapeError(
            "scrape_target_not_allowed", "The website address is not allowed for scraping."
        ) from exc
    entries = parse_scraped_catalog(sources)
    if not entries:
        raise CatalogScrapeError(
            "scrape_empty", "No capability entries could be extracted from the website."
        )
    async with sm() as session:
        actor = await session.scalar(
            select(Job.created_by).where(Job.workspace_id == workspace_id, Job.id == job_id)
        )
    return await sync_scraped_capabilities(
        sm, job_id, workspace_id, actor, entries, update_existing=update_existing
    )
