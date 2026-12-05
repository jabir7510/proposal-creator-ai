"""Draws laid-out pages into a PPTX with python-pptx. Deterministic: no AI, no network, no clock
(document properties use the proposal date)."""

import io
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from app.domain.contracts import ProposalContent
from app.proposals.render import RENDERER_VERSION
from app.proposals.render.elements import (
    FOOTNOTE_H,
    FOOTNOTE_TOP,
    MARGIN_X,
    SLIDE_H,
    SLIDE_W,
    ChartEl,
    LineEl,
    PageSpec,
    PictureEl,
    RectEl,
    TableEl,
    TextEl,
)
from app.proposals.render.metrics import BULLET_INDENT, Insets, Para, measurer_for
from app.proposals.render.sections import CELL_INSETS, Ctx, build_pages, cap_pages
from app.proposals.render.tokens import Tokens, load_tokens

LOGO_H = 26.0
FOOTER_LINE_Y = 498.0
TITLE_BOX = (MARGIN_X, 30.0, 700.0, 44.0)
_ALIGN = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}


def emu(points: float) -> Emu:
    return Emu(round(points * 12700))


@dataclass(frozen=True)
class RenderedDeck:
    pptx: bytes
    slide_count: int
    warnings: tuple[str, ...]
    template_version: str
    renderer_version: str = RENDERER_VERSION


def _rgb(value: str) -> RGBColor:
    return RGBColor.from_string(value)  # type: ignore[no-untyped-call,no-any-return]


def _sub(parent: Any, tag: str) -> Any:
    """Appends a child element (python-pptx elements are lxml elements)."""
    child = parent.makeelement(tag, {})
    parent.append(child)
    return child


def _drop_style(shape: Any) -> None:
    """Removes the theme style reference (it adds shadows); fill and line are set explicitly."""
    style = shape._element.find(qn("p:style"))
    if style is not None:
        shape._element.remove(style)


