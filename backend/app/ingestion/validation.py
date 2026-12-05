"""Upload validation: the file's real signature must match its extension, and Office/PDF
containers must be safe to open. Pure CPU work; call it from a worker thread.

Defences: extension allowlist, magic bytes, macro-enabled and encrypted OOXML/PDF, zip bombs
(entry count, total expansion, compression ratio), unsafe archive paths and oversized files.
Python's zipfile stops reading an entry at its declared size and checks the CRC, so a lying
central directory fails as a corrupt file instead of expanding without bound.
"""

import io
import zipfile
from dataclasses import dataclass

import pymupdf

from app.ingestion.errors import FileRejectedError, RejectReason
from app.ingestion.formats import FORMATS, OOXML
from app.ingestion.text import decode_text

CFB_MAGIC = (
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # OLE compound file (legacy Office, encrypted OOXML)
)
ZIP_MAGIC = b"PK\x03\x04"
BINARY_MAGICS = (b"%PDF-", ZIP_MAGIC, b"MZ", b"\x7fELF", CFB_MAGIC, b"\xca\xfe\xba\xbe")
MAIN_PART = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
_ENCRYPTION_INFO = "EncryptionInfo".encode("utf-16-le")
_SMALL_ENTRY = 1024 * 1024  # ratios of tiny entries are noise (XML compresses very well)


@dataclass(frozen=True)
class Limits:
    max_bytes: int
    max_entries: int
    max_uncompressed: int
    max_ratio: int
    max_pdf_pages: int


def validate(data: bytes, extension: str, limits: Limits) -> None:
    """Raises FileRejectedError with a safe reason, or returns when the file may be parsed."""
    if extension not in FORMATS:
        raise FileRejectedError(RejectReason.UNSUPPORTED_TYPE)
    if not data:
        raise FileRejectedError(RejectReason.EMPTY_FILE)
    if len(data) > limits.max_bytes:
        raise FileRejectedError(RejectReason.FILE_TOO_LARGE)
    if extension == "pdf":
        _check_pdf(data, limits)
    elif extension in OOXML:
        _check_ooxml(data, extension, limits)
    else:
        _check_text(data)


def _check_pdf(data: bytes, limits: Limits) -> None:
    if not data.startswith(b"%PDF-"):
        raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            if doc.needs_pass or doc.is_encrypted or (doc.metadata or {}).get("encryption"):
                raise FileRejectedError(RejectReason.ENCRYPTED_FILE)
            if doc.page_count == 0:
                raise FileRejectedError(RejectReason.CORRUPT_FILE)
            if doc.page_count > limits.max_pdf_pages:
                raise FileRejectedError(RejectReason.TOO_MANY_PAGES)
    except FileRejectedError:
        raise
    except Exception as exc:  # pymupdf raises several types for damaged files
        raise FileRejectedError(RejectReason.CORRUPT_FILE) from exc


def _unsafe_name(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        return True
    parts = name.split("/")
    return ".." in parts or ":" in parts[0]


def _check_ooxml(data: bytes, extension: str, limits: Limits) -> None:
    if data.startswith(CFB_MAGIC):
        # Encrypted OOXML is wrapped in an OLE container; anything else is a legacy binary file.
        if _ENCRYPTION_INFO in data:
            raise FileRejectedError(RejectReason.ENCRYPTED_FILE)
        raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)
    if not data.startswith(ZIP_MAGIC):
        raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError) as exc:
        raise FileRejectedError(RejectReason.CORRUPT_FILE) from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > limits.max_entries:
            raise FileRejectedError(RejectReason.ARCHIVE_TOO_LARGE)
        total = 0
        names = set()
        for info in entries:
            if _unsafe_name(info.filename):
                raise FileRejectedError(RejectReason.ARCHIVE_UNSAFE_PATH)
            if info.flag_bits & 0x1:
                raise FileRejectedError(RejectReason.ENCRYPTED_FILE)
            total += info.file_size
            if info.file_size > _SMALL_ENTRY and (
                info.file_size / max(info.compress_size, 1) > limits.max_ratio
            ):
                raise FileRejectedError(RejectReason.ARCHIVE_TOO_LARGE)
            names.add(info.filename.lower())
        if total > limits.max_uncompressed or (
            total > _SMALL_ENTRY and total / len(data) > limits.max_ratio
        ):
            raise FileRejectedError(RejectReason.ARCHIVE_TOO_LARGE)
        if any(n.endswith("vbaproject.bin") or n.endswith("vbadata.xml") for n in names):
            raise FileRejectedError(RejectReason.MACRO_ENABLED)
        if "[content_types].xml" not in names or MAIN_PART[extension] not in names:
            raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)
        try:
            content_types = archive.read("[Content_Types].xml")[:1_000_000]
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise FileRejectedError(RejectReason.CORRUPT_FILE) from exc
        if b"macroenabled" in content_types.lower():
            raise FileRejectedError(RejectReason.MACRO_ENABLED)


def _check_text(data: bytes) -> None:
    if data.startswith(BINARY_MAGICS):
        raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)
    text, _ = decode_text(data)
    sample = text[:65536]
    controls = sum(1 for ch in sample if ord(ch) < 32 and ch not in "\r\n\t\f")
    if sample and controls / len(sample) > 0.01:
        raise FileRejectedError(RejectReason.SIGNATURE_MISMATCH)
