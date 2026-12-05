"""PDF text extraction with pymupdf. Headings are inferred from font size; every block carries
its page number and heading path. Pages without a text layer are reported for OCR: a scanned
PDF becomes `ocr_required` and is never indexed as empty."""

import statistics

import pymupdf

from app.domain.contracts import Block, BlockKind, ExtractedDocument, ExtractionStatus, Location
from app.domain.contracts import SourceType as ST
from app.ingestion.parsers.base import Builder, Caps, SourceMeta
from app.ingestion.text import clean

PARSER_VERSION = "pdf-1"
MIN_PAGE_CHARS = 20  # below this a page counts as having no usable text layer
HEADING_RATIO = 1.2


def parse(data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    builder = Builder()
    raw: list[tuple[int, str, float]] = []  # (page, text, font size)
    low_pages: list[int] = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
        page_count = min(doc.page_count, caps.max_pdf_pages)
        title = (doc.metadata or {}).get("title") or None
        for index in range(page_count):
            page = doc[index]
            chars = 0
            for block in page.get_text("dict", sort=True)["blocks"]:
                if block.get("type") != 0:
                    continue
                spans = [s for line in block["lines"] for s in line["spans"]]
                text = clean(" ".join(s["text"] for s in spans))
                if not text:
                    continue
                size = max((float(s["size"]) for s in spans), default=0.0)
                raw.append((index + 1, text, size))
                chars += len(text)
            if chars < MIN_PAGE_CHARS:
                low_pages.append(index + 1)
    sizes = [size for _, text, size in raw for _ in range(min(len(text), 500))]
    body = statistics.median(sizes) if sizes else 0.0
    stack: list[tuple[float, str]] = []
    for page_no, text, size in raw:
        is_heading = body > 0 and size >= body * HEADING_RATIO and len(text) <= 200
        if is_heading:
            while stack and stack[-1][0] <= size:
                stack.pop()
            stack.append((size, text))
        builder.add(
            Block(
                kind=BlockKind.HEADING if is_heading else BlockKind.PARAGRAPH,
                text=text,
                location=Location(page=page_no, heading_path=tuple(t for _, t in stack)),
            )
        )
    coverage = (page_count - len(low_pages)) / page_count if page_count else 0.0
    if low_pages:
        shown = ",".join(str(p) for p in low_pages[:20])
        builder.warn(f"ocr_required_pages:{shown}{'...' if len(low_pages) > 20 else ''}")
    status = ExtractionStatus.OCR_REQUIRED if coverage == 0 else None
    return builder.document(
        meta,
        source_type=ST.PDF,
        parser_version=PARSER_VERSION,
        coverage=coverage,
        title=title,
        status=status,
    )
