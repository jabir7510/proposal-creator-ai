"""Laid-out slide elements (points). Section builders produce these; `deck.py` draws them."""

from dataclasses import dataclass, field

from app.proposals.render.metrics import DEFAULT_INSETS, Insets, Para

SLIDE_W = 960.0
SLIDE_H = 540.0
MARGIN_X = 43.0
CONTENT_W = SLIDE_W - 2 * MARGIN_X
BODY_TOP = 88.0
BODY_BOTTOM = 448.0
BODY_H = BODY_BOTTOM - BODY_TOP
FOOTNOTE_TOP = 452.0
FOOTNOTE_H = 40.0


@dataclass
class TextEl:
    x: float
    y: float
    w: float
    h: float
    paras: list[Para]
    fill: str | None = None
    line: str | None = None
    insets: Insets = DEFAULT_INSETS
    anchor: str = "top"  # top | middle
    shape: str = "rect"  # rect | rounded


@dataclass
class RectEl:
    x: float
    y: float
    w: float
    h: float
    fill: str
    line: str | None = None
    rounded: bool = False


@dataclass
class LineEl:
    x1: float
    y1: float
    x2: float
    y2: float
    color: str
    width: float = 1.0


@dataclass
class TableEl:
    x: float
    y: float
    col_widths: list[float]
    rows: list[list[Para]]  # rows[0] is the header
    row_heights: list[float]
    header_fill: str
    stripe_fill: str
    border: str


@dataclass
class ChartEl:
    x: float
    y: float
    w: float
    h: float
    categories: list[str]
    series_name: str
    values: list[float]
    color: str
    number_format: str = "#,##0"


@dataclass
class PictureEl:
    x: float
    y: float
    h: float
    path: str
    w: float | None = None


Element = TextEl | RectEl | LineEl | TableEl | ChartEl | PictureEl


@dataclass
class PageSpec:
    section: str
    title: str
    elements: list[Element] = field(default_factory=list)
    footnotes: list[int] = field(default_factory=list)  # citation numbers used on the page
    reviewer_note: str | None = None
    is_cover: bool = False
