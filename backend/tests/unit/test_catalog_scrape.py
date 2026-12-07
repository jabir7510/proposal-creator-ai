from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from app.providers.crawler import SafeFetcher
from app.schemas.knowledge import CapabilityScrapeRequest
from app.services.catalog_scrape import (
    ScrapedSources,
    fetch_catalog_sources,
    parse_scraped_catalog,
)


def test_scrape_request_allows_official_domain_only() -> None:
    default = CapabilityScrapeRequest()
    assert str(default.base_url) == "https://ainsurtek.com/"
    assert default.update_existing is False

    www = CapabilityScrapeRequest(
        base_url="https://www.ainsurtek.com/services/", update_existing=True
    )
    assert str(www.base_url) == "https://www.ainsurtek.com/services/"
    assert www.update_existing is True

    for bad in ("http://ainsurtek.com/", "https://example.com/", "https://127.0.0.1/"):
        with pytest.raises(ValidationError):
            CapabilityScrapeRequest(base_url=bad)


def test_parse_scraped_catalog_extracts_company_alif_mehr_services_and_products() -> None:
    sources = ScrapedSources(
        base_url="https://ainsurtek.com/",
        wp_pages=[
            {
                "slug": "ai-connect",
                "title": {"rendered": "Ai Connect"},
                "link": "https://ainsurtek.com/ai-connect/",
                "content": {
                    "rendered": "<p>AI Connect serves as a whistleblowing portal for employees.</p>"
                },
            },
            {
                "slug": "ozco",
                "title": {"rendered": "OZCO"},
                "link": "https://ainsurtek.com/ozco/",
                "content": {
                    "rendered": (
                        "<p>OZCO is a CBUAE-approved Open Finance API hub with Heimdall.</p>"
                    )
                },
            },
            {
                "slug": "new-bot",
                "title": {"rendered": "New Bot"},
                "link": "https://ainsurtek.com/new-bot/",
                "content": {"rendered": "<p>A brand new product added on the website.</p>"},
            },
        ],
        html_pages={
            "home": (
                "<html><body><p>Serving General insurance, Takaful, Life insurance, "
                "Medical insurance, and Insurance broking.</p>"
                "<section><h2>Meet Alif &amp; Mehr</h2><p>Our Interactive AI Assistant</p>"
                '<img src="/wp-content/themes/ainsurtech/img/ai-features.png" alt="AI Features">'
                "</section></body></html>"
            ),
            "about": (
                "<html><body>"
                "<div><h3>About Us</h3>"
                "<p>AInsurtech is an AJMS Group entity in Dubai, UAE.</p></div>"
                "<div><h3>Our Mission</h3><p>Create world class insurtech products.</p></div>"
                "</body></html>"
            ),
            "services": (
                "<html><body>"
                "<div><h3>IFRS 17 Implementations</h3><p>Milestone-driven ADPT rollout.</p></div>"
                "<div><h3>Integration</h3>"
                "<p>Excel upload, API ETL staging, Direct Core DB.</p></div>"
                "<div><h3>Custom Development</h3>"
                "<p>Bespoke modules integrated with core systems.</p></div>"
                "<div><h2>AML product rollout</h2><p>DIGI-KYC, DIGI-COMPLY, and DIGI-Q.</p></div>"
                "<div><h3>BPS</h3><p>Managed insurance back-office operations.</p></div>"
                "</body></html>"
            ),
            "technology": (
                "<html><body><p>iCOR, compliance, payment solutions, ERP, business intelligence, "
                "IFRS 9 and 17, digitalisation, mobility, and AI products.</p></body></html>"
            ),
        },
    )

    entries = {e.key: e for e in parse_scraped_catalog(sources, evidence_date=date(2026, 12, 7))}

    assert "company-ainsurtech-overview" in entries
    assert "AJMS Group" in entries["company-ainsurtech-overview"].summary

    assert "alif-and-mehr" in entries
    assert "Advanced NLP" in entries["alif-and-mehr"].summary
    assert entries["alif-and-mehr"].source_urls == ["https://ainsurtek.com/"]

    assert "service-ifrs17-implementation" in entries
    assert "ADPT rollout" in entries["service-ifrs17-implementation"].summary
    assert "service-custom-development" in entries
    assert "service-aml-rollout" in entries
    assert "service-business-process" in entries

    assert "whistleblowing portal" in entries["ai-connect"].summary
    assert "new-bot" in entries
    assert "tech-ai" in entries
    assert "segment-general-insurance" in entries


async def test_fetch_catalog_sources_uses_safe_fetcher() -> None:
    wp_payload = (
        b'[{"slug":"ozco","title":{"rendered":"OZCO"},'
        b'"link":"https://ainsurtek.com/ozco/","content":{"rendered":"<p>Open Finance</p>"}}]'
    )
    responses = {
        "/wp-json/wp/v2/pages?per_page=100": (200, "application/json", wp_payload),
        "/": (200, "text/html", b"<html><body>Meet Alif &amp; Mehr</body></html>"),
        "/about-us/": (
            200,
            "text/html",
            b"<html><body><h3>About Us</h3><p>AJMS</p></body></html>",
        ),
        "/services/": (
            200,
            "text/html",
            b"<html><body><h3>Custom Development</h3><p>Bespoke</p></body></html>",
        ),
        "/technology/": (200, "text/html", b"<html><body><p>AI and mobility</p></body></html>"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode("ascii")
        status, ctype, body = responses.get(path, (404, "text/plain", b"not found"))
        return httpx.Response(status, headers={"content-type": ctype}, content=body)

    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = SafeFetcher(
            client,
            site="ainsurtek.com",
            user_agent="TestBot/1.0",
            max_bytes=1024 * 1024,
            max_retries=0,
            per_host_concurrency=2,
            resolver=public_resolver,
        )
        sources = await fetch_catalog_sources("https://ainsurtek.com/", fetcher=fetcher)

    assert len(sources.wp_pages) == 1
    assert set(sources.html_pages) == {"home", "about", "services", "technology"}
