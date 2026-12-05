"""PPTX extraction with python-pptx: slide title, text shapes (with shape index), tables and
speaker notes (NOTES blocks: shown to reviewers, never authoritative). Hidden slides are
flagged."""

import io
from collections.abc import Iterator
from typing import Any

from pptx import Presentation
from pptx.shapes.group import GroupShape

from app.domain.contracts import Block, BlockKind, ExtractedDocument, Location
from app.domain.contracts import SourceType as ST
from app.ingestion.parsers.base import Builder, Caps, SourceMeta
from app.ingestion.text import clean

PARSER_VERSION = "pptx-1"


def _shapes(shapes: Any) -> Iterator[Any]:
    for shape in shapes:
        if isinstance(shape, GroupShape):
            yield from _shapes(shape.shapes)
        else:
            yield shape


def parse(data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    presentation = Presentation(io.BytesIO(data))
    builder = Builder()
    slides_with_text = 0
    slide_count = 0
    cells_left = caps.max_cells
    for slide_no, slide in enumerate(presentation.slides, start=1):
        slide_count += 1
        hidden = slide._element.get("show") == "0"
        if hidden:
            builder.warn(f"hidden_slide:{slide_no}")
        title_shape = slide.shapes.title
        title = clean(title_shape.text_frame.text) if title_shape is not None else ""
        path = (title,) if title else ()
        had_text = False
        for shape_index, shape in enumerate(_shapes(slide.shapes)):
            location = Location(slide=slide_no, shape_index=shape_index, heading_path=path)
            if shape.has_text_frame:
                text = clean(shape.text_frame.text, multiline=True)
                if not text:
                    continue
                is_title = title_shape is not None and shape.shape_id == title_shape.shape_id
                kind = BlockKind.HEADING if is_title else BlockKind.PARAGRAPH
                had_text |= builder.add(
                    Block(kind=kind, text=text, location=location, hidden=hidden)
                )
            elif getattr(shape, "has_table", False) and shape.has_table:
                rows = [tuple(clean(c.text, limit=2000) for c in r.cells) for r in shape.table.rows]
                rows = [r for r in rows if any(r)]
                if not rows or cells_left <= 0:
                    continue
                body = rows[1 : 1 + caps.max_rows_per_table]
                cells_left -= sum(len(r) for r in body)
                had_text |= builder.add(
                    Block(
                        kind=BlockKind.TABLE,
                        headers=rows[0],
                        rows=tuple(body),
                        location=location,
                        hidden=hidden,
                    )
                )
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = clean(slide.notes_slide.notes_text_frame.text, multiline=True)
            if notes:
                builder.add(
                    Block(
                        kind=BlockKind.NOTES,
                        text=notes,
                        location=Location(slide=slide_no, heading_path=path),
                        hidden=hidden,
                    )
                )
        slides_with_text += had_text
    return builder.document(
        meta,
        source_type=ST.PPTX,
        parser_version=PARSER_VERSION,
        coverage=slides_with_text / slide_count if slide_count else 0.0,
        title=presentation.core_properties.title or None,
    )
