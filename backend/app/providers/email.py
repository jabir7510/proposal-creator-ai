"""SMTP email adapter. smtplib is synchronous, so every call runs in a worker thread with a timeout.

Sending is split into `connect()` and `send()` so the caller can persist `sending` only after a
connection exists: a failure to connect is provably "not sent" and may be retried, while a failure
after the message was handed over has an unknown outcome and must go to human review.

Works with any STARTTLS/SSL server (Mailtrap sandbox for testing, Gmail with an app password for
real delivery). Nothing here logs credentials, message bodies or full recipient addresses.
"""

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from functools import lru_cache
from typing import Protocol

from app.core.config import Settings, get_settings

FORBIDDEN_HEADER_CHARS = frozenset("\r\n\x00\x85\u2028\u2029")


class EmailRejectedError(Exception):
    """The server definitely did not accept the message (SMTP 4xx/5xx reply)."""

    def __init__(self, code: str, smtp_code: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.smtp_code = smtp_code


class EmailUnavailableError(Exception):
    """Could not open a session; nothing was handed to the server, so a retry is safe."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class EmailOutcomeUnknownError(Exception):
    """The connection failed after the message may have been handed over."""


@dataclass(frozen=True)
class OutgoingEmail:
    message_id: str
    recipient: str
    subject: str
    body: str
    attachment_name: str = ""
    attachment: bytes | None = None


def mask_email(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def build_message(settings: Settings, email: OutgoingEmail) -> EmailMessage:
    for value in (email.recipient, email.subject, email.message_id):
        if any(c in FORBIDDEN_HEADER_CHARS for c in value):
            raise EmailRejectedError("header_injection")
    message = EmailMessage()
    message["From"] = formataddr((settings.email_from_name, settings.email_from_address))
    message["To"] = email.recipient
    message["Subject"] = email.subject
    message["Message-ID"] = email.message_id
    message["Date"] = formatdate(usegmt=True)
    message.set_content(email.body)
    if email.attachment is not None:
        message.add_attachment(
            email.attachment, maintype="application", subtype="pdf", filename=email.attachment_name
        )
    return message


def message_id_for(settings: Settings, delivery_id: object) -> str:
    """Deterministic, so a resend of the same delivery could be recognised by the receiver."""
    domain = settings.email_from_address.rpartition("@")[2] or "localhost"
    return f"<proposal-delivery-{delivery_id}@{domain}>"


class EmailConnection(Protocol):
    async def send(self, email: OutgoingEmail) -> str: ...

    async def close(self) -> None: ...


class EmailProvider(Protocol):
    async def connect(self) -> EmailConnection: ...


class SmtpConnection:
    def __init__(self, settings: Settings, client: smtplib.SMTP) -> None:
        self._settings = settings
        self._client = client

    async def send(self, email: OutgoingEmail) -> str:
        message = build_message(self._settings, email)

        def run() -> None:
            refused = self._client.send_message(message)
            if refused:  # only some recipients refused; we send to exactly one
                raise EmailRejectedError("smtp_recipient_refused")

        try:
            await asyncio.to_thread(run)
        except EmailRejectedError:
            raise
        except smtplib.SMTPRecipientsRefused as exc:
            raise EmailRejectedError("smtp_recipient_refused") from exc
        except smtplib.SMTPResponseException as exc:  # sender refused, data refused, 4xx/5xx
            raise EmailRejectedError(_reply_code(exc.smtp_code), exc.smtp_code) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailOutcomeUnknownError(type(exc).__name__) from exc
        return email.message_id

    async def close(self) -> None:
        def run() -> None:
            try:
                self._client.quit()
            except (smtplib.SMTPException, OSError):
                self._client.close()

        await asyncio.to_thread(run)


def _reply_code(smtp_code: int) -> str:
    return "smtp_rejected_temporary" if 400 <= smtp_code < 500 else "smtp_rejected"


class SmtpEmailProvider:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def connect(self) -> EmailConnection:
        s = self._settings

        def run() -> smtplib.SMTP:
            timeout = s.smtp_timeout_seconds
            client: smtplib.SMTP
            if s.smtp_use_tls and s.smtp_port == 465:
                client = smtplib.SMTP_SSL(
                    s.smtp_host, s.smtp_port, timeout=timeout, context=ssl.create_default_context()
                )
            else:
                client = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=timeout)
            try:
                client.ehlo()
                if s.smtp_use_tls and s.smtp_port != 465:
                    client.starttls(context=ssl.create_default_context())
                    client.ehlo()
                if s.smtp_username:
                    client.login(s.smtp_username, s.smtp_password.get_secret_value())
            except BaseException:
                client.close()
                raise
            return client

        try:
            client = await asyncio.to_thread(run)
        except smtplib.SMTPAuthenticationError as exc:
            raise EmailRejectedError("smtp_auth_failed", exc.smtp_code) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailUnavailableError("smtp_unavailable") from exc
        return SmtpConnection(s, client)


@lru_cache
def get_email_provider() -> EmailProvider:
    return SmtpEmailProvider(get_settings())
