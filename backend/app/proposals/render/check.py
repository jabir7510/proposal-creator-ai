"""Integrity and overflow checks on a rendered PPTX, re-measured from the file itself (spec 9.3)."""

import io
from typing import Any

from pptx import Presentation
from pptx.util import Emu

from app.proposals.render.metrics import Insets, Para, measurer_for
from app.proposals.render.tokens import Tokens, load_tokens

MIN_SLIDES, MAX_SLIDES = 8, 14
_PT = 12700


def _pt(value: Emu | int | None) -> float:
    return (value or 0) / _PT


def _paras(frame: Any) -> list[Para]:
    out = []
    for p in frame.paragraphs:
        runs = list(p.runs)
        text = "".join(r.text for r in runs)
        size = max((r.font.size.pt for r in runs if r.font.size is not None), default=18.0)
        bold = any(bool(r.font.bold) for r in runs)
        ppr = p._p.pPr
        bullet = (
            ppr is not None
            and ppr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}buChar")
            is not None
        )
        before = p.space_before.pt if p.space_before is not None else 0.0
        out.append(Para(text, size, bold=bold, bullet=bullet, space_before=before))
    return out


def _insets(holder: Any) -> Insets:
    return Insets(
        _pt(holder.margin_left),
        _pt(holder.margin_right),
        _pt(holder.margin_top),
        _pt(holder.margin_bottom),
    )


def check_deck(data: bytes, demo_label: str, tokens: Tokens | None = None) -> list[str]:
    """Returns problems (empty when the deck is valid): slide count, demo label on every slide,
    and text that would overflow its frame or table cell."""
    tokens = tokens or load_tokens()
    m = measurer_for(tokens.font_regular_path, tokens.font_bold_path)
    problems: list[str] = []
    prs = Presentation(io.BytesIO(data))
    count = len(prs.slides)
    if not MIN_SLIDES <= count <= MAX_SLIDES:
        problems.append(f"deck has {count} slides; expected {MIN_SLIDES}-{MAX_SLIDES}")
    slide_w, slide_h = _pt(prs.slide_width), _pt(prs.slide_height)
    for number, slide in enumerate(prs.slides, start=1):
        texts: list[str] = []
        for shape in slide.shapes:
            right = _pt(shape.left) + _pt(shape.width)
            bottom = _pt(shape.top) + _pt(shape.height)
            if right > slide_w + 0.5 or bottom > slide_h + 0.5 or shape.left < 0 or shape.top < 0:
                problems.append(f"slide {number}: shape '{shape.name}' is outside the slide")
            if shape.has_text_frame and shape.text_frame.text.strip():
                frame = shape.text_frame
                texts.append(frame.text)
                need = m.frame_height(_paras(frame), _pt(shape.width), _insets(frame))
                if need > _pt(shape.height) + 0.5:
                    problems.append(
                        f"slide {number}: text overflows '{shape.name}' "
                        f"({need:.1f} pt needed, {_pt(shape.height):.1f} pt available)"
                    )
            if shape.has_table:
                table = shape.table
                widths = [_pt(c.width) for c in table.columns]
                for r, row in enumerate(table.rows):
                    for c, cell in enumerate(row.cells):
                        texts.append(cell.text_frame.text)
                        need = m.frame_height(_paras(cell.text_frame), widths[c], _insets(cell))
                        if need > _pt(row.height) + 0.5:
                            problems.append(
                                f"slide {number}: table cell ({r}, {c}) overflows its row"
                            )
        if not any(demo_label in text for text in texts):
            problems.append(f"slide {number}: demonstration label missing")
    return problems
