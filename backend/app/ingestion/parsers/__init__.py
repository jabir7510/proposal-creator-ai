"""Format parsers. Each produces an `ExtractedDocument` with full provenance and a versioned
parser ID. They are CPU-bound: run them in a worker thread inside a Celery worker, never in the
API process."""

from collections.abc import Callable

import structlog

from app.domain.contracts import ExtractedDocument
from app.ingestion.errors import FileRejectedError, RejectReason
from app.ingestion.parsers import csv_text, docx, pdf, pptx, xlsx
from app.ingestion.parsers.base import Caps, SourceMeta

Parser = Callable[[bytes, SourceMeta, Caps], ExtractedDocument]
PARSERS: dict[str, Parser] = {
    "pdf": pdf.parse,
    "docx": docx.parse,
    "xlsx": xlsx.parse,
    "pptx": pptx.parse,
    "csv": csv_text.parse_csv,
    "txt": csv_text.parse_txt,
}

__all__ = ["PARSERS", "Caps", "SourceMeta", "parse_file"]
log = structlog.get_logger("ingestion")


def parse_file(extension: str, data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    """Runs the parser for an already validated file. A parser crash on a file that passed
    validation means the file is damaged: it is reported as corrupt, never retried."""
    parser = PARSERS.get(extension)
    if parser is None:
        raise FileRejectedError(RejectReason.UNSUPPORTED_TYPE)
    try:
        return parser(data, meta, caps)
    except FileRejectedError:
        raise
    except (MemoryError, RecursionError):
        raise
    except Exception as exc:
        # Type only: the message may quote file content.
        log.warning("parser_failed", extension=extension, error=type(exc).__name__)
        raise FileRejectedError(RejectReason.CORRUPT_FILE) from exc
