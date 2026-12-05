"""CSV and plain-text extraction. Encoding is detected (BOM, UTF-8, then Windows-1252) and the
CSV delimiter is sniffed; rows become header-repeating TABLE blocks with row ranges."""

import csv
import io
import re
from collections.abc import Iterator

from app.domain.contracts import Block, BlockKind, ExtractedDocument, Location
from app.domain.contracts import SourceType as ST
from app.ingestion.parsers.base import Builder, Caps, SourceMeta, table_blocks
from app.ingestion.text import clean, decode_text

CSV_PARSER_VERSION = "csv-1"
TXT_PARSER_VERSION = "txt-1"
DELIMITERS = ",;\t|"
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_FIELD_LIMIT = 100_000


def _dialect(sample: str) -> type[csv.Dialect] | csv.Dialect:
    try:
        return csv.Sniffer().sniff(sample, delimiters=DELIMITERS)
    except csv.Error:
        return csv.excel


def parse_csv(data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    text, encoding = decode_text(data)
    builder = Builder()
    if encoding == "cp1252":
        builder.warn("encoding_fallback:cp1252")
    dialect = _dialect(text[:16384])
    csv.field_size_limit(_FIELD_LIMIT)
    reader = csv.reader(io.StringIO(text, newline=""), dialect)

    def rows() -> Iterator[tuple[int, list[str], bool]]:
        try:
            for number, values in enumerate(reader, start=1):
                yield number, values, False
        except csv.Error:
            builder.warn("csv_parse_error")
            builder.truncated = True

    kept = table_blocks(
        builder, rows(), sheet=None, max_rows=caps.max_rows_per_table, cell_budget=[caps.max_cells]
    )
    return builder.document(
        meta,
        source_type=ST.CSV,
        parser_version=CSV_PARSER_VERSION,
        coverage=1.0 if kept else 0.0,
    )


def parse_txt(data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    text, encoding = decode_text(data)
    builder = Builder()
    if encoding == "cp1252":
        builder.warn("encoding_fallback:cp1252")
    path: list[tuple[int, str]] = []
    paragraph_index = 0
    for chunk in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = [line for line in chunk.split("\n") if line.strip()]
        if not lines:
            continue
        paragraph_index += 1
        heading = _MD_HEADING.match(lines[0].strip())
        if heading:
            level, title = len(heading.group(1)), clean(heading.group(2))
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, title))
            builder.add(
                Block(
                    kind=BlockKind.HEADING,
                    text=title,
                    location=Location(
                        paragraph_index=paragraph_index, heading_path=tuple(t for _, t in path)
                    ),
                )
            )
            lines = lines[1:]
            if not lines:
                continue
        body = clean("\n".join(lines), multiline=True)
        if body:
            kind = BlockKind.LIST_ITEM if re.match(r"^\s*([-*•]|\d+[.)])\s", lines[0]) else None
            builder.add(
                Block(
                    kind=kind or BlockKind.PARAGRAPH,
                    text=body,
                    location=Location(
                        paragraph_index=paragraph_index, heading_path=tuple(t for _, t in path)
                    ),
                )
            )
    return builder.document(
        meta,
        source_type=ST.TEXT,
        parser_version=TXT_PARSER_VERSION,
        coverage=1.0 if builder.blocks else 0.0,
    )
