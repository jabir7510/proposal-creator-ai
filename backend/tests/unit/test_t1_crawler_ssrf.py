"""SSRF defences of the crawler fetcher (track T1). No network: a fake resolver and an httpx
MockTransport stand in for DNS and the web."""

from collections.abc import Callable

import httpx
import pytest

from app.providers.crawler import (
    BlockedURLError,
    SafeFetcher,
    canonical,
    check_url,
    ip_allowed,
    registrable_domain,
)

PUBLIC = "93.184.216.34"


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        (PUBLIC, True),
        ("2606:4700::6810:84e5", True),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("192.168.1.1", False),
        ("127.0.0.1", False),
        ("0.0.0.0", False),  # noqa: S104
        ("169.254.169.254", False),  # cloud metadata
        ("100.64.0.1", False),  # CGNAT
        ("224.0.0.1", False),  # multicast
        ("240.0.0.1", False),  # reserved
        ("255.255.255.255", False),
        ("::1", False),
        ("::", False),
        ("fe80::1", False),
        ("fd00::1", False),  # unique local
        ("ff02::1", False),
        ("::ffff:10.0.0.1", False),  # IPv4-mapped private
        ("::ffff:127.0.0.1", False),
        ("64:ff9b::a00:1", False),  # NAT64 of 10.0.0.1
        ("2002:a00:1::", False),  # 6to4 of 10.0.0.1
        ("not-an-ip", False),
    ],
)
def test_ip_policy(address: str, allowed: bool) -> None:
    assert ip_allowed(address) is allowed


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("ftp://example.com/", "scheme_not_allowed"),
        ("gopher://example.com/", "scheme_not_allowed"),
        ("http://user:pw@example.com/", "credentials_in_url"),
        ("http://user@example.com/", "credentials_in_url"),
        ("http://example.com:8080/", "port_not_allowed"),
        ("https://example.com:80/", "port_not_allowed"),
        ("http://example.com:22/", "port_not_allowed"),
        ("http://127.0.0.1/", "private_address"),
        ("http://[::1]/", "private_address"),
        ("http://[::ffff:169.254.169.254]/", "private_address"),
        ("http://localhost/", "private_address"),
        ("http://printer.local/", "private_address"),
        ("http:///nohost", "invalid_url"),
        ("http://example.com:99999/", "invalid_url"),
    ],
)
def test_static_url_policy(url: str, code: str) -> None:
    with pytest.raises(BlockedURLError) as info:
        check_url(url)
    assert info.value.code == code


@pytest.mark.parametrize(
    ("url", "expected"),
    [("https://example.com/", "example.com"), ("http://example.com:80/a", "example.com")],
)
def test_static_policy_accepts_default_ports(url: str, expected: str) -> None:
    assert check_url(url).hostname == expected


@pytest.mark.parametrize(
    ("host", "site"),
    [
        ("www.example.com", "example.com"),
        ("a.b.example.co.uk", "example.co.uk"),
        ("example.com", "example.com"),
    ],
)
def test_registrable_domain(host: str, site: str) -> None:
    assert registrable_domain(host) == site


def test_canonical() -> None:
    assert canonical("HTTPS://WWW.Example.com:443?q=1#frag") == "https://www.example.com/?q=1"


class Web:
    """Fake DNS + web. `dns` maps host -> list of answers (consumed in order when a list of
    lists is given, to model DNS rebinding)."""

    def __init__(
        self, dns: dict[str, list[list[str]]], routes: dict[str, Callable[..., httpx.Response]]
    ):
        self.dns = dns
        self.routes = routes
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        answers = self.dns.get(host)
        if not answers:
            raise OSError("NXDOMAIN")
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.headers['host']}{request.url.path}"
        route = self.routes.get(key)
        return route(request) if route else httpx.Response(404)

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def fetcher(self, *, max_bytes: int = 100_000, retries: int = 2) -> SafeFetcher:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return SafeFetcher(
            client,
            site="example.com",
            user_agent="TestBot",
            max_bytes=max_bytes,
            max_retries=retries,
            per_host_concurrency=2,
            resolver=self.resolve,
            sleep=self.sleep,
        )


def html(body: str = "<p>hi</p>", status: int = 200) -> Callable[..., httpx.Response]:
    return lambda r: httpx.Response(status, html=body)


def redirect(location: str) -> Callable[..., httpx.Response]:
    return lambda r: httpx.Response(302, headers={"Location": location})


