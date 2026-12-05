"""Proposal JSON -> laid-out pages (spec 9.2). Every text element is measured before it is placed:
long content continues on another slide or is shortened with a reviewer warning, never overflows.
"""

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal

from app.domain.contracts import Claim, EstimateResult, EstimateStatus, ProposalContent
from app.proposals.render.elements import (
    BODY_H,
    BODY_TOP,
    CONTENT_W,
    MARGIN_X,
    SLIDE_W,
    ChartEl,
    LineEl,
    PageSpec,
    RectEl,
    TableEl,
    TextEl,
)
from app.proposals.render.metrics import Insets, Measurer, Para
from app.proposals.render.tokens import Tokens

MAX_SLIDES = 15
GUTTER = 18.0
PANEL_PAD = 10.0
CELL_INSETS = Insets(left=5, right=5, top=3, bottom=3)
PENDING = "To be confirmed with AInsurtech."


@dataclass
class Ctx:
    tokens: Tokens
    m: Measurer
    citations: dict[uuid.UUID, int] = field(default_factory=dict)
    labels: dict[int, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    shrink: float = 0.0

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)


@dataclass
class Item:
    para: Para
    notes: tuple[int, ...] = ()


@dataclass
class Column:
    heading: str | None
    items: list[Item]


def build_citations(ctx: Ctx, content: ProposalContent) -> None:
    """Numbers each evidence source once, in reference order then first use."""

    def add(evidence_id: uuid.UUID, label: str) -> None:
        if evidence_id not in ctx.citations:
            number = len(ctx.citations) + 1
            ctx.citations[evidence_id] = number
            ctx.labels[number] = label

    for ref in content.references:
        add(ref.evidence_id, ref.label)
    for claims in (
        content.executive_summary,
        content.understanding,
        content.pain_points,
        content.objectives,
        content.solution_overview,
    ):
        for claim in claims:
            for ref in claim.evidence:
                add(ref.evidence_id, ref.label)


# --------------------------------------------------------------------------- items


def claim_item(ctx: Ctx, claim: Claim, size: float = 16) -> Item:
    numbers = tuple(dict.fromkeys(ctx.citations[e.evidence_id] for e in claim.evidence))
    text = claim.text.strip()
    if claim.basis == "assumption":
        text += " (assumption)"
    if numbers:
        text += " " + "".join(f"[{n}]" for n in numbers)
    return Item(Para(text, size, color=ctx.tokens.dark_text, bullet=True), numbers)


def text_item(ctx: Ctx, text: str, size: float = 16, bullet: bool = True) -> Item:
    return Item(Para(text.strip(), size, color=ctx.tokens.dark_text, bullet=bullet))


def pending_item(ctx: Ctx, text: str = PENDING, size: float = 16) -> Item:
    return Item(Para(text, size, color=ctx.tokens.muted_text))


def _resize(items: Sequence[Item], size: float) -> list[Item]:
    return [replace(i, para=replace(i.para, size=size)) for i in items]


def _spaced(items: Sequence[Item], gap: float) -> list[Para]:
    return [replace(item.para, space_before=gap if n else 0.0) for n, item in enumerate(items)]


def _pack(
    ctx: Ctx, section: str, items: list[Item], w: float, h: float, gap: float
) -> list[list[Item]]:
    """Greedy packing of items into frames of w x h; an item too big for a frame is shortened."""
    pages: list[list[Item]] = [[]]
    for item in items:
        if not ctx.m.fits([item.para], w, h):
            item = replace(item, para=ctx.m.shorten(item.para, w, h))
            ctx.warn(f"{section}: a long item was shortened to fit the slide")
        trial = [*pages[-1], item]
        if ctx.m.fits(_spaced(trial, gap), w, h):
            pages[-1] = trial
        else:
            pages.append([item])
    return pages


# --------------------------------------------------------------------------- column layouts