class _Writer:
    def __init__(self, tokens: Tokens) -> None:
        self.t = tokens
        self.prs = Presentation()
        self.prs.slide_width = emu(SLIDE_W)
        self.prs.slide_height = emu(SLIDE_H)
        self.layout = self.prs.slide_layouts[6]  # blank

    # ---------------------------------------------------------------- primitives

    def _paragraphs(self, frame: Any, paras: list[Para], insets: Insets) -> None:
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.margin_left, frame.margin_right = emu(insets.left), emu(insets.right)
        frame.margin_top, frame.margin_bottom = emu(insets.top), emu(insets.bottom)
        for index, para in enumerate(paras):
            p = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            p.alignment = _ALIGN[para.align]
            p.line_spacing = 1.0
            p.space_before = Pt(para.space_before)
            p.space_after = Pt(0)
            run = p.add_run()
            run.text = para.text
            font = run.font
            font.name = self.t.font_body
            font.size = Pt(para.size)
            font.bold = para.bold
            font.color.rgb = _rgb(para.color)
            ppr = p._p.get_or_add_pPr()
            if para.bullet:
                ppr.set("marL", str(emu(BULLET_INDENT)))
                ppr.set("indent", str(-emu(BULLET_INDENT)))
                clr = _sub(ppr, qn("a:buClr"))
                _sub(clr, qn("a:srgbClr")).set("val", self.t.accent_orange)
                _sub(ppr, qn("a:buFont")).set("typeface", self.t.font_body)
                _sub(ppr, qn("a:buChar")).set("char", "•")
            else:
                _sub(ppr, qn("a:buNone"))

    def text(self, slide: Any, el: TextEl) -> None:
        if el.fill or el.line:
            kind = MSO_SHAPE.ROUNDED_RECTANGLE if el.shape == "rounded" else MSO_SHAPE.RECTANGLE
            shape = slide.shapes.add_shape(kind, emu(el.x), emu(el.y), emu(el.w), emu(el.h))
            self._style(shape, el.fill, el.line)
            if kind == MSO_SHAPE.ROUNDED_RECTANGLE:
                shape.adjustments[0] = 0.12
        else:
            shape = slide.shapes.add_textbox(emu(el.x), emu(el.y), emu(el.w), emu(el.h))
        frame = shape.text_frame
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE if el.anchor == "middle" else MSO_ANCHOR.TOP
        self._paragraphs(frame, el.paras, el.insets)

    @staticmethod
    def _style(shape: Any, fill: str | None, line: str | None, width: float = 1.0) -> None:
        if fill:
            shape.fill.solid()
            shape.fill.fore_color.rgb = _rgb(fill)
        else:
            shape.fill.background()
        if line:
            shape.line.color.rgb = _rgb(line)
            shape.line.width = Pt(width)
        else:
            shape.line.fill.background()
        _drop_style(shape)

    def rect(self, slide: Any, el: RectEl) -> None:
        kind = MSO_SHAPE.ROUNDED_RECTANGLE if el.rounded else MSO_SHAPE.RECTANGLE
        shape = slide.shapes.add_shape(kind, emu(el.x), emu(el.y), emu(el.w), emu(el.h))
        self._style(shape, el.fill, el.line)
        if el.rounded:
            shape.adjustments[0] = 0.04 if el.h > 100 else 0.3

    def line(self, slide: Any, el: LineEl) -> None:
        conn = slide.shapes.add_connector(
            MSO_CONNECTOR.STRAIGHT, emu(el.x1), emu(el.y1), emu(el.x2), emu(el.y2)
        )
        conn.line.color.rgb = _rgb(el.color)
        conn.line.width = Pt(el.width)
        _drop_style(conn)

    def table(self, slide: Any, el: TableEl) -> None:
        rows, cols = len(el.rows), len(el.col_widths)
        width, height = sum(el.col_widths), sum(el.row_heights)
        frame = slide.shapes.add_table(rows, cols, emu(el.x), emu(el.y), emu(width), emu(height))
        table = frame.table
        tbl_pr = frame._element.graphic.graphicData.tbl.tblPr
        for attr in ("bandRow", "firstRow"):
            tbl_pr.set(attr, "0")
        for c, w in enumerate(el.col_widths):
            table.columns[c].width = emu(w)
        for r, (cells, h) in enumerate(zip(el.rows, el.row_heights, strict=True)):
            table.rows[r].height = emu(h)
            fill = el.header_fill if r == 0 else (el.stripe_fill if r % 2 == 0 else "FFFFFF")
            for c, para in enumerate(cells):
                cell = table.cell(r, c)
                cell.fill.solid()
                cell.fill.fore_color.rgb = _rgb(fill)
                cell.vertical_anchor = MSO_ANCHOR.TOP
                cell.margin_left, cell.margin_right = emu(CELL_INSETS.left), emu(CELL_INSETS.right)
                cell.margin_top, cell.margin_bottom = emu(CELL_INSETS.top), emu(CELL_INSETS.bottom)
                frame_ = cell.text_frame
                frame_.word_wrap = True
                p = frame_.paragraphs[0]
                p.line_spacing = 1.0
                run = p.add_run()
                run.text = para.text
                run.font.name = self.t.font_body
                run.font.size = Pt(para.size)
                run.font.bold = para.bold
                run.font.color.rgb = _rgb(para.color)

    def chart(self, slide: Any, el: ChartEl) -> None:
        data = CategoryChartData()  # type: ignore[no-untyped-call]
        data.categories = el.categories
        data.add_series(el.series_name, el.values, number_format=el.number_format)  # type: ignore[no-untyped-call]
        chart = slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED, emu(el.x), emu(el.y), emu(el.w), emu(el.h), data
        ).chart
        chart.has_legend = False
        chart.has_title = False
        chart.font.size = Pt(11)
        chart.font.name = self.t.font_body
        plot = chart.plots[0]
        plot.gap_width = 80
        plot.has_data_labels = True
        plot.data_labels.number_format = el.number_format
        plot.data_labels.number_format_is_linked = False
        plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
        series = plot.series[0]
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = _rgb(el.color)
        chart.value_axis.has_major_gridlines = False
        chart.value_axis.visible = False

    def picture(self, slide: Any, el: PictureEl) -> None:
        width = emu(el.w) if el.w else None
        slide.shapes.add_picture(el.path, emu(el.x), emu(el.y), width=width, height=emu(el.h))

    # ---------------------------------------------------------------- chrome

    def logo(self, slide: Any, x: float, y: float, h: float) -> None:
        if self.t.logo_path is not None:
            self.picture(slide, PictureEl(x, y, h, str(self.t.logo_path)))
            return
        # Never a text recreation of the mark: an explicit, labelled placeholder.
        self.text(
            slide,
            TextEl(
                x,
                y,
                h * self.t.logo_aspect,
                h,
                [Para("logo placeholder", 9, color=self.t.muted_text, align="center")],
                line=self.t.border,
                anchor="middle",
                insets=Insets(1, 1, 0, 0),
            ),
        )


