"""DOCX extraction with python-docx: headings (with heading path), paragraphs, list items and
tables in document order. python-docx parses XML with entity resolution disabled."""

import io

import docx
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.domain.contracts import Block, BlockKind, ExtractedDocument, Location
from app.domain.contracts import SourceType as ST
from app.ingestion.parsers.base import Builder, Caps, SourceMeta
from app.ingestion.text import clean

PARSER_VERSION = "docx-1"


def _heading_level(style_name: str) -> int | None:
    if style_name == "Title":
        return 0
    if style_name.startswith("Heading"):
        tail = style_name.removeprefix("Heading").strip()
        return int(tail) if tail.isdigit() else 1
    return None


def parse(data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    document = docx.Document(io.BytesIO(data))
    builder = Builder()
    path: list[tuple[int, str]] = []
    paragraph_index = table_index = 0
    cells_left = caps.max_cells
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph = Paragraph(child, document)
            text = clean(paragraph.text)
            paragraph_index += 1
            if not text:
                continue
            style = paragraph.style.name if paragraph.style is not None else ""
            level = _heading_level(style or "")
            if level is not None:
                while path and path[-1][0] >= level:
                    path.pop()
                path.append((level, text))
                kind = BlockKind.HEADING
            elif (
                "List" in (style or "") or child.find(f"{qn('w:pPr')}/{qn('w:numPr')}") is not None
            ):
                kind = BlockKind.LIST_ITEM
            else:
                kind = BlockKind.PARAGRAPH
            builder.add(
                Block(
                    kind=kind,
                    text=text,
                    location=Location(
                        paragraph_index=paragraph_index, heading_path=tuple(t for _, t in path)
                    ),
                )
            )
        elif child.tag == qn("w:tbl"):
            table_index += 1
            rows = [
                tuple(clean(c.text, limit=2000) for c in r.cells)
                for r in Table(child, document).rows
            ]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            if len(rows) - 1 > caps.max_rows_per_table or cells_left <= 0:
                builder.warn(f"table_truncated:{table_index}")
                builder.truncated = True
            body = rows[1 : 1 + caps.max_rows_per_table]
            cells_left -= sum(len(r) for r in body)
            builder.add(
                Block(
                    kind=BlockKind.TABLE,
                    headers=rows[0],
                    rows=tuple(body),
                    location=Location(
                        table_index=table_index,
                        paragraph_index=paragraph_index,
                        heading_path=tuple(t for _, t in path),
                    ),
                )
            )
    title = document.core_properties.title or None
    return builder.document(
        meta,
        source_type=ST.DOCX,
        parser_version=PARSER_VERSION,
        coverage=1.0 if builder.blocks else 0.0,
        title=title,
    )