def column_pages(
    ctx: Ctx,
    section: str,
    title: str,
    columns: list[Column],
    *,
    sizes: tuple[float, ...] = (16, 14),
    top: float = BODY_TOP,
    height: float = BODY_H,
    panels: bool | None = None,
) -> list[PageSpec]:
    """Side-by-side columns, each continuing onto further slides when needed."""
    t = ctx.tokens
    if ctx.shrink > 0:
        sizes = tuple(max(8.5, s - ctx.shrink) for s in sizes)
    panels = len(columns) > 1 if panels is None else panels
    count = len(columns)
    col_w = (CONTENT_W - GUTTER * (count - 1)) / count
    pad = PANEL_PAD if panels else 0.0
    inner_w = col_w - 2 * pad
    gap = 6.0

    def layout(size: float) -> list[tuple[Para | None, float, list[list[Item]]]]:
        out = []
        for col in columns:
            heading = (
                Para(col.heading, size, bold=True, color=t.primary_blue) if col.heading else None
            )
            head_h = ctx.m.frame_height([heading], inner_w) + 4 if heading else 0.0
            body_h = height - head_h - 2 * pad
            items = _resize(col.items, size) or [pending_item(ctx, size=size)]
            out.append((heading, head_h, _pack(ctx, section, items, inner_w, body_h, gap)))
        return out

    plans = layout(sizes[0])
    for size in sizes[1:]:
        if max(len(p[2]) for p in plans) == 1:
            break
        smaller = layout(size)
        if max(len(p[2]) for p in smaller) < max(len(p[2]) for p in plans):
            plans = smaller
    page_count = max(len(p[2]) for p in plans)
    pages: list[PageSpec] = []
    for index in range(page_count):
        page = PageSpec(section, title if index == 0 else f"{title} (continued)")
        for col_index, (heading, head_h, packed) in enumerate(plans):
            x = MARGIN_X + col_index * (col_w + GUTTER)
            if panels:
                page.elements.append(RectEl(x, top, col_w, height, t.light_surface, rounded=True))
                page.elements.append(RectEl(x, top, col_w, 3, t.accent_orange))
            if index >= len(packed) or not packed[index]:
                continue
            y = top + pad
            if heading is not None:
                page.elements.append(TextEl(x + pad, y, inner_w, head_h, [heading]))
                y += head_h
            chunk = packed[index]
            frame_h = top + height - pad - y
            page.elements.append(TextEl(x + pad, y, inner_w, frame_h, _spaced(chunk, gap)))
            for item in chunk:
                page.footnotes.extend(n for n in item.notes if n not in page.footnotes)
        pages.append(page)
    return pages


# --------------------------------------------------------------------------- tables


def table_pages(
    ctx: Ctx,
    section: str,
    title: str,
    headers: list[str],
    rows: list[list[str]],
    fractions: list[float],
    *,
    size: float = 12,
    top: float = BODY_TOP,
    height: float = BODY_H,
    x: float = MARGIN_X,
    width: float = CONTENT_W,
    max_row_h: float = 110.0,
) -> list[PageSpec]:
    t = ctx.tokens
    if ctx.shrink > 0:
        size = max(8.5, size - ctx.shrink)
    widths = [width * f / sum(fractions) for f in fractions]

    def cells(values: list[str], bold: bool, color: str) -> list[Para]:
        return [Para(v, size, bold=bold, color=color) for v in values]

    def row_height(paras: list[Para]) -> float:
        return max(
            ctx.m.frame_height([p], w, CELL_INSETS) for p, w in zip(paras, widths, strict=True)
        )

    header = cells(headers, True, "FFFFFF")
    header_h = row_height(header)
    body: list[tuple[list[Para], float]] = []
    for values in rows:
        paras = cells(values, False, t.dark_text)
        h = row_height(paras)
        if h > max_row_h:
            paras = [
                ctx.m.shorten(p, w, max_row_h, CELL_INSETS)
                for p, w in zip(paras, widths, strict=True)
            ]
            h = row_height(paras)
            ctx.warn(f"{section}: a long table cell was shortened to fit the slide")
        body.append((paras, h))

    pages: list[list[tuple[list[Para], float]]] = [[]]
    used = header_h
    for row in body:
        if pages[-1] and used + row[1] > height:
            pages.append([])
            used = header_h
        pages[-1].append(row)
        used += row[1]
    out = []
    for index, chunk in enumerate(pages):
        page = PageSpec(section, title if index == 0 else f"{title} (continued)")
        page.elements.append(
            TableEl(
                x,
                top,
                widths,
                [header, *[r[0] for r in chunk]],
                [header_h, *[r[1] for r in chunk]],
                header_fill=t.primary_blue,
                stripe_fill=t.light_surface,
                border=t.border,
            )
        )
        out.append(page)
    return out


