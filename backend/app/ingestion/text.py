"""Text helpers shared by the parsers: decoding untrusted bytes and normalising extracted text."""

import re
import unicodedata

from app.ingestion.errors import FileRejectedError, RejectReason

MAX_BLOCK_CHARS = 20_000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile("[ \t\u00a0]+")


def clean(text: object, *, multiline: bool = False, limit: int = MAX_BLOCK_CHARS) -> str:
    """NFC, no control characters, collapsed whitespace, bounded length."""
    if text is None:
        return ""
    value = unicodedata.normalize("NFC", str(text))
    value = _CONTROL.sub(" ", value)
    if multiline:
        lines = (_SPACES.sub(" ", line).strip() for line in value.splitlines())
        value = "\n".join(line for line in lines if line)
    else:
        value = " ".join(value.split())
    return value[:limit]


def decode_text(data: bytes) -> tuple[str, str]:
    """Decodes a text upload. Returns (text, encoding). BOMs win; then strict UTF-8; then
    Windows-1252 as a last resort (it is what spreadsheet tools usually export)."""
    for bom, encoding in (
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ):
        if data.startswith(bom):
            try:
                return data.decode(encoding), encoding
            except UnicodeDecodeError as exc:
                raise FileRejectedError(RejectReason.UNSUPPORTED_ENCODING) from exc
    if b"\x00" in data:
        raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)  # binary, not text
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252"), "cp1252"
    except UnicodeDecodeError as exc:
        raise FileRejectedError(RejectReason.UNSUPPORTED_ENCODING) from exc


def column_letter(index: int) -> str:
    """1-based column index to spreadsheet letters (1 -> A, 27 -> AA)."""
    letters = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters
