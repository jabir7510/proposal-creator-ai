"""Shared parser types and the table chunker used by XLSX and CSV."""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.domain.contracts import (
    Block,
    BlockKind,
    ExtractedDocument,
    ExtractionStatus,
    KnowledgeDomain,
    Location,
    SourceType,
)
from app.ingestion.text import clean, column_letter

ROWS_PER_BLOCK = 25
MAX_COLUMNS = 200
MAX_BLOCKS = 20_000
MAX_WARNINGS = 50


@dataclass(frozen=True)
class SourceMeta:
    workspace_id: uuid.UUID
    prospect_id: uuid.UUID
    source_id: uuid.UUID
    source_revision: int
    filename: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class Caps:
    max_pdf_pages: int = 500
    max_cells: int = 200_000
    max_rows_per_table: int = 20_000


@dataclass
class Builder:
    """Collects blocks and warnings, enforcing the global block cap."""

    blocks: list[Block] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False

    def add(self, block: Block) -> bool:
        if len(self.blocks) >= MAX_BLOCKS:
            if not self.truncated:
                self.warn("block_cap_reached")
            self.truncated = True
            return False
        self.blocks.append(block)
        return True

    def warn(self, warning: str) -> None:
        if len(self.warnings) < MAX_WARNINGS and warning not in self.warnings:
            self.warnings.append(warning)

    def document(
        self,
        meta: SourceMeta,
        *,
        source_type: SourceType,
        parser_version: str,
        coverage: float,
        title: str | None = None,
        status: ExtractionStatus | None = None,
    ) -> ExtractedDocument:
        if status is None:
            if not self.blocks:
                status = ExtractionStatus.LOW_TEXT
            elif self.truncated or coverage < 1:
                status = ExtractionStatus.PARTIAL
            else:
                status = ExtractionStatus.OK
        return ExtractedDocument(
            workspace_id=meta.workspace_id,
            prospect_id=meta.prospect_id,
            domain=KnowledgeDomain.PROSPECT,
            source_type=source_type,
            source_id=meta.source_id,
            source_revision=meta.source_revision,
            title=clean(title, limit=300) or None if title else None,
            url=meta.url,
            filename=meta.filename,
            parser_version=parser_version,
            status=status,
            coverage=max(0.0, min(1.0, round(coverage, 4))),
            warnings=tuple(self.warnings),
            blocks=tuple(self.blocks),
        )


def cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return clean(value, limit=2000)


def table_blocks(
    builder: Builder,
    rows: Iterable[tuple[int, Sequence[object], bool]],
    *,
    sheet: str | None,
    max_rows: int,
    cell_budget: list[int],
) -> int:
    """Turns (row_number, values, hidden) rows into TABLE blocks of at most ROWS_PER_BLOCK rows.

    The first row with at least two values is the header row (single-value rows above it are
    kept as captions); headers repeat in every block, so each chunk is
    self-describing. Contiguous rows with the same hidden flag share a block. Returns the number
    of data rows kept. `cell_budget` is a one-element list shared across sheets.
    """
    headers: tuple[str, ...] | None = None
    header_row = 0
    width = 0
    group: list[tuple[str, ...]] = []
    group_start = group_end = 0
    group_hidden = False
    kept = 0

    def flush() -> None:
        if not group:
            return
        end_col = column_letter(max(width, 1))
        builder.add(
            Block(
                kind=BlockKind.TABLE,
                headers=headers or (),
                rows=tuple(group),
                hidden=group_hidden,
                location=Location(
                    sheet=sheet,
                    row_start=group_start,
                    row_end=group_end,
                    cell_range=f"A{group_start}:{end_col}{group_end}",
                    heading_path=(sheet,) if sheet else (),
                ),
            )
        )
        group.clear()

    for number, values, hidden in rows:
        cells = [cell_text(v) for v in values[:MAX_COLUMNS]]
        if len(values) > MAX_COLUMNS:
            builder.warn(f"columns_truncated:{sheet or 'table'}")
        while cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        if headers is None:
            if sum(1 for c in cells if c) < 2 and kept == 0:
                # Title/caption line above the table (e.g. "Requirements - draft"): keep as text.
                builder.add(
                    Block(
                        kind=BlockKind.PARAGRAPH,
                        text=" ".join(c for c in cells if c),
                        hidden=hidden,
                        location=Location(
                            sheet=sheet,
                            row_start=number,
                            row_end=number,
                            cell_range=f"A{number}:{column_letter(len(cells))}{number}",
                            heading_path=(sheet,) if sheet else (),
                        ),
                    )
                )
                continue
            headers, header_row, width = tuple(cells), number, len(cells)
            if hidden:
                builder.warn(f"hidden_header_row:{sheet or 'table'}:{number}")
            continue
        if kept >= max_rows or cell_budget[0] <= 0:
            builder.warn(f"row_cap_reached:{sheet or 'table'}")
            builder.truncated = True
            break
        cell_budget[0] -= len(cells)
        width = max(width, len(cells))
        row = tuple(cells) + ("",) * (len(headers) - len(cells))
        if group and (hidden != group_hidden or len(group) >= ROWS_PER_BLOCK):
            flush()
        if not group:
            group_start, group_hidden = number, hidden
        group.append(row)
        group_end = number
        kept += 1
        if hidden:
            builder.warn(f"hidden_rows:{sheet or 'table'}")
    flush()
    if headers is not None and kept == 0:
        # Header-only table: keep it so the reviewer sees the structure.
        builder.add(
            Block(
                kind=BlockKind.TABLE,
                headers=headers,
                location=Location(
                    sheet=sheet,
                    row_start=header_row,
                    row_end=header_row,
                    heading_path=(sheet,) if sheet else (),
                ),
            )
        )
    return kept