# --------------------------------------------------------------------------- sections


def cover(ctx: Ctx, content: ProposalContent) -> PageSpec:
    t, m = ctx.tokens, ctx.m
    page = PageSpec("cover", content.title, is_cover=True)
    # Right-hand brand composition: blue field with an orange accent band.
    page.elements.append(RectEl(640, 0, SLIDE_W - 640, 540, t.primary_blue))
    page.elements.append(RectEl(616, 0, 24, 540, t.accent_orange))
    page.elements.append(RectEl(640, 380, SLIDE_W - 640, 8, "FFFFFF"))
    x, w = MARGIN_X, 540.0
    blocks: list[tuple[list[Para], float]] = []

    def fitted(
        text: str, sizes: tuple[float, ...], bold: bool, color: str, max_h: float
    ) -> list[Para]:
        for size in sizes:
            para = Para(text, size, bold=bold, color=color)
            if m.fits([para], w, max_h):
                return [para]
        ctx.warn("cover: a long title was shortened to fit the slide")
        return [m.shorten(Para(text, sizes[-1], bold=bold, color=color), w, max_h)]

    blocks.append((fitted("Solution Proposal", (40,), True, t.dark_text, 60), 60))
    blocks.append((fitted(content.prospect_name, (28, 24, 20), True, t.primary_blue, 76), 76))
    blocks.append((fitted(content.title, (18, 16, 14), False, t.dark_text, 66), 66))
    meta = [
        Para(f"Proposal date: {content.proposal_date}", 14, color=t.muted_text),
        Para(f"Version: revision {content.revision_number}", 14, color=t.muted_text),
        Para(f"Valid until: {content.valid_until}", 14, color=t.muted_text),
        Para(t.confidentiality_label, 14, bold=True, color=t.accent_orange, space_before=6),
    ]
    blocks.append((meta, m.frame_height(meta, w) + 2))
    y = 150.0
    for paras, h in blocks:
        page.elements.append(TextEl(x, y, w, h, paras))
        y += h + 8
    return page


def _claims(ctx: Ctx, claims: Sequence[Claim]) -> list[Item]:
    return [claim_item(ctx, c) for c in claims]


def _texts(ctx: Ctx, values: Sequence[str]) -> list[Item]:
    return [text_item(ctx, v) for v in values if v.strip()]


