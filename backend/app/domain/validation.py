"""Input normalisation shared by API schemas and the chat intake."""

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

from email_validator import EmailNotValidError, validate_email

MAX_URL_LENGTH = 2048
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# "name:" not followed by a port number, e.g. javascript:, mailto:, data:
_OTHER_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)


def clean_text(value: str, *, max_length: int, multiline: bool = False) -> str:
    value = unicodedata.normalize("NFC", value)
    if _CONTROL.search(value):
        raise ValueError("contains invalid control characters")
    if not multiline:
        value = " ".join(value.split())
    value = value.strip()
    if len(value) > max_length:
        raise ValueError(f"must be at most {max_length} characters")
    return value


def normalize_email(value: str) -> str:
    try:
        result = validate_email(value.strip(), check_deliverability=False)
    except EmailNotValidError as exc:
        raise ValueError("is not a valid email address") from exc
    return result.normalized.lower()


def normalize_website(value: str) -> str:
    """Syntax-level checks only. Network safety (DNS, private ranges) is enforced at crawl time."""
    raw = value.strip()
    if not raw:
        raise ValueError("is required")
    if "://" not in raw:
        if _OTHER_SCHEME.match(raw):
            raise ValueError("must use http or https")
        raw = "https://" + raw
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("must use http or https")
    if parts.username or parts.password:
        raise ValueError("must not contain credentials")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("has an invalid port") from exc
    if port not in (None, 80, 443):
        raise ValueError("must use the default port")
    host = (parts.hostname or "").rstrip(".")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("has an invalid hostname") from exc
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("must use a domain name, not an IP address")
    if "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("has an invalid hostname")
    url = urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, ""))
    if len(url) > MAX_URL_LENGTH:
        raise ValueError("is too long")
    return url
