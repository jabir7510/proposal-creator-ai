"""XLSX extraction with openpyxl in read-only, values-only mode (formulas are never evaluated;
cached values are used). Each sheet becomes header-repeating TABLE blocks with sheet, cell
range and row range. Hidden sheets and hidden rows are flagged so reviewers never treat them as
authoritative without seeing them. openpyxl uses defusedxml when installed (it is)."""

import io
import zipfile

import openpyxl  # type: ignore[import-untyped]
from lxml import etree  # type: ignore[import-untyped]

from app.domain.contracts import Block, BlockKind, ExtractedDocument, Location
from app.domain.contracts import SourceType as ST
from app.ingestion.parsers.base import Builder, Caps, SourceMeta, table_blocks
from app.ingestion.text import clean

PARSER_VERSION = "xlsx-1"
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _hidden_rows(archive: zipfile.ZipFile, sheet_path: str) -> set[int]:
    """Row numbers marked hidden in the sheet XML (read-only mode does not expose them)."""
    hidden: set[int] = set()
    try:
        handle = archive.open(sheet_path.lstrip("/"))
    except KeyError:
        return hidden
    with handle:
        for _, element in etree.iterparse(
            handle,
            events=("end",),
            tag=f"{_NS}row",
            resolve_entities=False,
            no_network=True,
            huge_tree=False,
        ):
            if element.get("hidden") in ("1", "true") and (r := element.get("r", "")).isdigit():
                hidden.add(int(r))
            element.clear()
    return hidden


def parse(data: bytes, meta: SourceMeta, caps: Caps) -> ExtractedDocument:
    builder = Builder()
    budget = [caps.max_cells]
    workbook = openpyxl.load_workbook(
        io.BytesIO(data), read_only=True, data_only=True, keep_links=False
    )
    sheets_with_data = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            sheets = list(workbook.worksheets)
            for sheet in sheets:
                name = clean(sheet.title, limit=100)
                sheet_hidden = sheet.sheet_state != "visible"
                if sheet_hidden:
                    builder.warn(f"hidden_sheet:{name}")
                path = getattr(sheet, "_worksheet_path", "")
                hidden_rows = _hidden_rows(archive, path) if path else set()
                builder.add(
                    Block(
                        kind=BlockKind.HEADING,
                        text=name,
                        hidden=sheet_hidden,
                        location=Location(sheet=name, heading_path=(name,)),
                    )
                )
                rows = (
                    (number, values, number in hidden_rows)
                    for number, values in enumerate(
                        sheet.iter_rows(min_row=1, values_only=True), start=1
                    )
                )
                start = len(builder.blocks)
                kept = table_blocks(
                    builder, rows, sheet=name, max_rows=caps.max_rows_per_table, cell_budget=budget
                )
                if sheet_hidden:  # table_blocks only knows about rows; mark every block
                    builder.blocks[start:] = [
                        b.model_copy(update={"hidden": True}) for b in builder.blocks[start:]
                    ]
                sheets_with_data += kept > 0
                if budget[0] <= 0:
                    builder.warn("cell_cap_reached")
                    builder.truncated = True
                    break
    finally:
        workbook.close()
    total = len(workbook.sheetnames)
    return builder.document(
        meta,
        source_type=ST.XLSX,
        parser_version=PARSER_VERSION,
        coverage=sheets_with_data / total if total else 0.0,
        title=workbook.properties.title if workbook.properties else None,
    )