def architecture(ctx: Ctx, content: ProposalContent) -> list[PageSpec]:
    t, m = ctx.tokens, ctx.m
    page = PageSpec("architecture", "Solution architecture")
    components = list(content.architecture_components)
    integrations = list(content.integrations)
    if len(components) > 12 or len(integrations) > 6:
        ctx.warn("architecture: only the first 12 components and 6 integrations are drawn")
    components, integrations = components[:12], integrations[:6]
    left_w = 560.0 if integrations else CONTENT_W
    page.elements.append(RectEl(MARGIN_X, BODY_TOP, left_w, BODY_H, t.light_surface, rounded=True))
    head = Para("Proposed solution components", 15, bold=True, color=t.primary_blue)
    page.elements.append(TextEl(MARGIN_X + 12, BODY_TOP + 8, left_w - 24, 26, [head]))
    cols = 3 if len(components) > 4 or not integrations else 2
    cols = min(cols, max(1, len(components)))
    rows = max(1, math.ceil(len(components) / cols))
    grid_top = BODY_TOP + 44
    gap = 12.0
    box_w = (left_w - 24 - gap * (cols - 1)) / cols
    box_h = min(64.0, (BODY_H - 56 - gap * (rows - 1)) / rows)
    if not components:
        page.elements.append(
            TextEl(
                MARGIN_X + 12, grid_top, left_w - 24, 40, [Para(PENDING, 14, color=t.muted_text)]
            )
        )
    for index, name in enumerate(components):
        r, c = divmod(index, cols)
        bx = MARGIN_X + 12 + c * (box_w + gap)
        by = grid_top + r * (box_h + gap)
        para = m.shorten(Para(name, 13, bold=True, color=t.dark_text, align="center"), box_w, box_h)
        if para.text != name:
            ctx.warn("architecture: a long component name was shortened")
        page.elements.append(
            TextEl(
                bx,
                by,
                box_w,
                box_h,
                [para],
                fill="FFFFFF",
                line=t.primary_blue,
                anchor="middle",
                shape="rounded",
            )
        )
    if integrations:
        ix = MARGIN_X + left_w + 60
        iw = SLIDE_W - MARGIN_X - ix
        head = Para("Integrations", 15, bold=True, color=t.primary_blue)
        page.elements.append(TextEl(ix, BODY_TOP + 8, iw, 26, [head]))
        ih = min(44.0, (BODY_H - 56 - 10 * (len(integrations) - 1)) / len(integrations))
        for index, name in enumerate(integrations):
            iy = BODY_TOP + 44 + index * (ih + 10)
            para = m.shorten(Para(name, 12, color=t.dark_text, align="center"), iw, ih)
            if para.text != name:
                ctx.warn("architecture: a long integration name was shortened")
            page.elements.append(
                LineEl(MARGIN_X + left_w, iy + ih / 2, ix, iy + ih / 2, t.accent_orange, 1.5)
            )
            page.elements.append(
                TextEl(
                    ix,
                    iy,
                    iw,
                    ih,
                    [para],
                    fill="FFFFFF",
                    line=t.accent_orange,
                    anchor="middle",
                    shape="rounded",
                )
            )
    return [page]


def _weeks(start: int, end: int) -> tuple[int, int]:
    """Phase weeks as 1-based inclusive labels. PhasePlan weeks are 0-based and inclusive."""
    return start + 1, max(end, start) + 1


def timeline(ctx: Ctx, content: ProposalContent) -> list[PageSpec]:
    t, m = ctx.tokens, ctx.m
    title = "Implementation approach"
    estimate = content.estimate
    if estimate is None or not estimate.phases:
        text = (
            "Delivery phases and milestones will be confirmed once the effort estimate has been "
            "calculated and reviewed."
        )
        return column_pages(ctx, "approach", title, [Column(None, [pending_item(ctx, text)])])
    phases = sorted(estimate.phases, key=lambda p: (p.start_week, p.end_week, p.key))
    total = max(_weeks(p.start_week, p.end_week)[1] for p in phases)
    label_w, row_h, per_page = 230.0, 34.0, 9
    area_x = MARGIN_X + label_w + 10
    area_w = SLIDE_W - MARGIN_X - area_x
    step = max(1, math.ceil(total / 12))
    pages = []
    for index in range(0, len(phases), per_page):
        chunk = phases[index : index + per_page]
        page = PageSpec("approach", title if index == 0 else f"{title} (continued)")
        axis_y = BODY_TOP
        page.elements.append(
            TextEl(
                MARGIN_X, axis_y, label_w, 22, [Para("Phase", 12, bold=True, color=t.muted_text)]
            )
        )
        for week in range(1, total + 1, step):
            wx = area_x + (week - 1) / total * area_w
            tick_w = min(max(30.0, area_w / total * step), SLIDE_W - MARGIN_X - wx)
            if tick_w < 24:
                continue
            page.elements.append(
                TextEl(
                    wx,
                    axis_y,
                    tick_w,
                    22,
                    [Para(f"W{week}", 10, color=t.muted_text)],
                    insets=Insets(1, 1, 2, 2),
                )
            )
        page.elements.append(
            LineEl(MARGIN_X, axis_y + 24, SLIDE_W - MARGIN_X, axis_y + 24, t.border)
        )
        for row, phase in enumerate(chunk):
            y = axis_y + 30 + row * (row_h + 4)
            first, last = _weeks(phase.start_week, phase.end_week)
            tight = Insets(4, 4, 1, 1)
            name = m.shorten(Para(phase.name, 12, bold=True, color=t.dark_text), label_w, 18, tight)
            detail = Para(
                f"Weeks {first}-{last} · {_num(phase.effort_hours)} h", 10, color=t.muted_text
            )
            detail = m.shorten(detail, label_w, 16, tight)
            page.elements.append(TextEl(MARGIN_X, y, label_w, 18, [name], insets=tight))
            page.elements.append(TextEl(MARGIN_X, y + 17, label_w, 16, [detail], insets=tight))
            bx = area_x + phase.start_week / total * area_w
            bw = max(8.0, (last - first + 1) / total * area_w)
            color = t.primary_blue if row % 2 == 0 else t.accent_orange
            page.elements.append(RectEl(bx, y + 6, bw, row_h - 12, color, rounded=True))
        pages.append(page)
    return pages