def _draw_page(w: _Writer, ctx: Ctx, page: PageSpec, number: int, content: ProposalContent) -> None:
    t, m = w.t, ctx.m
    slide = w.prs.slides.add_slide(w.layout)
    if page.is_cover:
        w.logo(slide, MARGIN_X, 62, 56)
        w.text(slide, TextEl(MARGIN_X, 124, 360, 22, [Para(t.tagline, 13, color=t.muted_text)]))
    else:
        logo_w = LOGO_H * t.logo_aspect
        w.logo(slide, SLIDE_W - MARGIN_X - logo_w, 30, LOGO_H)
        w.rect(slide, RectEl(MARGIN_X, 22, 48, 4, t.accent_orange))
        x, y, bw, bh = TITLE_BOX
        title = Para(page.title, 26, bold=True, color=t.dark_text)
        if not m.fits([title], bw, bh):
            title = m.shorten(Para(page.title, 22, bold=True, color=t.dark_text), bw, bh)
        w.text(slide, TextEl(x, y, bw, bh, [title]))
    for el in page.elements:
        if isinstance(el, TextEl):
            w.text(slide, el)
        elif isinstance(el, RectEl):
            w.rect(slide, el)
        elif isinstance(el, LineEl):
            w.line(slide, el)
        elif isinstance(el, TableEl):
            w.table(slide, el)
        elif isinstance(el, ChartEl):
            w.chart(slide, el)
        else:
            w.picture(slide, el)
    # Citations and reviewer notes sit above the footer, measured like everything else.
    notes: list[Para] = []
    if page.footnotes:
        text = "   ".join(f"[{n}] {ctx.labels[n]}" for n in sorted(page.footnotes))
        notes.append(Para("Sources: " + text, 9, color=t.muted_text))
    if page.reviewer_note:
        notes.append(Para(page.reviewer_note, 9, bold=True, color=t.accent_orange))
    if notes:
        note_w = 760.0 if page.is_cover else SLIDE_W - 2 * MARGIN_X
        if not m.fits(notes, note_w, FOOTNOTE_H):
            each = FOOTNOTE_H / len(notes)
            notes = [m.shorten(p, note_w, each) for p in notes]
        w.text(slide, TextEl(MARGIN_X, FOOTNOTE_TOP, note_w, FOOTNOTE_H, notes))
    footer_w = 560.0 if page.is_cover else SLIDE_W - 2 * MARGIN_X - 50
    w.line(slide, LineEl(MARGIN_X, FOOTER_LINE_Y, MARGIN_X + footer_w, FOOTER_LINE_Y, t.border))
    label = m.shorten(Para(content.demo_label, 10, bold=True, color=t.accent_orange), footer_w, 17)
    w.text(slide, TextEl(MARGIN_X, FOOTER_LINE_Y + 3, footer_w, 17, [label]))
    meta = f"{content.title} | {content.prospect_name} | {t.confidentiality_label}"
    meta_para = m.shorten(Para(meta, 9, color=t.muted_text), footer_w, 16)
    w.text(slide, TextEl(MARGIN_X, FOOTER_LINE_Y + 19, footer_w, 16, [meta_para]))
    num_color = "FFFFFF" if page.is_cover else t.muted_text
    w.text(
        slide,
        TextEl(
            SLIDE_W - MARGIN_X - 44,
            FOOTER_LINE_Y + 19,
            44,
            16,
            [Para(str(number), 9, bold=True, color=num_color, align="right")],
        ),
    )


def render_deck(content: ProposalContent, tokens: Tokens | None = None) -> RenderedDeck:
    """Validated proposal JSON + design tokens -> PPTX bytes. Pure and deterministic."""
    tokens = tokens or load_tokens()
    content = ProposalContent.model_validate(content.model_dump())
    ctx = Ctx(tokens, measurer_for(tokens.font_regular_path, tokens.font_bold_path))
    pages = cap_pages(ctx, build_pages(ctx, content))
    writer = _Writer(tokens)
    for number, page in enumerate(pages, start=1):
        _draw_page(writer, ctx, page, number, content)
    props = writer.prs.core_properties
    stamp = datetime.fromisoformat(content.proposal_date).replace(tzinfo=UTC)
    props.title = content.title[:250]
    props.subject = content.demo_label
    props.author = f"{tokens.company_name} proposal renderer"
    props.last_modified_by = props.author
    props.created = props.modified = stamp
    props.revision = content.revision_number
    props.keywords = f"{tokens.template_version};{RENDERER_VERSION}"
    buffer = io.BytesIO()
    writer.prs.save(buffer)
    return RenderedDeck(buffer.getvalue(), len(pages), tuple(ctx.warnings), tokens.template_version)
