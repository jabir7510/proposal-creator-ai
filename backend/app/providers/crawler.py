"""SSRF-safe HTTP fetcher for the website crawler.

Every hop (the first request and each redirect) is re-checked: http/https only, default port
only, no credentials, host inside the allowed site, and every DNS answer must be a public
unicast address. The connection goes to the pinned, checked IP (Host header and TLS SNI carry
the name), so a second DNS answer cannot rebind the request to an internal address.
"""

import asyncio
import contextlib
import ipaddress
import random
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

import httpx
import structlog

log = structlog.get_logger("crawler")

Resolver = Callable[[str, int], Awaitable[list[str]]]
DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_REDIRECTS = 5
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 10.0
HTML_TYPES = ("text/html", "application/xhtml+xml")
# Not covered by `is_global` on every Python version, or embed an IPv4 address.
_EXTRA_BLOCKED = (
    ipaddress.ip_network("100.64.0.0/10"),  # carrier-grade NAT
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("fc00::/7"),  # unique local
    ipaddress.ip_network("fec0::/10"),  # site local (deprecated)
)


class BlockedURLError(Exception):
    """The URL violates the crawl policy. `code` is safe to store and show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def ip_allowed(address: str) -> bool:
    """True only for public unicast addresses (IPv4-mapped IPv6 is judged by its IPv4)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip_allowed(str(ip.ipv4_mapped))
        if ip.teredo is not None:
            return False
    if any(ip in net for net in _EXTRA_BLOCKED if net.version == ip.version):
        return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def check_url(url: str) -> SplitResult:
    """Static policy (no DNS): scheme, credentials, port, hostname. Returns the parsed URL."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise BlockedURLError("invalid_url") from exc
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise BlockedURLError("scheme_not_allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise BlockedURLError("credentials_in_url")
    if port is not None and port != DEFAULT_PORTS[scheme]:
        raise BlockedURLError("port_not_allowed")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise BlockedURLError("invalid_url")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not ip_allowed(host):
        raise BlockedURLError("private_address")
    if literal is None and (host == "localhost" or host.endswith((".localhost", ".local"))):
        raise BlockedURLError("private_address")
    return parts


def canonical(url: str) -> str:
    """Lower-case scheme and host, no default port, no fragment, `/` for an empty path."""
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if ":" in host:
        host = f"[{host}]"
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, ""))


_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "ac", "gov", "edu", "ltd", "plc", "or", "ne"})


def registrable_domain(host: str) -> str:
    """Approximate registrable domain (no public-suffix download): `www.a.example.co.uk` ->
    `example.co.uk`, `shop.example.com` -> `example.com`. IP literals are returned as-is."""
    host = host.rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def same_site(host: str, site: str) -> bool:
    host = host.rstrip(".").lower()
    return host == site or host.endswith("." + site)


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


@dataclass
class FetchResult:
    url: str
    final_url: str | None = None
    status: int | None = None
    content_type: str | None = None
    body: bytes | None = None
    error_code: str | None = None  # set when no usable body
    blocked: bool = False


class SafeFetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        site: str,
        user_agent: str,
        max_bytes: int,
        max_retries: int,
        per_host_concurrency: int,
        resolver: Resolver = system_resolver,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.client = client
        self.site = site
        self.user_agent = user_agent
        self.max_bytes = max_bytes
        self.max_retries = max_retries
        self.per_host = per_host_concurrency
        self.resolver = resolver
        self.sleep = sleep
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    async def _pin(self, parts: SplitResult) -> tuple[str, str]:
        """Resolves and checks the host. Returns (url with the pinned IP, host header)."""
        host = (parts.hostname or "").rstrip(".").lower()
        if not same_site(host, self.site):
            raise BlockedURLError("off_site")
        port = parts.port or DEFAULT_PORTS[parts.scheme.lower()]
        try:
            addresses = await self.resolver(host, port)
        except (OSError, UnicodeError) as exc:
            raise BlockedURLError("dns_failed") from exc
        if not addresses:
            raise BlockedURLError("dns_failed")
        if not all(ip_allowed(a) for a in addresses):
            raise BlockedURLError("private_address")
        ip = addresses[0]
        netloc = f"[{ip}]" if ":" in ip else ip
        pinned = urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))
        return pinned, host

    async def fetch(self, url: str, *, html_only: bool = True) -> FetchResult:
        result = FetchResult(url=url)
        current = url
        try:
            for _ in range(MAX_REDIRECTS + 1):
                parts = check_url(current)
                pinned, host = await self._pin(parts)
                semaphore = self._semaphores.setdefault(host, asyncio.Semaphore(self.per_host))
                async with semaphore:
                    outcome = await self._get(pinned, host, html_only)
                status, headers, body, error = outcome
                result.status, result.final_url = status, canonical(current)
                if status is not None and 300 <= status < 400 and headers.get("location"):
                    current = urljoin(current, headers["location"].strip())
                    continue
                result.content_type = (headers.get("content-type") or "").split(";")[0].strip()
                result.body, result.error_code = body, error
                return result
            result.error_code = "too_many_redirects"
        except BlockedURLError as exc:
            result.error_code, result.blocked = exc.code, True
        return result

    async def _get(
        self, pinned: str, host: str, html_only: bool
    ) -> tuple[int | None, dict[str, str], bytes | None, str | None]:
        headers = {
            "Host": host,
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml;q=0.9,text/plain;q=0.5",
        }
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                async with self.client.stream(
                    "GET", pinned, headers=headers, extensions={"sni_hostname": host}
                ) as response:
                    lowered = {k.lower(): v for k, v in response.headers.items()}
                    if response.status_code in RETRY_STATUSES and not last:
                        await self.sleep(self._delay(attempt, lowered.get("retry-after")))
                        continue
                    if 300 <= response.status_code < 400 or response.status_code >= 400:
                        code = None if response.status_code < 400 else "http_error"
                        return response.status_code, lowered, None, code
                    ctype = (lowered.get("content-type") or "").split(";")[0].strip().lower()
                    if html_only and ctype not in HTML_TYPES:
                        return response.status_code, lowered, None, "not_html"
                    declared = lowered.get("content-length", "")
                    if declared.isdigit() and int(declared) > self.max_bytes:
                        return response.status_code, lowered, None, "too_large"
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > self.max_bytes:
                            return response.status_code, lowered, None, "too_large"
                        chunks.append(chunk)
                    return response.status_code, lowered, b"".join(chunks), None
            except httpx.TimeoutException:
                if last:
                    return None, {}, None, "timeout"
            except httpx.TransportError as exc:
                log.info("crawl_transport_error", error=type(exc).__name__)
                if last:
                    return None, {}, None, "network_error"
            await self.sleep(self._delay(attempt, None))
        return None, {}, None, "network_error"

    @staticmethod
    def _delay(attempt: int, retry_after: str | None) -> float:
        if retry_after and retry_after.strip().isdigit():
            return min(MAX_RETRY_AFTER, float(retry_after.strip()))
        return float(min(MAX_RETRY_AFTER, 0.5 * 2**attempt) + random.uniform(0, 0.5))  # noqa: S311


async def fetch_rendered_html(
    url: str,
    *,
    site: str,
    user_agent: str,
    resolver: Resolver = system_resolver,
    timeout_ms: int = 20000,
) -> tuple[str, str, bytes | None] | None:
    """Headless Chromium fallback for JS-rendered SPAs and Print-to-PDF.

    Enforces SSRF IP checks on every hop and skips mocked test resolvers.
    """
    if resolver is not system_resolver:
        return None
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.info("crawl_browser_unavailable")
        return None
    try:
        parts = check_url(url)
        host = (parts.hostname or "").rstrip(".").lower()
        if not same_site(host, site):
            return None
        port = parts.port or DEFAULT_PORTS[parts.scheme.lower()]
        ips = await resolver(host, port)
        if not ips or not all(ip_allowed(ip) for ip in ips):
            return None
    except (BlockedURLError, OSError):
        return None

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            try:
                context = await browser.new_context(user_agent=user_agent)
                page = await context.new_page()

                async def _route(route: object) -> None:
                    req = getattr(route, "request", None)
                    if req is None:
                        await route.continue_()  # type: ignore[attr-defined]
                        return
                    if req.resource_type in ("image", "media", "font"):
                        await route.abort()  # type: ignore[attr-defined]
                        return
                    req_url = req.url
                    if req_url.startswith(("data:", "blob:", "about:")):
                        await route.continue_()  # type: ignore[attr-defined]
                        return
                    try:
                        rp = check_url(req_url)
                        rh = (rp.hostname or "").rstrip(".").lower()
                        rport = rp.port or DEFAULT_PORTS[rp.scheme.lower()]
                        rips = await resolver(rh, rport)
                        if not rips or not all(ip_allowed(ip) for ip in rips):
                            await route.abort()  # type: ignore[attr-defined]
                            return
                    except (BlockedURLError, OSError):
                        await route.abort()  # type: ignore[attr-defined]
                        return
                    await route.continue_()  # type: ignore[attr-defined]

                await page.route("**/*", _route)
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                with contextlib.suppress(Exception):
                    await page.wait_for_load_state("networkidle", timeout=5000)
                await page.wait_for_timeout(500)
                final_parts = check_url(page.url)
                final_host = (final_parts.hostname or "").rstrip(".").lower()
                if not same_site(final_host, site):
                    return None
                html = await page.content()
                pdf_bytes: bytes | None = None
                with contextlib.suppress(Exception):
                    pdf_bytes = await page.pdf(format="A4", print_background=True)
                return page.url, html, pdf_bytes
            finally:
                await browser.close()
    except Exception as exc:
        log.warning("crawl_browser_failed", url=url, error=type(exc).__name__)
        return None