def _num(value: Decimal) -> str:
    quantized = value.quantize(Decimal("0.1"))
    return f"{quantized:,.0f}" if quantized == quantized.to_integral() else f"{quantized:,.1f}"


MATCH_LABELS = {
    "existing_product": "Existing product",
    "configurable_extension": "Configurable extension",
    "custom_development": "Custom development",
    "consulting_service": "Consulting service",
    "third_party_dependency": "Third-party dependency",
    "not_currently_supported": "Not currently supported",
}


def _match_label(match_type: str, capability: str | None, needs_confirmation: bool) -> str:
    """Spec stage 3: without official evidence the fit is "Requires confirmation", never a
    committed (or ruled-out) feature."""
    if capability is None and needs_confirmation:
        return "Requires confirmation"
    label = MATCH_LABELS.get(match_type, match_type.replace("_", " ").capitalize())
    return label + (" (to confirm)" if needs_confirmation else "")


def _pct(value: Decimal) -> str:
    """Scenario.contingency_pct is a fraction (0.15 -> 15 %)."""
    return f"{_num(value * 100)} %"


def _money(value: Decimal | None, currency: str) -> str:
    return "Pending" if value is None else f"{currency} {value:,.2f}"


def team(ctx: Ctx, estimate: EstimateResult) -> list[PageSpec]:
    rows = [
        [
            r.role_name,
            r.seniority.value.title(),
            _num(r.headcount),
            _num(r.person_days),
            _num(r.hours),
        ]
        for r in estimate.roles
    ]
    return table_pages(
        ctx,
        "team",
        "Team and governance",
        ["Role", "Level", "Allocation (FTE)", "Person-days", "Hours"],
        rows,
        [40, 15, 15, 15, 15],
        size=13,
    )


