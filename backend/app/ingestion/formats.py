"""Allowed upload formats. The server picks the content type from the extension; the client's
claimed MIME type is never trusted."""

from app.domain.contracts import SourceType

FORMATS: dict[str, tuple[str, SourceType]] = {
    "pdf": ("application/pdf", SourceType.PDF),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        SourceType.DOCX,
    ),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", SourceType.XLSX),
    "pptx": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        SourceType.PPTX,
    ),
    "csv": ("text/csv", SourceType.CSV),
    "txt": ("text/plain", SourceType.TEXT),
}
OOXML = frozenset({"docx", "xlsx", "pptx"})


def extension_of(filename: str) -> str | None:
    """Lower-case extension if allowed, else None. Only the last suffix counts."""
    name = filename.strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." not in name:
        return None
    ext = name.rsplit(".", 1)[-1].lower()
    return ext if ext in FORMATS else None