@pytest.mark.parametrize(
    "answers",
    [
        ["10.0.0.5"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["100.64.1.1"],
        ["::1"],
        ["fd12::1"],
        ["::ffff:10.0.0.1"],
        [PUBLIC, "10.0.0.1"],  # any private answer blocks the host
    ],
)
async def test_private_dns_answers_are_blocked_before_connecting(answers: list[str]) -> None:
    web = Web({"example.com": [answers]}, {"example.com/": html()})
    result = await web.fetcher().fetch("http://example.com/")
    assert result.blocked and result.error_code == "private_address"
    assert web.requests == []


async def test_connection_is_pinned_to_the_checked_ip() -> None:
    """DNS rebinding: the first answer is public, a later one private. The request must go to
    the IP that was checked, with the name only in the Host header and TLS SNI."""
    web = Web({"example.com": [[PUBLIC], ["127.0.0.1"]]}, {"example.com/": html()})
    result = await web.fetcher().fetch("https://example.com/")
    assert result.body is not None and not result.blocked
    (request,) = web.requests
    assert request.url.host == PUBLIC and request.headers["host"] == "example.com"
    assert request.extensions["sni_hostname"] == "example.com"


async def test_rebinding_on_redirect_is_rechecked() -> None:
    web = Web(
        {"example.com": [[PUBLIC], ["10.0.0.7"]]},
        {"example.com/": redirect("/next"), "example.com/next": html()},
    )
    result = await web.fetcher().fetch("http://example.com/")
    assert result.blocked and result.error_code == "private_address"
    assert len(web.requests) == 1


@pytest.mark.parametrize(
    ("location", "code"),
    [
        ("http://169.254.169.254/latest/meta-data/", "private_address"),
        ("http://[::ffff:127.0.0.1]/", "private_address"),
        ("http://internal.example.com/", "private_address"),
        ("http://example.com:8080/", "port_not_allowed"),
        ("http://user:pw@example.com/", "credentials_in_url"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("https://evil.test/", "off_site"),
    ],
)
async def test_redirect_targets_are_rechecked(location: str, code: str) -> None:
    web = Web(
        {
            "example.com": [[PUBLIC]],
            "internal.example.com": [["10.0.0.9"]],
            "evil.test": [[PUBLIC]],
        },
        {"example.com/": redirect(location)},
    )
    result = await web.fetcher().fetch("http://example.com/")
    assert result.blocked and result.error_code == code
    assert len(web.requests) == 1


async def test_redirect_loop_is_bounded() -> None:
    web = Web({"example.com": [[PUBLIC]]}, {"example.com/": redirect("/")})
    result = await web.fetcher().fetch("http://example.com/")
    assert result.error_code == "too_many_redirects" and len(web.requests) == 6


async def test_same_site_redirect_is_followed() -> None:
    web = Web(
        {"example.com": [[PUBLIC]], "www.example.com": [[PUBLIC]]},
        {"example.com/": redirect("https://www.example.com/home"), "www.example.com/home": html()},
    )
    result = await web.fetcher().fetch("http://example.com/")
    assert result.body is not None and result.final_url == "https://www.example.com/home"


async def test_non_html_and_oversized_are_skipped() -> None:
    web = Web(
        {"example.com": [[PUBLIC]]},
        {
            "example.com/file": lambda r: httpx.Response(
                200, content=b"%PDF", headers={"Content-Type": "application/pdf"}
            ),
            "example.com/big": html("<p>" + "x" * 5000 + "</p>"),
        },
    )
    fetcher = web.fetcher(max_bytes=1000)
    assert (await fetcher.fetch("http://example.com/file")).error_code == "not_html"
    big = await fetcher.fetch("http://example.com/big")
    assert big.error_code == "too_large" and big.body is None


async def test_transient_errors_retry_with_bounded_backoff() -> None:
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "120"})
        if calls["n"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, html="<p>ok</p>")

    web = Web({"example.com": [[PUBLIC]]}, {"example.com/": flaky})
    result = await web.fetcher(retries=2).fetch("http://example.com/")
    assert result.body is not None and calls["n"] == 3
    assert web.sleeps[0] == 10.0  # Retry-After capped
    assert 0.5 <= web.sleeps[1] <= 1.5


async def test_retries_are_bounded() -> None:
    web = Web({"example.com": [[PUBLIC]]}, {"example.com/": html(status=500)})
    result = await web.fetcher(retries=2).fetch("http://example.com/")
    assert result.status == 500 and result.error_code == "http_error" and len(web.requests) == 3


async def test_dns_failure_is_a_safe_error() -> None:
    web = Web({}, {})
    result = await web.fetcher().fetch("http://example.com/")
    assert result.blocked and result.error_code == "dns_failed"