def commercial(ctx: Ctx, content: ProposalContent) -> list[PageSpec]:
    t = ctx.tokens
    title = "Effort and commercial estimate"
    estimate = content.estimate
    if estimate is None:
        text = (
            "Estimate pending: effort, timeline and the commercial range will be added once the "
            "deterministic estimate has been calculated. No figures are shown until then."
        )
        return column_pages(ctx, "commercial", title, [Column(None, [pending_item(ctx, text)])])
    s = estimate.scenarios
    base = next((x for x in s if x.name == "base"), s[0])
    priced = estimate.status == EstimateStatus.PRICED
    cur = estimate.currency
    rows = [
        ["Effort (hours)", _num(base.effort_hours)],
        ["Person-days", _num(base.person_days)],
        ["Duration (weeks)", str(base.duration_weeks)],
        ["Contingency", _pct(base.contingency_pct)],
        ["Discount", _money(base.discount_amount if priced else None, cur)],
        [f"Total ({cur}, excl. taxes)", _money(base.total if priced else None, cur)],
    ]
    table_w = 520.0
    pages = table_pages(
        ctx,
        "commercial",
        title,
        ["Item", "Estimate"],
        rows,
        [58, 42],
        size=13,
        width=table_w,
        height=230,
    )
    page = pages[0]
    table = page.elements[0]
    if not isinstance(table, TableEl):  # pragma: no cover - table_pages always starts with one
        raise TypeError("expected a table")
    notes_top = BODY_TOP + sum(table.row_heights) + 16
    if priced:
        lead = "Prices come from the approved rate card and the deterministic estimator."
    else:
        lead = (
            "Commercial estimate pending: no approved rate card is available, so only effort and "
            "duration are shown."
        )
    version = f"Estimator {estimate.estimator_version}"
    if estimate.rate_card_version:
        version += f" · rate card {estimate.rate_card_version}"
    notes = [
        Para(lead, 13, bold=not priced, color=t.accent_orange if not priced else t.dark_text),
        Para(estimate.tax_note, 12, color=t.muted_text, space_before=6),
        Para(version, 11, color=t.muted_text, space_before=6),
    ]
    notes_h = BODY_TOP + BODY_H - notes_top
    notes = [ctx.m.shorten(p, table_w, notes_h / 3) for p in notes]
    page.elements.append(TextEl(MARGIN_X, notes_top, table_w, notes_h, notes))
    chart_x = MARGIN_X + table_w + 30
    phase_bars = estimate.phases[:6]
    chart_labels = [p.name for p in phase_bars] if phase_bars else ["Base"]
    chart_values = (
        [float(p.effort_hours) for p in phase_bars] if phase_bars else [float(base.effort_hours)]
    )
    page.elements.append(
        TextEl(
            chart_x,
            BODY_TOP,
            SLIDE_W - MARGIN_X - chart_x,
            24,
            [Para("Effort by phase (hours)", 14, bold=True, color=t.primary_blue)],
        )
    )
    page.elements.append(
        ChartEl(
            chart_x,
            BODY_TOP + 28,
            SLIDE_W - MARGIN_X - chart_x,
            BODY_H - 28,
            chart_labels,
            "Effort (hours)",
            chart_values,
            t.primary_blue,
        )
    )
    return [page]


def build_pages(ctx: Ctx, content: ProposalContent) -> list[list[PageSpec]]:
    """Pages grouped by section, in deck order. Conditional sections are omitted when empty."""
    build_citations(ctx, content)
    est = content.estimate
    sections: list[list[PageSpec]] = [[cover(ctx, content)]]
    sections.append(
        column_pages(
            ctx,
            "executive_summary",
            "Executive summary",
            [Column(None, _claims(ctx, content.executive_summary))],
            sizes=(18, 16, 14),
        )
    )
    sections.append(
        column_pages(
            ctx,
            "understanding",
            "Our understanding",
            [
                Column("Current situation", _claims(ctx, content.understanding)),
                *(
                    [Column("Key pain points", _claims(ctx, content.pain_points))]
                    if content.pain_points
                    else []
                ),
            ],
        )
    )
    if content.objectives or content.success_metrics:
        sections.append(
            column_pages(
                ctx,
                "objectives",
                "Objectives and success measures",
                [
                    Column("Objectives", _claims(ctx, content.objectives)),
                    Column("Success measures", _texts(ctx, content.success_metrics)),
                ],
            )
        )
    sections.append(
        column_pages(
            ctx,
            "solution",
            "Proposed solution",
            [Column(None, _claims(ctx, content.solution_overview))],
        )
    )
    if content.fit_matrix:
        rows = [
            [
                f.requirement,
                f.capability or "No approved evidence yet",
                _match_label(f.match_type, f.capability, f.needs_confirmation),
                f.confidence.title(),
                f.note,
            ]
            for f in content.fit_matrix
        ]
        sections.append(
            table_pages(
                ctx,
                "fit_matrix",
                "Capability fit",
                ["Requirement", "AInsurtech capability", "Match", "Confidence", "Note"],
                rows,
                [30, 24, 14, 11, 21],
            )
        )
    if content.architecture_components or content.integrations:
        sections.append(architecture(ctx, content))
    sections.append(
        column_pages(
            ctx,
            "scope",
            "Scope and deliverables",
            [
                Column("In scope", _texts(ctx, content.in_scope)),
                Column("Out of scope", _texts(ctx, content.out_of_scope)),
                Column("Deliverables", _texts(ctx, content.deliverables)),
            ],
            sizes=(14, 12),
        )
    )
    sections.append(timeline(ctx, content))
    if est is not None and est.roles:
        sections.append(team(ctx, est))
    sections.append(commercial(ctx, content))
    assumptions = [*content.assumptions, *(est.assumptions if est else ())]
    sections.append(
        column_pages(
            ctx,
            "risks",
            "Risks, assumptions and dependencies",
            [
                Column("Risks", _texts(ctx, content.risks)),
                Column("Assumptions", _texts(ctx, assumptions)),
                Column("Dependencies", _texts(ctx, content.dependencies)),
            ],
            sizes=(14, 12),
        )
    )
    contact = [
        text_item(ctx, f"Proposal date: {content.proposal_date}", bullet=False),
        text_item(ctx, f"Valid until: {content.valid_until}", bullet=False),
    ]
    if content.contact_name:
        contact.append(text_item(ctx, f"Contact: {content.contact_name}", bullet=False))
    if content.contact_email:
        contact.append(text_item(ctx, content.contact_email, bullet=False))
    contact.append(
        Item(
            Para(content.demo_label, 13, bold=True, color=ctx.tokens.accent_orange, space_before=8)
        )
    )
    next_steps = _texts(ctx, content.next_steps)
    sections.append(
        column_pages(
            ctx,
            "next_steps",
            "Next steps and contact",
            [
                Column("Next steps", next_steps),
                Column(f"{ctx.tokens.company_name} contact", contact),
            ],
        )
    )
    exclusions = est.exclusions if est else ()
    if ctx.labels or content.open_questions or exclusions:
        columns = []
        if ctx.labels:
            columns.append(
                Column(
                    "Evidence and sources",
                    [
                        Item(Para(f"[{n}] {label}", 12, color=ctx.tokens.dark_text))
                        for n, label in sorted(ctx.labels.items())
                    ],
                )
            )
        if content.open_questions:
            columns.append(Column("Open questions", _texts(ctx, content.open_questions)))
        if exclusions:
            columns.append(Column("Estimate exclusions", _texts(ctx, exclusions)))
        sections.append(column_pages(ctx, "appendix", "Appendix", columns, sizes=(12, 11)))
    return sections


def fit_pages(ctx: Ctx, content: ProposalContent) -> list[PageSpec]:
    """Reflows font density so all content fits within MAX_SLIDES (15) without truncation."""
    sections: list[list[PageSpec]] = []
    for shrink in (0.0, 1.5, 3.0, 4.5):
        ctx.citations.clear()
        ctx.labels.clear()
        ctx.warnings.clear()
        ctx.shrink = shrink
        sections = build_pages(ctx, content)
        if sum(len(s) for s in sections) <= MAX_SLIDES:
            return [page for section in sections for page in section]
    return cap_pages(ctx, sections)


def cap_pages(ctx: Ctx, sections: list[list[PageSpec]]) -> list[PageSpec]:
    """Keeps the deck within MAX_SLIDES by dropping continuation slides of the longest sections,
    each with a visible reviewer note and a warning."""
    while sum(len(s) for s in sections) > MAX_SLIDES:
        longest = max(
            (s for s in sections if len(s) > 1), key=lambda s: (len(s), sections.index(s))
        )
        longest.pop()
        longest[
            -1
        ].reviewer_note = (
            "Reviewer note: further items are not shown on the slides; see the proposal record."
        )
        ctx.warn(f"{longest[-1].section}: content exceeded the slide budget and was truncated")
    return [page for section in sections for page in section]
